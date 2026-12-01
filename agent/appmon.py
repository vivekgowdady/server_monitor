"""
Docker containers and system services for the InfraPulse agent. Read-only:
the agent never starts, stops, restarts or changes anything.

  Docker    Docker Engine API, GET requests only, over /var/run/docker.sock
            (Linux) or \\\\.\\pipe\\docker_engine (Docker Desktop on Windows).
  Services  systemd on Linux (`systemctl list-units` / `systemctl show`);
            Windows services on Windows.

Both are collected at most every APPS_INTERVAL seconds (default 60): the
lists are larger than the other metrics and change slowly.
"""
import json
import logging
import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger("agent")
IS_WIN = sys.platform == "win32"
DOCKER_SOCK = os.environ.get("INFRAPULSE_DOCKER_SOCK") or (r"\\.\pipe\docker_engine" if IS_WIN else "/var/run/docker.sock")
MAX_CONTAINERS = 60
MB = 1024 ** 2


class DockerError(Exception):
    pass


# ── Docker ───────────────────────────────────────────────────────────────────

def _dechunk(body: bytes) -> bytes:
    out, rest = b"", body
    while rest:
        size_line, _, rest = rest.partition(b"\r\n")
        size = int(size_line.split(b";")[0] or b"0", 16)
        if size == 0:
            break
        out, rest = out + rest[:size], rest[size + 2:]
    return out


def _http_get(path: str, timeout: float = 8):
    """GET from the Docker Engine API; returns parsed JSON."""
    request = f"GET {path} HTTP/1.0\r\nHost: docker\r\n\r\n".encode()
    if IS_WIN:
        with open(DOCKER_SOCK, "r+b", buffering=0) as pipe:
            pipe.write(request)
            data = pipe.read()
    else:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            s.connect(DOCKER_SOCK)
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
        status = int(head.split(b" ", 2)[1])
    except (IndexError, ValueError):
        raise DockerError("unexpected answer from Docker") from None
    if b"transfer-encoding: chunked" in head.lower():
        body = _dechunk(body)
    if status != 200:
        raise DockerError(f"{path.split('?')[0]} answered HTTP {status}")
    return json.loads(body or b"null")


_cprev: dict = {}          # container id -> (cpu_total, system_total, rx, tx, time)


