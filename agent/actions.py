"""
Recovery actions for the InfraPulse agent. OFF unless this machine opts in.

The only part of the agent that changes anything. Safeguards, all enforced
here on the machine (the server cannot widen them):

  * Opt-in per machine: INFRAPULSE_ACTIONS lists the allowed actions
    (set when installing; empty / unset = none). Only these three exist:
        pm2_restart      restart one PM2 app      target {"name", "user"}
        service_restart  restart one service      target {"unit"}   (systemd unit / Windows service)
        docker_restart   restart one container    target {"container"}
  * No commands, scripts or arguments are ever received: the server sends an
    action id from the list above and a target, and the target must exist on
    this machine right now (a PM2 app, a loaded service, a container).
  * Only actions an InfraPulse admin approved are delivered, and anything
    approved more than MAX_AGE_SECS ago is refused.
  * Every result (success or refusal, with output) is reported back and kept
    in the server's audit log; each run is also written to this agent's log.
"""
import json
import logging
import os
import re
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone

import requests

_http = requests.Session()   # keep-alive to the server (one poll per report)

log = logging.getLogger("agent")
IS_WIN = sys.platform == "win32"
ACTIONS = ("pm2_restart", "service_restart", "docker_restart")
MAX_AGE_SECS = 15 * 60
POLL_SECS_ENABLED = 15
POLL_SECS_DISABLED = 300
MAX_OUTPUT = 4000
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NAME_RE = re.compile(r"^[A-Za-z0-9_.@:+-][A-Za-z0-9 _.@:+-]{0,199}$")
_UNIT_RE = re.compile(r"^[A-Za-z0-9_.@:\\-]{1,200}$")


def _env_allowed() -> set[str]:
    raw = os.getenv("INFRAPULSE_ACTIONS") or ""
    return {a.strip() for a in raw.split(",") if a.strip() in ACTIONS}


# Set by the Windows app from its own settings; on Linux it comes from .env.
ALLOWED: set[str] = _env_allowed()


class Refused(Exception):
    pass


# ── the three actions ────────────────────────────────────────────────────────

PM2_RESTART_TIMEOUT = 60      # PM2 answers only after the app stopped and started again
PM2_VERIFY_SECS = 30


def _pm2_procs(core, sock: str, name: str) -> dict:
    """{pm_id: (restart_time, pm_uptime, status)} of the PM2 app `name`."""
    procs = core._pm2_rpc(sock, "getMonitorData", {})
    procs = procs[0] if procs and isinstance(procs[0], list) else []
    out = {}
    for p in procs:
        if isinstance(p, dict) and p.get("name") == name:
            env = p.get("pm2_env") or {}
            out[p.get("pm_id")] = (env.get("restart_time"), env.get("pm_uptime"), env.get("status"))
    return out


def pm2_restart(target: dict) -> str:
    import agent as core  # noqa: PLC0415  (PM2 discovery and RPC live in agent.py)
    name, user = str(target.get("name") or ""), str(target.get("user") or "")
    if not _NAME_RE.match(name):
        raise Refused("Not a valid PM2 app name.")
    homes = [h for h in core._pm2_homes(force=True) if not h["issues"] and (not user or h["user"] == user)]
    for h in homes:
        sock = os.path.join(h["home"], "rpc.sock")
        before = _pm2_procs(core, sock, name)
        if not before:
            continue
        errors = []
        for pm_id in before:                   # every instance of a cluster app, like `pm2 restart <name>`
            try:
                core._pm2_rpc(sock, "restartProcessId", {"id": pm_id, "env": {}}, timeout=PM2_RESTART_TIMEOUT)
            except Exception as e:             # slow app / PM2 busy: the restart may still have happened
                errors.append(f"{pm_id}: {e or type(e).__name__}")
        core._pm2_result_cache["ts"] = 0       # next report shows the new state
        # Judge by what PM2 shows now, not by the RPC reply: restart counter or start time changed = restarted.
        deadline = time.monotonic() + PM2_VERIFY_SECS
        while True:
            try:
                now = _pm2_procs(core, sock, name)
            except Exception:
                now = {}
            restarted = [i for i, b in before.items() if i in now and (now[i][0], now[i][1]) != (b[0], b[1])]
            online = [i for i in restarted if now[i][2] == "online"]
            if len(online) == len(before) or time.monotonic() > deadline:
                break
            time.sleep(1)
        n, who = len(before), h["user"]
        if restarted:
            states = ", ".join(sorted({str(now[i][2]) for i in restarted}))
            msg = f"Restarted PM2 app '{name}' ({n} process{'es' if n > 1 else ''}) for user {who}; now {states}."
            if len(online) < n:
                raise RuntimeError(msg + " It did not come back online; check its logs (pm2 logs " + name + ").")
            return msg
        if errors:
            raise RuntimeError(f"PM2 did not restart '{name}': " + "; ".join(errors))
        raise RuntimeError(f"PM2 accepted the restart of '{name}' but its restart counter didn't change.")
    raise Refused(f"No PM2 app named '{name}'" + (f" for user {user}" if user else "") + " on this machine.")


