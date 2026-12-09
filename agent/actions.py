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

Agent updates (agent_update, Linux) are a separate opt-in, INFRAPULSE_UPDATES=1
with the server's public key pinned in INFRAPULSE_UPDATE_KEY: only files whose
SHA-256 is in a manifest signed for this machine are installed (see below).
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


# ── agent update (pushed from InfraPulse, opt-in) ────────────────────────────
#
# INFRAPULSE_UPDATES=1 and INFRAPULSE_UPDATE_KEY (the server's Ed25519 public key,
# pinned by the installer) switch it on. The server sends a manifest
# {version, files: {name: sha256}, table_name, issued_at} signed with its key;
# this agent checks the signature, that it is for this machine and fresh,
# downloads each file and checks its hash, test-imports the new code, keeps a
# backup, swaps the files and restarts itself. If the new agent can't start
# and report within a few tries, the backup is put back (boot_check).
#
# Windows (the packaged InfraPulseAgent.exe; opt-in and key in agent.json):
# the manifest lists the exe's SHA-256. The new exe is downloaded next to the
# running one, test-run (--self-test), then swapped in (a running exe can be
# renamed), and a small helper script restarts it. If the new exe hasn't sent a
# report within WIN_CONFIRM_MINUTES, the helper stops it and puts the old one back.

AGENT_DIR = os.path.dirname(os.path.abspath(__file__))
AGENT_FILES = ("agent.py", "hwinfo.py", "appmon.py", "logmon.py", "inventory.py", "actions.py")
BACKUP_DIR = os.path.join(AGENT_DIR, ".backup")
STATE_FILE = os.path.join(AGENT_DIR, ".update_state.json")
UPDATE_MAX_AGE_SECS = 30 * 60
MAX_BOOTS = 3
UPDATE_KEY = (os.getenv("INFRAPULSE_UPDATE_KEY") or "").strip()
UPDATES_ON = (os.getenv("INFRAPULSE_UPDATES") or "").strip().lower() in ("1", "true", "yes", "on")
_ctx = {"api_url": "", "headers": {}, "table_name": "", "restart": False, "confirm_checked": False}
FROZEN = getattr(sys, "frozen", False)
PLATFORM = "windows" if IS_WIN and FROZEN else "linux"   # from source (also on Windows) = the Python files
WIN_EXE_NAME = "InfraPulseAgent.exe"
WIN_CONFIRM_MINUTES = 5
_exe_version: dict = {}


def _file_hash(path: str) -> str:
    import hashlib  # noqa: PLC0415
    with open(path, "rb") as f:
        return hashlib.sha256(f.read().replace(bytes([13, 10]), bytes([10]))).hexdigest()


def version_of(hashes: dict) -> str:
    """Same formula as the server (platform/backend/app/services/agent_release.py)."""
    import hashlib  # noqa: PLC0415
    return hashlib.sha256(chr(10).join(f"{k}:{hashes[k]}" for k in sorted(hashes)).encode()).hexdigest()[:12]