def _container(c: dict) -> dict:
    cid = c.get("Id", "")
    d = {"id": cid[:12], "name": ((c.get("Names") or ["?"])[0]).lstrip("/"), "image": c.get("Image"),
         "state": c.get("State"), "status": c.get("Status"), "created": c.get("Created")}
    try:
        ins = _http_get(f"/containers/{cid}/json")
        st = ins.get("State") or {}
        d.update(restart_count=ins.get("RestartCount", 0), exit_code=st.get("ExitCode"),
                 started_at=st.get("StartedAt"), finished_at=st.get("FinishedAt"),
                 health=(st.get("Health") or {}).get("Status"), oom_killed=bool(st.get("OOMKilled")),
                 restart_policy=((ins.get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name") or "no")
    except (OSError, ValueError, DockerError) as e:
        log.debug("docker inspect %s: %s", d["name"], e)
    if c.get("State") != "running":
        _cprev.pop(cid, None)
        return d
    try:
        s = _http_get(f"/containers/{cid}/stats?stream=false&one-shot=true")
        cpu = s.get("cpu_stats") or {}
        total = (cpu.get("cpu_usage") or {}).get("total_usage")
        system = cpu.get("system_cpu_usage")
        ncpu = cpu.get("online_cpus") or len((cpu.get("cpu_usage") or {}).get("percpu_usage") or []) or 1
        mem = s.get("memory_stats") or {}
        stats = mem.get("stats") or {}
        if mem.get("usage") is not None:
            cache = stats.get("inactive_file", stats.get("total_inactive_file", stats.get("cache", 0))) or 0
            d["mem_used_mb"] = round(max(0, mem["usage"] - cache) / MB, 1)
        if mem.get("limit"):
            d["mem_limit_mb"] = round(mem["limit"] / MB, 1)
        nets = (s.get("networks") or {}).values()
        rx, tx = sum(n.get("rx_bytes", 0) for n in nets), sum(n.get("tx_bytes", 0) for n in nets)
        d["net_rx_bytes"], d["net_tx_bytes"] = rx, tx
        d["pids"] = (s.get("pids_stats") or {}).get("current")
        now, p = time.time(), _cprev.get(cid)
        if p and total is not None and system and p[1] and system > p[1]:
            d["cpu_percent"] = round(max(0, total - p[0]) / (system - p[1]) * ncpu * 100, 1)
        if p and now > p[4]:
            d["net_rx_kbs"] = round(max(0, rx - p[2]) / 1024 / (now - p[4]), 1)
            d["net_tx_kbs"] = round(max(0, tx - p[3]) / 1024 / (now - p[4]), 1)
        _cprev[cid] = (total or 0, system or 0, rx, tx, now)
    except (OSError, ValueError, KeyError, TypeError, DockerError) as e:
        log.debug("docker stats %s: %s", d["name"], e)
    return d


def docker():
    """None: no Docker here. {"error": ...}: Docker is there but can't be read."""
    if not IS_WIN and not os.path.exists(DOCKER_SOCK):
        return None
    try:
        info = _http_get("/info")
        containers = _http_get("/containers/json?all=1")
    except FileNotFoundError:
        return None
    except PermissionError:
        return {"error": f"No permission to read {DOCKER_SOCK}. Run the agent as root or in the docker group."}
    except (OSError, ValueError, DockerError) as e:
        return {"error": f"Can't read Docker: {e}"}
    with ThreadPoolExecutor(max_workers=8) as ex:
        items = list(ex.map(_container, containers[:MAX_CONTAINERS]))
    seen = {c.get("Id", "")[:12] for c in containers}
    for cid in [k for k in _cprev if k[:12] not in seen]:
        _cprev.pop(cid, None)
    order = {"restarting": 0, "dead": 1, "exited": 2, "paused": 3, "created": 4, "running": 5}
    items.sort(key=lambda c: (order.get(c.get("state"), 9), c.get("name") or ""))
    return {"version": info.get("ServerVersion"), "running": info.get("ContainersRunning"),
            "paused": info.get("ContainersPaused"), "stopped": info.get("ContainersStopped"),
            "total": info.get("Containers"), "images": info.get("Images"), "containers": items}


# ── services ─────────────────────────────────────────────────────────────────

_SHOW = ("Id", "Description", "LoadState", "ActiveState", "SubState", "UnitFileState", "NRestarts", "MainPID",
         "ActiveEnterTimestampMonotonic", "MemoryCurrent", "CPUUsageNSec", "Result", "Type", "ConditionResult")
_sprev: dict = {}          # unit -> (cpu_ns, time)


def _int(v):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return None if n >= 2 ** 63 else n                   # systemd's "infinity"


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout


def _parse_show(text: str) -> list:
    units, cur = [], {}
    for line in text.splitlines():
        if not line.strip():
            if cur:
                units.append(cur)
            cur = {}
            continue
        k, _, v = line.partition("=")
        cur[k] = v
    if cur:
        units.append(cur)
    return units


def _uptime():
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError):
        return None


def systemd_services():
    names = [line.split()[0] for line in _run(["systemctl", "list-units", "--type=service", "--all", "--plain",
                                                 "--no-legend", "--no-pager"]).splitlines() if line.strip()]
    raw = []
    for i in range(0, len(names), 100):
        raw += _parse_show(_run(["systemctl", "show", "--no-pager", "-p", ",".join(_SHOW), *names[i:i + 100]]))
    up, now = _uptime(), time.time()
    units, counts = [], {"running": 0, "failed": 0, "inactive": 0, "other": 0}
    for u in raw:
        if u.get("LoadState") != "loaded":
            continue
        active, enabled = u.get("ActiveState", ""), u.get("UnitFileState", "")
        if active == "active":
            counts["running"] += 1
        elif active == "failed":
            counts["failed"] += 1
        elif active == "inactive":
            counts["inactive"] += 1
        else:
            counts["other"] += 1
        # Normal and not worth listing: stopped static / disabled units, one-shot units that
        # finished fine, and units skipped because a start condition wasn't met.
        if active == "inactive" and (enabled != "enabled" or u.get("ConditionResult") == "no"
                                     or (u.get("Type") == "oneshot" and u.get("Result") == "success")):
            continue
        name = u.get("Id", "")
        svc = {"name": name, "description": u.get("Description", ""), "state": active, "sub": u.get("SubState", ""),
               "enabled": enabled or None, "restarts": _int(u.get("NRestarts")) or 0,
               "pid": _int(u.get("MainPID")) or None, "result": u.get("Result") or None}
        mono = _int(u.get("ActiveEnterTimestampMonotonic"))
        if active == "active" and mono and up:
            svc["active_secs"] = max(0, int(up - mono / 1e6))
        memory = _int(u.get("MemoryCurrent"))
        if memory is not None:
            svc["mem_mb"] = round(memory / MB, 1)
        cpu_ns = _int(u.get("CPUUsageNSec"))
        if cpu_ns is not None:
            p = _sprev.get(name)
            if p and now > p[1]:
                svc["cpu_percent"] = round(max(0, cpu_ns - p[0]) / 1e9 / (now - p[1]) * 100, 1)
            _sprev[name] = (cpu_ns, now)
        units.append(svc)
    order = {"failed": 0, "activating": 1, "deactivating": 1, "reloading": 1, "inactive": 2, "active": 3}
    units.sort(key=lambda s: (order.get(s["state"], 1), s["name"]))
    return {"manager": "systemd", **counts, "total": sum(counts.values()), "units": units[:400]}


def windows_services():
    import psutil
    units, counts = [], {"running": 0, "failed": 0, "inactive": 0, "other": 0}
    for s in psutil.win_service_iter():
        try:
            status = s.status()
            start = s.start_type()
        except (psutil.Error, OSError):
            continue
        if status == "running":
            counts["running"] += 1
        elif status == "stopped":
            counts["inactive"] += 1
        else:
            counts["other"] += 1
        stopped_auto = status == "stopped" and start == "automatic"
        if status != "running" and not stopped_auto:
            continue
        svc = {"name": s.name(), "description": s.display_name(), "state": "active" if status == "running" else status,
               "sub": status, "enabled": start, "restarts": None, "pid": None}
        if stopped_auto:
            svc["state"], svc["note"] = "inactive", "Automatic but stopped"
        if status == "running":
            try:
                pid = s.pid()
                svc["pid"] = pid
                if pid:
                    svc["mem_mb"] = round(psutil.Process(pid).memory_info().rss / MB, 1)
            except (psutil.Error, OSError):
                pass
        units.append(svc)
    units.sort(key=lambda s: (s["state"] == "active", s["name"].lower()))
    return {"manager": "windows", **counts, "total": sum(counts.values()), "units": units[:400]}


def services():
    try:
        if IS_WIN:
            return windows_services()
        if os.path.isdir("/run/systemd/system"):
            return systemd_services()
    except Exception as e:  # never let this break reporting
        log.debug("services: %s", e)
    return None


# ── scheduling ───────────────────────────────────────────────────────────────

_last = {"t": 0.0}


def collect(interval: float):
    """{"docker_info": ..., "services_info": ...} every `interval` seconds, else {}."""
    now = time.time()
    if now - _last["t"] < interval:
        return {}
    _last["t"] = now
    out = {}
    try:
        out["docker_info"] = docker()
    except Exception as e:  # never let this break reporting
        log.debug("docker: %s", e)
        out["docker_info"] = None
    out["services_info"] = services()
    return out