def _run(cmd: list[str], timeout: int = 90) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace", creationflags=_NO_WINDOW)


def service_restart(target: dict) -> str:
    unit = str(target.get("unit") or "")
    if not _UNIT_RE.match(unit) or unit.startswith("-"):
        raise Refused("Not a valid service name.")
    if IS_WIN:
        import psutil  # noqa: PLC0415
        try:
            psutil.win_service_get(unit).as_dict()
        except Exception:
            raise Refused(f"No Windows service named '{unit}'.") from None
        # The name travels in an environment variable, never inside the script text.
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            "Restart-Service -Name $env:INFRAPULSE_SVC -Force -ErrorAction Stop; "
                            "(Get-Service -Name $env:INFRAPULSE_SVC).Status"],
                           capture_output=True, text=True, timeout=90, errors="replace", creationflags=_NO_WINDOW,
                           env={**os.environ, "INFRAPULSE_SVC": unit})
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[:MAX_OUTPUT] or "Restart-Service failed")
        return f"Restarted Windows service '{unit}': {(r.stdout or '').strip()[-200:]}"
    if not unit.endswith((".service", ".socket", ".timer")):
        unit += ".service"
    state = _run(["systemctl", "show", "-p", "LoadState", "--value", "--", unit], 20).stdout.strip()
    if state != "loaded":
        raise Refused(f"No systemd unit '{unit}' on this machine.")
    r = _run(["systemctl", "restart", "--", unit])
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:MAX_OUTPUT] or f"systemctl restart {unit} failed")
    active = _run(["systemctl", "is-active", "--", unit], 20).stdout.strip()
    return f"Restarted {unit}; it is now {active or 'unknown'}."


def _docker(method: str, path: str, timeout: float = 60) -> tuple[int, bytes]:
    import appmon  # noqa: PLC0415  (same socket / pipe as the read-only Docker snapshot)
    request = f"{method} {path} HTTP/1.0\r\nHost: docker\r\nContent-Length: 0\r\n\r\n".encode()
    if IS_WIN:
        with open(appmon.DOCKER_SOCK, "r+b", buffering=0) as pipe:
            pipe.write(request)
            data = pipe.read()
    else:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect(appmon.DOCKER_SOCK)
            s.sendall(request)
            chunks = []
            while True:
                b = s.recv(65536)
                if not b:
                    break
                chunks.append(b)
        finally:
            s.close()
        data = b"".join(chunks)
    head, _, body = data.partition(b"\r\n\r\n")
    try:
        return int(head.split(b" ", 2)[1]), body
    except (IndexError, ValueError):
        raise RuntimeError("unexpected answer from Docker") from None