def current_version() -> str | None:
    if FROZEN:
        if not IS_WIN:
            return None
        exe = os.path.abspath(sys.executable)
        if exe not in _exe_version:                   # the exe doesn't change while it runs: hash it once
            import hashlib  # noqa: PLC0415
            h = hashlib.sha256()
            try:
                with open(exe, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        h.update(chunk)
            except OSError:
                return None
            _exe_version[exe] = h.hexdigest()[:12]
        return _exe_version[exe]
    try:
        return version_of({n: _file_hash(os.path.join(AGENT_DIR, n)) for n in AGENT_FILES})
    except OSError:
        return None


def _verifier():
    """Ed25519 public key object, or None when updates can't be verified here."""
    if not UPDATE_KEY:
        return None
    try:
        import base64  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: PLC0415
        return Ed25519PublicKey.from_public_bytes(base64.b64decode(UPDATE_KEY))
    except Exception:
        return None


def updates_supported() -> bool:
    platform_ok = PLATFORM == "windows" or (not IS_WIN and not FROZEN)
    return UPDATES_ON and platform_ok and _verifier() is not None


def check_manifest(target: dict, table_name: str, now: float, key=None) -> dict:
    """The signed manifest, or Refused. Pure, so it can be tested."""
    import base64  # noqa: PLC0415
    key = key or _verifier()
    if key is None:
        raise Refused("this machine has no update key or the cryptography package (re-run the installer).")
    manifest, sig = target.get("manifest"), target.get("signature")
    if not isinstance(manifest, dict) or not isinstance(sig, str):
        raise Refused("the update has no signed manifest.")
    body = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    try:
        key.verify(base64.b64decode(sig), body)
    except Exception:
        raise Refused("the update's signature doesn't match this machine's InfraPulse key.") from None
    if manifest.get("table_name") != table_name:
        raise Refused("the update was signed for another machine.")
    try:
        issued = datetime.fromisoformat(str(manifest.get("issued_at"))).timestamp()
    except ValueError:
        raise Refused("the update has no issue time.") from None
    if now - issued > UPDATE_MAX_AGE_SECS or issued - now > 300:
        raise Refused("the update is too old (or from the future); push it again.")
    if manifest.get("platform", "linux") != PLATFORM:
        raise Refused(f"the update is for {manifest.get('platform', 'linux')}, this agent is the {PLATFORM} one.")
    files = manifest.get("files")
    expected = {WIN_EXE_NAME} if PLATFORM == "windows" else set(AGENT_FILES)
    if not isinstance(files, dict) or set(files) != expected or \
            not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in files.values()):
        raise Refused("the update's file list isn't what this agent expects.")
    version = files[WIN_EXE_NAME][:12] if PLATFORM == "windows" else version_of(files)
    if version != manifest.get("version"):
        raise Refused("the update's version doesn't match its files.")
    return manifest


def _state_path() -> str:
    # Windows: next to the exe (Program Files for server mode), never in the shared ProgramData folder.
    return os.path.abspath(sys.executable) + ".update.json" if PLATFORM == "windows" else STATE_FILE


def _write_state(state: dict | None) -> None:
    path = _state_path()
    if state is None:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    with open(path + ".new", "w") as f:
        json.dump(state, f)
    os.replace(path + ".new", path)


def _restore_backup() -> None:
    for n in AGENT_FILES:
        b = os.path.join(BACKUP_DIR, n)
        if os.path.exists(b):
            os.replace(b, os.path.join(AGENT_DIR, n))


def agent_update(target: dict) -> str:
    import hashlib  # noqa: PLC0415
    import shutil  # noqa: PLC0415
    import tempfile  # noqa: PLC0415
    if not updates_supported():
        raise Refused("pushed updates are off on this machine (INFRAPULSE_UPDATES / INFRAPULSE_UPDATE_KEY).")
    manifest = check_manifest(target, _ctx["table_name"], time.time())
    if manifest["version"] == current_version():
        return f"Already on version {manifest['version']}."
    if PLATFORM == "windows":
        return _update_windows(manifest)
    stage = tempfile.mkdtemp(prefix="update-", dir=AGENT_DIR)
    try:
        for n, want in manifest["files"].items():
            r = _http.get(f"{_ctx['api_url']}/agent/files/{n}", headers=_ctx["headers"], timeout=60)
            if r.status_code != 200:
                raise RuntimeError(f"could not download {n} (HTTP {r.status_code})")
            if hashlib.sha256(r.content).hexdigest() != want:
                raise Refused(f"{n} doesn't match the signed manifest; nothing was changed.")
            with open(os.path.join(stage, n), "wb") as f:
                f.write(r.content)
        # The new code must at least import cleanly before it replaces anything.
        smoke = subprocess.run([sys.executable, "-c", "import agent, actions, inventory, appmon, logmon, hwinfo"],
                               cwd=stage, capture_output=True, text=True, timeout=120,
                               env={**os.environ, "PYTHONPATH": stage, "PYTHONDONTWRITEBYTECODE": "1"})
        if smoke.returncode != 0:
            raise RuntimeError("the new agent didn't start in a test run: " + (smoke.stderr or smoke.stdout)[-1500:])
        os.makedirs(BACKUP_DIR, exist_ok=True)
        old = current_version()
        for n in AGENT_FILES:
            shutil.copy2(os.path.join(AGENT_DIR, n), os.path.join(BACKUP_DIR, n))
        _write_state({"version": manifest["version"], "from": old, "boots": 0, "at": time.time()})
        for n in AGENT_FILES:
            os.chmod(os.path.join(stage, n), 0o644)
            os.replace(os.path.join(stage, n), os.path.join(AGENT_DIR, n))
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    _ctx["restart"] = True
    return f"Updated from {old or 'unknown'} to {manifest['version']}; the agent is restarting."


def _win_paths() -> dict:
    exe = os.path.abspath(sys.executable)
    d = os.path.dirname(exe)
    return {"exe": exe, "new": os.path.join(d, "InfraPulseAgent.new.exe"), "old": os.path.join(d, "InfraPulseAgent.old.exe"),
            "bad": os.path.join(d, "InfraPulseAgent.failed.exe"), "helper": os.path.join(d, "InfraPulseAgent.update.ps1")}


def _smoke_windows(path: str) -> subprocess.CompletedProcess:
    return subprocess.run([path, "--self-test"], capture_output=True, text=True, errors="replace", timeout=180,
                          creationflags=_NO_WINDOW)


def _update_windows(manifest: dict) -> str:
    import hashlib  # noqa: PLC0415
    p = _win_paths()
    want = manifest["files"][WIN_EXE_NAME]
    h = hashlib.sha256()
    try:
        r = _http.get(f"{_ctx['api_url']}/agent/files/{WIN_EXE_NAME}", headers=_ctx["headers"], timeout=120, stream=True)
        if r.status_code != 200:
            raise RuntimeError(f"could not download {WIN_EXE_NAME} (HTTP {r.status_code})")
        with open(p["new"], "wb") as f:
            for chunk in r.iter_content(1 << 20):
                h.update(chunk)
                f.write(chunk)
        if h.hexdigest() != want:
            raise Refused(f"{WIN_EXE_NAME} doesn't match the signed manifest; nothing was changed.")
        smoke = _smoke_windows(p["new"])
        if smoke.returncode != 0:
            raise RuntimeError("the new agent didn't start in a test run: " + (smoke.stderr or smoke.stdout or f"exit {smoke.returncode}")[-1500:])
    except BaseException:
        try:
            os.remove(p["new"])
        except OSError:
            pass
        raise
    old_version = current_version()
    for leftover in (p["old"], p["bad"]):
        try:
            os.remove(leftover)
        except OSError:
            pass
    os.replace(p["exe"], p["old"])                     # Windows lets a running exe be renamed, not overwritten
    try:
        os.replace(p["new"], p["exe"])
    except OSError:
        os.replace(p["old"], p["exe"])
        raise
    _write_state({"version": manifest["version"], "from": old_version, "at": time.time()})
    _ctx["restart"] = True
    return (f"Updated from {old_version or 'unknown'} to {manifest['version']}; the agent is restarting "
            f"(the old version comes back if the new one doesn't report within {WIN_CONFIRM_MINUTES} minutes).")