def docker_restart(target: dict) -> str:
    want = str(target.get("container") or "")
    if not _NAME_RE.match(want):
        raise Refused("Not a valid container name.")
    status, body = _docker("GET", "/containers/json?all=1", 20)
    if status != 200:
        raise RuntimeError(f"Docker answered HTTP {status}")
    match = None
    for c in json.loads(body or b"[]"):
        names = [n.lstrip("/") for n in c.get("Names") or []]
        if want in names or (len(want) >= 12 and c.get("Id", "").startswith(want)):
            match = c
            break
    if match is None:
        raise Refused(f"No container named '{want}' on this machine.")
    status, body = _docker("POST", f"/containers/{match['Id']}/restart?t=10")
    if status != 204:
        raise RuntimeError(f"Docker refused the restart (HTTP {status}): {body[:300].decode(errors='replace')}")
    return f"Restarted container '{want}' ({match['Id'][:12]})."


RUNNERS = {"pm2_restart": pm2_restart, "service_restart": service_restart, "docker_restart": docker_restart}


def execute(item: dict, now: float | None = None) -> tuple[bool, str]:
    """(ok, output) for one delivered action. Never raises."""
    now = now or time.time()
    action = item.get("action")
    if action not in RUNNERS:
        return False, f"Refused: '{action}' is not an action this agent knows."
    if action not in ALLOWED:
        return False, f"Refused: '{action}' is not enabled on this machine (INFRAPULSE_ACTIONS)."
    try:
        approved = datetime.fromisoformat(str(item.get("approved_at"))).timestamp()
    except (TypeError, ValueError):
        return False, "Refused: the action has no approval time."
    if now - approved > MAX_AGE_SECS:
        return False, f"Refused: approved {int((now - approved) / 60)} minutes ago, older than {MAX_AGE_SECS // 60} minutes."
    target = item.get("target") if isinstance(item.get("target"), dict) else {}
    try:
        out = RUNNERS[action](target)
        log.info("🔧 Recovery action #%s %s %s: %s", item.get("id"), action, target, out)
        return True, out[:MAX_OUTPUT]
    except Refused as e:
        log.warning("🔧 Recovery action #%s refused: %s", item.get("id"), e)
        return False, f"Refused: {e}"
    except Exception as e:
        log.warning("🔧 Recovery action #%s failed: %s", item.get("id"), e)
        return False, f"Failed: {e}"[:MAX_OUTPUT]


# ── polling ──────────────────────────────────────────────────────────────────

_last = {"t": 0.0, "unsupported": False}


def poll(api_url: str, table_name: str, headers: dict) -> int:
    """Tell the server what this machine allows, run what it approved, report back.
    Returns how many actions ran. Quiet when the server doesn't support actions yet."""
    now = time.time()
    if _last["unsupported"] or now - _last["t"] < (POLL_SECS_ENABLED if ALLOWED else POLL_SECS_DISABLED):
        return 0
    _last["t"] = now
    try:
        r = _http.post(f"{api_url}/actions/poll", json={"table_name": table_name, "allowed": sorted(ALLOWED)},
                          headers=headers, timeout=10)
    except requests.RequestException as e:
        log.debug("actions poll: %s", e)
        return 0
    if r.status_code in (404, 405):
        _last["unsupported"] = True
        return 0
    if r.status_code != 200:
        log.debug("actions poll: HTTP %s", r.status_code)
        return 0
    _send_results(api_url, headers)          # results that couldn't be sent last time
    ran = 0
    for item in (r.json().get("actions") or [])[:5]:
        ok, output = execute(item)
        ran += 1
        _unsent.append({"table_name": table_name, "id": item.get("id"), "ok": ok, "output": output})
        _send_results(api_url, headers)
    return ran


_unsent: list[dict] = []


def _send_results(api_url: str, headers: dict) -> None:
    """Report results; keep the ones that fail (e.g. the server itself was the app being restarted) for the next poll."""
    for res in list(_unsent):
        for attempt in range(3):
            try:
                r = _http.post(f"{api_url}/actions/result", json=res, headers=headers, timeout=10)
                if r.status_code < 500:          # 200 saved, 404 already closed on the server: either way done
                    _unsent.remove(res)
                    break
            except requests.RequestException as e:
                log.warning("Couldn't report recovery action #%s (try %s): %s", res["id"], attempt + 1, e)
            time.sleep(2)
    del _unsent[:-20]                            # never grow without bound


def describe() -> str:
    return ", ".join(sorted(ALLOWED)) if ALLOWED else "off"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