def _ps(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def win_helper_script(pid: int, server_mode: bool) -> str:
    """PowerShell that restarts the agent after this process exits, and rolls back if the update isn't confirmed."""
    p = _win_paths()
    state = _state_path()
    start = "schtasks /Run /TN InfraPulseAgent | Out-Null" if server_mode else \
        f"Start-Process -FilePath {_ps(p['exe'])} -ArgumentList '--minimized'"
    lines = [
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"Wait-Process -Id {int(pid)} -Timeout 60",
        "Start-Sleep -Seconds 3",
        start,
        f"$end = (Get-Date).AddMinutes({WIN_CONFIRM_MINUTES})",
        "while ((Get-Date) -lt $end) {",
        f"  if (-not (Test-Path -LiteralPath {_ps(state)})) {{ Remove-Item -LiteralPath $PSCommandPath -Force; exit }}",
        "  Start-Sleep -Seconds 10",
        "}",
        "# Not confirmed: stop the new version and put the old one back.",
        f"Get-Process | Where-Object {{ $_.Path -eq {_ps(p['exe'])} }} | Stop-Process -Force",
        "Start-Sleep -Seconds 3",
        f"Move-Item -LiteralPath {_ps(p['exe'])} -Destination {_ps(p['bad'])} -Force",
        f"Move-Item -LiteralPath {_ps(p['old'])} -Destination {_ps(p['exe'])} -Force",
        f"Remove-Item -LiteralPath {_ps(state)} -Force",
        start,
        "Remove-Item -LiteralPath $PSCommandPath -Force",
    ]
    crlf = chr(13) + chr(10)
    return crlf.join(lines) + crlf


def _restart_windows() -> None:
    p = _win_paths()
    with open(p["helper"], "w", encoding="utf-8") as f:
        f.write(win_helper_script(os.getpid(), "--background" in sys.argv))
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", p["helper"]]
    flags = 0x00000008 | 0x00000200 | _NO_WINDOW          # detached, own process group, no window
    try:
        subprocess.Popen(cmd, creationflags=flags | 0x01000000, close_fds=True)   # break away from the task's job if allowed
    except OSError:
        subprocess.Popen(cmd, creationflags=flags, close_fds=True)
    log.info("🔄 Restarting with the updated agent…")
    logging.shutdown()
    os._exit(0)


def restart_self() -> None:
    """Replace this process with the new agent (same PID: systemd, OpenRC and the cron fallback all keep it)."""
    if PLATFORM == "windows":
        _restart_windows()
        return
    log.info("🔄 Restarting with the updated agent…")
    logging.shutdown()
    os.execv(sys.executable, [sys.executable, os.path.join(AGENT_DIR, "agent.py"), *sys.argv[1:]])


def boot_check() -> None:
    """At start-up after an update: count the start; after MAX_BOOTS without a successful report, roll back.
    (Windows: the helper script started by the update does this.)"""
    if PLATFORM == "windows":
        return
    try:
        with open(STATE_FILE) as f:
            st = json.load(f)
    except (OSError, ValueError):
        return
    st["boots"] = int(st.get("boots") or 0) + 1
    if st["boots"] > MAX_BOOTS:
        log.error("🔄 Update to %s never reported in %s starts: restoring %s.", st.get("version"), MAX_BOOTS, st.get("from"))
        _restore_backup()
        _write_state(None)
        restart_self()
        return
    _write_state(st)


def update_confirmed() -> None:
    """The updated agent sent its first report: the update stays. Only once per process, so the old
    process (which reported long ago) can never confirm an update it just installed."""
    if _ctx["confirm_checked"]:
        return
    _ctx["confirm_checked"] = True
    if os.path.exists(_state_path()):
        _write_state(None)
        if PLATFORM == "windows":
            try:
                os.remove(_win_paths()["old"])
            except OSError:
                pass
        log.info("🔄 Agent update confirmed (version %s).", current_version())


RUNNERS = {"pm2_restart": pm2_restart, "service_restart": service_restart, "docker_restart": docker_restart,
           "agent_update": agent_update}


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
    _ctx.update(api_url=api_url, headers=headers, table_name=table_name)
    try:
        r = _http.post(f"{api_url}/actions/poll", json={"table_name": table_name, "allowed": sorted(ALLOWED),
                                                        "version": current_version()},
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
        if _ctx["restart"]:
            restart_self()                       # the new files are in place and the result is reported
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


# Pushed updates are their own opt-in (INFRAPULSE_UPDATES=1 + the pinned key), not part of INFRAPULSE_ACTIONS.
if updates_supported():
    ALLOWED.add("agent_update")
