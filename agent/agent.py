#!/usr/bin/env python3
import os, sys, time, psutil, requests, json, platform, socket, logging, subprocess
import re, shutil, struct, itertools
from datetime import datetime, timezone
from dotenv import load_dotenv

# Load .env from the InfraPulse install folder only. The old ReformMed agent
# (/opt/reformmed-agent, REFORMMED_* settings) is a separate program that may run
# on the same machine; this agent never reads its settings or reports for it.
if os.path.exists('/opt/infrapulse-agent/.env'):
    load_dotenv('/opt/infrapulse-agent/.env')


def _setting(name, default):
    """INFRAPULSE_<name>."""
    return os.getenv(f"INFRAPULSE_{name}") or default

logging.basicConfig(level=logging.INFO, format="%(asctime)s [AGENT] %(message)s")
log = logging.getLogger("agent")

# Read config from environment
API_URL = _setting("API_URL", "http://localhost:8000")
API_KEY = _setting("API_SECRET", "")
ACCESS_KEY = _setting("ACCESS_KEY", "").strip()   # Access key (IPAK…); older installs have none


def auth_headers(secret=None, access=None):
    """X-API-Key = secret access key; X-Access-Key = access key (when set)."""
    h = {"X-API-Key": API_KEY if secret is None else secret}
    access = ACCESS_KEY if access is None else access
    if access:
        h["X-Access-Key"] = access
    return h


SYSTEM_NAME = _setting("SYSTEM_NAME", "unknown")
LOCATION = _setting("LOCATION", "unknown")
INTERVAL = int(_setting("INTERVAL", "15"))

# CPU temperature and GPUs (NVIDIA / AMD / Intel, Linux and Windows): hwinfo.py,
# installed next to this file.
try:
    import appmon                                     # Docker containers and services (read-only)
except ImportError:
    appmon = None
APPS_INTERVAL = int(_setting("APPS_INTERVAL", "60"))  # seconds between Docker / services snapshots
try:
    import actions                                    # recovery actions: OFF unless INFRAPULSE_ACTIONS opts in
except ImportError:
    actions = None
try:
    import inventory                                  # hardware inventory + security posture (read-only)
except ImportError:
    inventory = None
try:
    import logmon                                     # journald / log files / Event Log (read-only)
except ImportError:
    logmon = None
LOGS_INTERVAL = int(_setting("LOGS_INTERVAL", "30"))  # seconds between log batches
_logs_unsupported = {"warned": False}

try:
    import hwinfo
except ImportError:                                   # older install without hwinfo.py
    hwinfo = None
    log.warning("hwinfo.py not found next to agent.py: no GPU or CPU temperature data. Re-run the installer.")

try:
    import pwd
except ImportError:          # not Linux — only happens when the test suite imports this file
    pwd = None

# ── PM2 (strictly read-only) ──────────────────────────────────────────────
# Incident 22-23 Nov 2026 (192.168.3.25): the old poller ran `pm2 jlist` as
# each daemon's user, with extra_groups=[]. `pm2 jlist` is a full PM2 client:
# when it can't reach a daemon (e.g. while pm2-<user>.service restarts after
# an OOM) it STARTS one. That daemon was a child of this agent, so it sat in
# the agent's systemd cgroup, grabbed the live rpc/pub sockets and launched
# the app workers without supplementary groups. They lost the render group,
# and with it /dev/dri/renderD128, which is the Intel GPU.
#
# The rules now:
#   * The agent never runs the pm2 CLI or any other PM2 client. It only
#     CONNECTS to an existing <PM2_HOME>/rpc.sock and asks the running daemon
#     for `getMonitorData`, the same call `pm2 jlist` makes. Connecting to a
#     Unix socket cannot create a daemon. A missing or stale socket is just
#     an error, which is reported.
#   * It never creates, removes or changes anything under a PM2_HOME, and it
#     never resurrects, restarts or starts anything.
#   * Every daemon process is counted. Two daemons for one PM2_HOME is an
#     incident, and is never merged into one.
#   * It queries only when ownership is unambiguous: exactly one daemon, it
#     owns both rpc.sock and pub.sock, pm2.pid names it, it is not inside this
#     agent's own systemd unit, and if it runs under a systemd service it is
#     that unit's MainPID. Otherwise (fail closed) the home is reported as an
#     errored pseudo-process "⚠ PM2 daemon <user>: …". It shows on the
#     dashboard as a down PM2 process and is logged at CRITICAL.
_PM2_DAEMON_RE = re.compile(r"God Daemon \((.+?)\)")
_PM2_DAEMON_CACHE_SECS = 60
# Reuse the last process list this long, so a short INFRAPULSE_INTERVAL does
# not hit the daemon on every send.
PM2_REFRESH_SECS = int(_setting("PM2_REFRESH_SECS", "10"))
PM2_RPC_TIMEOUT = float(_setting("PM2_RPC_TIMEOUT", "5"))
_pm2_home_cache = {"ts": 0.0, "homes": []}
_pm2_result_cache = {"ts": 0.0, "procs": []}
_pm2_warned = set()
_pm2_logged_issues = {}          # home -> last issue texts logged, for change-only logging
_geteuid = getattr(os, "geteuid", lambda: -1)
_AGENT_USER = (pwd.getpwuid(_geteuid()).pw_name if pwd
               else os.getenv("USER") or os.getenv("USERNAME") or "?")
_IS_ROOT = _geteuid() == 0
_SO_ACCEPTCON = 0x10000          # /proc/net/unix "Flags" bit: listening socket


def _user_of_uid(uid):
    try:
        return pwd.getpwuid(uid).pw_name
    except (KeyError, AttributeError):
        return None


def _pids(pids):
    return ",".join(str(p) for p in sorted(pids))


# ---- read-only system inspection ----

def _proc_cgroup(pid):
    """A process's cgroup path (cgroup v2, else the v1 name=systemd one). Returns '' if unknown."""
    try:
        with open(f"/proc/{pid}/cgroup") as f:
            lines = f.read().splitlines()
    except OSError:
        return ""
    v1 = ""
    for line in lines:
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        if parts[0] == "0" and parts[1] == "":
            return parts[2]
        if parts[1] == "name=systemd":
            v1 = parts[2]
    return v1


def _cgroup_unit(cgroup_path):
    """The innermost *.service / *.scope in a cgroup path, e.g. 'pm2-opsuser.service'."""
    for part in reversed(cgroup_path.split("/")):
        if part.endswith((".service", ".scope")):
            return part
    return ""


def _systemd_main_pid(unit):
    """MainPID of a system unit (read-only `systemctl show`). Returns None if unknown or 0."""
    try:
        r = subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", unit],
                           capture_output=True, text=True, timeout=3)
        return int(r.stdout.strip() or 0) or None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _parse_unix_listeners(text):
    """{path: {inode,...}} for every LISTENING path-bound socket in /proc/net/unix text."""
    out = {}
    for line in text.splitlines()[1:]:
        parts = line.split(None, 7)
        if len(parts) < 8:
            continue
        try:
            listening = int(parts[3], 16) & _SO_ACCEPTCON
        except ValueError:
            continue
        path = parts[7].strip()
        if listening and path.startswith("/"):
            out.setdefault(path, set()).add(parts[6])
    return out


def _socket_owner_pids(inodes):
    """{inode: {pid,...}} for processes holding these socket inodes open (needs root for other users)."""
    owners = {i: set() for i in inodes}
    targets = {f"socket:[{i}]": i for i in inodes}
    if not targets:
        return owners
    try:
        pids = [d for d in os.listdir("/proc") if d.isdigit()]
    except OSError:
        return owners
    for pid in pids:
        fd_dir = f"/proc/{pid}/fd"
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                inode = targets.get(os.readlink(f"{fd_dir}/{fd}"))
            except OSError:
                continue
            if inode:
                owners[inode].add(int(pid))
    return owners


def _looks_like_pm2(proc):
    """Guards against a stale pm2.pid whose pid was reused by an unrelated process."""
    try:
        cmd = " ".join(proc.cmdline()) or proc.name()
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return False
    return "God Daemon" in cmd or "PM2" in cmd or "pm2" in cmd


def _assess_pm2_home(st, agent_unit=""):
    """
    Decide whether one PM2_HOME may be queried.

    st: daemons    set of PM2 daemon pids for this home
        pidfile    pid in pm2.pid, or None if missing or unreadable
        pidfile_stale  True if pm2.pid names a process that isn't running
        rpc, pub   sets of pids holding the listening rpc.sock / pub.sock
        units      {daemon pid: systemd unit it runs in}
        main_pids  {unit: MainPID} for the daemons' system services

    Returns (pid, issues). pid is the only daemon that may be queried, or
    None. issues is a list of (category, detail) pairs, and any issue means
    fail closed.
    """
    daemons = sorted(st["daemons"])
    issues = []
    if not daemons:
        if st.get("pidfile_stale"):
            issues.append(("not running", f"pm2.pid names dead pid {st['pidfile']}"))
        if st["rpc"] or st["pub"]:
            issues.append(("socket/pid mismatch",
                           f"sockets held by unrecognised pid {_pids(st['rpc'] | st['pub'])}"))
        return None, issues

    if len(daemons) > 1:
        issues.append(("duplicate daemons", f"{len(daemons)} daemons for one PM2_HOME: pids {_pids(daemons)}"))
    sole = daemons[0] if len(daemons) == 1 else None
    for name in ("rpc", "pub"):
        owners = st[name]
        if not owners:
            issues.append(("socket/pid mismatch", f"{name}.sock has no listener"))
        elif owners != {sole}:
            issues.append(("socket/pid mismatch", f"{name}.sock held by pid {_pids(owners)}"))
    if st["pidfile"] is None:
        issues.append(("socket/pid mismatch", "pm2.pid missing"))
    elif st["pidfile"] != sole:
        issues.append(("socket/pid mismatch", f"pm2.pid names pid {st['pidfile']}"))

    for pid in daemons:
        unit = st["units"].get(pid, "")
        if agent_unit.endswith(".service") and unit == agent_unit:
            issues.append(("daemon in agent cgroup", f"daemon pid {pid} runs inside {unit}"))
            continue
        main = st["main_pids"].get(unit)
        if main and main != pid:
            issues.append(("not service MainPID", f"daemon pid {pid} is not {unit} MainPID {main}"))

    return (None if issues else sole), issues


def _pm2_homes(force=False):
    """
    State of every PM2_HOME that has, or recently had, a daemon (cached 60s):
    [{user, home, pid, daemons, issues}], where pid is set only when it is
    safe to query.
    """
    now = time.time()
    if not force and now - _pm2_home_cache["ts"] < _PM2_DAEMON_CACHE_SECS:
        return _pm2_home_cache["homes"]

    daemons_by_home = {}

    def _home(path):
        return daemons_by_home.setdefault(os.path.realpath(path), set())

    # Candidate homes: /root/.pm2, /home/*/.pm2, and any home named in a
    # daemon's process title (catches PM2_HOMEs elsewhere).
    candidates = ["/root/.pm2"]
    try:
        candidates += [os.path.join("/home", d, ".pm2") for d in os.listdir("/home")]
    except OSError:
        pass
    for home in candidates:
        if os.path.isdir(home):
            _home(home)

    # EVERY daemon process. Nothing is merged per home.
    for p in psutil.process_iter(['pid', 'name', 'cmdline']):
        try:
            cmd = " ".join(p.info['cmdline'] or []) or (p.info['name'] or "")
            if "God Daemon" not in cmd:
                continue
            m = _PM2_DAEMON_RE.search(cmd)
            home = m.group(1) if m else None
            if not home:
                try:
                    home = p.environ().get("PM2_HOME")
                except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                    home = None
            if not home and pwd:
                try:
                    home = os.path.join(pwd.getpwnam(p.username()).pw_dir, ".pm2")
                except (KeyError, psutil.AccessDenied, psutil.NoSuchProcess):
                    continue
            if home:
                _home(home).add(p.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    # Who holds each listening rpc.sock / pub.sock?
    try:
        with open("/proc/net/unix") as f:
            listeners = _parse_unix_listeners(f.read())
    except OSError:
        listeners = {}
    by_path = {}
    for path, inodes in listeners.items():
        by_path.setdefault(os.path.realpath(path), set()).update(inodes)
    wanted = set()
    for home in daemons_by_home:
        for name in ("rpc.sock", "pub.sock"):
            wanted |= by_path.get(os.path.join(home, name), set())
    owners = _socket_owner_pids(wanted)

    def _holders(home, name):
        out = set()
        for inode in by_path.get(os.path.join(home, name), ()):
            out |= owners.get(inode, set())
        return out

    agent_unit = _cgroup_unit(_proc_cgroup("self"))
    homes = []
    for home, daemons in sorted(daemons_by_home.items()):
        try:
            user = _user_of_uid(os.stat(home).st_uid)
        except OSError:
            user = None
        user = user or _AGENT_USER

        if not _IS_ROOT and user != _AGENT_USER:
            if daemons and home not in _pm2_warned:
                _pm2_warned.add(home)
                log.warning(f"PM2 daemon for {user} ({home}) is running but this agent runs as "
                            f"{_AGENT_USER}. Run the agent as root to report it.")
            continue

        pidfile, pidfile_stale = None, False
        try:
            with open(os.path.join(home, "pm2.pid")) as f:
                pidfile = int(f.read().strip())
            proc = psutil.Process(pidfile)
            if proc.status() == psutil.STATUS_ZOMBIE or not _looks_like_pm2(proc):
                pidfile_stale = True
            else:
                daemons.add(pidfile)
        except (OSError, ValueError):
            pass
        except psutil.NoSuchProcess:
            pidfile_stale = True
        except psutil.AccessDenied:
            daemons.add(pidfile)

        st = {"daemons": daemons, "pidfile": pidfile, "pidfile_stale": pidfile_stale,
              "rpc": _holders(home, "rpc.sock"), "pub": _holders(home, "pub.sock"),
              "units": {}, "main_pids": {}}
        if not daemons and pidfile is None and not st["rpc"] and not st["pub"]:
            continue                       # idle home: PM2 cleanly stopped, or never used
        for pid in daemons:
            cg = _proc_cgroup(pid)
            unit = _cgroup_unit(cg)
            st["units"][pid] = unit
            if (unit.endswith(".service") and unit != agent_unit and "/user@" not in cg
                    and unit not in st["main_pids"]):
                st["main_pids"][unit] = _systemd_main_pid(unit)

        pid, issues = _assess_pm2_home(st, agent_unit)
        homes.append({"user": user, "home": home, "pid": pid,
                      "daemons": sorted(daemons), "issues": issues})

    _pm2_home_cache.update(ts=now, homes=homes)
    return homes


# ---- connect-only PM2 RPC (axon req/rep + amp framing, as used by PM2) ----
# Frame: 1 byte (version 1 << 4 | argc), then per arg a big-endian uint32
# length and the bytes. Args are "s:<str>", "j:<json>" or raw bytes. A request
# is [{"type":"call","method":..,"args":[..]}, "<id>"], and the reply is
# [{"args":[..]} or {"error":..}, "<id>"].
_AMP_VERSION = 1
_AMP_MAX_ARG = 64 * 1024 * 1024
_axon_ids = itertools.count()


def _amp_encode(args):
    out = bytearray([(_AMP_VERSION << 4) | len(args)])
    for a in args:
        if isinstance(a, bytes):
            b = a
        elif isinstance(a, str):
            b = b"s:" + a.encode()
        else:
            b = b"j:" + json.dumps(a).encode()
        out += struct.pack(">I", len(b)) + b
    return bytes(out)


def _amp_decode_arg(b):
    if b[:2] == b"s:":
        return b[2:].decode("utf-8", "replace")
    if b[:2] == b"j:":
        return json.loads(b[2:].decode("utf-8"))
    return b


def _recv_exact(sock, n, deadline):
    buf = bytearray()
    while len(buf) < n:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("PM2 RPC timed out")
        sock.settimeout(left)
        chunk = sock.recv(min(n - len(buf), 1 << 20))
        if not chunk:
            raise ConnectionError("PM2 daemon closed the connection")
        buf += chunk
    return bytes(buf)


def _amp_read(sock, deadline):
    header = _recv_exact(sock, 1, deadline)[0]
    if header >> 4 != _AMP_VERSION:
        raise ValueError(f"unexpected PM2 RPC frame header 0x{header:02x}")
    args = []
    for _ in range(header & 0x0F):
        (n,) = struct.unpack(">I", _recv_exact(sock, 4, deadline))
        if n > _AMP_MAX_ARG:
            raise ValueError("PM2 RPC reply too large")
        args.append(_amp_decode_arg(_recv_exact(sock, n, deadline)))
    return args


def _axon_call(sock, method, *args, timeout=PM2_RPC_TIMEOUT):
    """One RPC over an already-connected socket. Returns the reply's args list."""
    deadline = time.monotonic() + timeout
    msg_id = f"{os.getpid()}:{next(_axon_ids)}"
    sock.settimeout(timeout)
    sock.sendall(_amp_encode([{"type": "call", "method": method, "args": list(args)}, msg_id]))
    while True:
        reply = _amp_read(sock, deadline)
        if reply and reply[-1] == msg_id:
            break
    body = reply[0] if len(reply) > 1 else None
    if not isinstance(body, dict):
        raise ValueError("malformed PM2 RPC reply")
    if "error" in body:
        raise RuntimeError(f"PM2 RPC error: {body.get('error')}")
    return body.get("args") or []


def _pm2_rpc(sock_path, method, *args, timeout=None):
    """Connect-only: never starts a daemon. Fails if nothing is listening at sock_path."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(PM2_RPC_TIMEOUT)
        s.connect(sock_path)
        return _axon_call(s, method, *args, timeout=timeout or PM2_RPC_TIMEOUT)
    finally:
        s.close()


def _pm2_issue_entry(h, issues):
    """An errored pseudo-process, so a broken PM2 control plane shows (and alerts) on the dashboard."""
    cats = []
    for cat, _ in issues:
        if cat not in cats:
            cats.append(cat)
    return {
        "name":        f"⚠ PM2 daemon {h['user']}: {', '.join(cats)}",
        "pm_id":       None,
        "pid":         None,
        "pm2_user":    h["user"],
        "status":      "errored",
        "restarts":    0,
        "cpu_percent": 0,
        "mem_mb":      0,
        "uptime_secs": None,
        "exec_mode":   None,
        "instances":   None,
        "detail":      f"{h['home']}: " + "; ".join(d for _, d in issues),
    }


def _log_pm2_issues(home, issues):
    texts = tuple(d for _, d in issues)
    if _pm2_logged_issues.get(home, ()) == texts:
        return
    if texts:
        log.critical(f"PM2 control plane unhealthy for {home}. Not querying it: " + "; ".join(texts))
    else:
        log.info(f"PM2 control plane for {home} is healthy again")
    _pm2_logged_issues[home] = texts


# One HTTP session for every call to the server: keep-alive reuses the TCP (and
# TLS) connection instead of a new handshake on each report. Main thread only.
_http = requests.Session()

# Public IP is cached — refreshed every N seconds instead of on every single send
_public_ip_cache = {"ip": "unknown", "ts": 0}
PUBLIC_IP_REFRESH_SECS = 600
PUBLIC_IP_RETRY_SECS = 60     # after a failed lookup (no internet / DNS): don't retry every report

# Process objects persist across loop iterations so psutil.cpu_percent() has a
# real baseline to diff against (a fresh Process object always reports 0.0 on
# its first call).
_proc_cache = {}

def get_public_ip():
    """Cached — refreshed at most once every PUBLIC_IP_REFRESH_SECS, not on every send."""
    now = time.time()
    if now - _public_ip_cache["ts"] > PUBLIC_IP_REFRESH_SECS:
        try:
            _public_ip_cache["ip"] = requests.get("https://api.ipify.org", timeout=3).text
            _public_ip_cache["ts"] = now
        except Exception:
            # Keep the last known value; on hosts without internet the lookup can
            # block for seconds (DNS isn't covered by timeout), so wait before retrying.
            _public_ip_cache["ts"] = now - PUBLIC_IP_REFRESH_SECS + PUBLIC_IP_RETRY_SECS
    return _public_ip_cache["ip"]

def get_pm2_processes():
    """
    Every process managed by every PM2 daemon on this machine (e.g. the
    camera analytics workers), so a dead worker shows up in the dashboard
    the same way an offline machine does. Each entry carries pm2_user (the
    daemon it belongs to), since ids repeat across daemons.

    Read-only: asks each daemon over its existing rpc.sock (see the PM2
    section above). A home whose daemon is missing, duplicated or
    ambiguously owned is reported as one errored "⚠ PM2 daemon" entry and is
    never queried.
    """
    now = time.time()
    if now - _pm2_result_cache["ts"] < PM2_REFRESH_SECS:
        return _pm2_result_cache["procs"]
    out = []
    for h in _pm2_homes():
        issues = list(h["issues"])
        procs = []
        if not issues:
            try:
                reply = _pm2_rpc(os.path.join(h["home"], "rpc.sock"), "getMonitorData", {})
                procs = reply[0] if reply and isinstance(reply[0], list) else []
            except Exception as e:
                issues.append(("unreachable", f"rpc.sock query failed: {e}"))
        _log_pm2_issues(h["home"], issues)
        if issues:
            out.append(_pm2_issue_entry(h, issues))
            continue
        for p in procs:
            if not isinstance(p, dict):
                continue
            env = p.get("pm2_env", {}) or {}
            monit = p.get("monit", {}) or {}
            pm_uptime_ms = env.get("pm_uptime")
            uptime_secs = None
            if pm_uptime_ms and env.get("status") == "online":
                uptime_secs = round((time.time() * 1000 - pm_uptime_ms) / 1000, 1)
            out.append({
                "name":         p.get("name"),
                "pm_id":        p.get("pm_id"),
                "pid":          p.get("pid"),
                "pm2_user":     h["user"],
                "status":       env.get("status"),           # online / stopped / errored / ...
                "restarts":     env.get("restart_time", 0),
                "cpu_percent":  monit.get("cpu", 0),
                "mem_mb":       round((monit.get("memory") or 0) / 1024**2, 1),
                "uptime_secs":  uptime_secs,
                "exec_mode":    env.get("exec_mode"),
                "instances":    env.get("instances"),
            })
    _pm2_result_cache.update(ts=now, procs=out)
    return out

def get_gpu_info():
    return hwinfo.gpus() if hwinfo else []


IS_WINDOWS = sys.platform == "win32"
_MEM_TOTAL = psutil.virtual_memory().total or 1


def get_top_processes(limit=20):
    """
    psutil's per-process cpu_percent() needs a prior call on the SAME Process
    object to compute a delta — a freshly created Process always returns 0.0
    on its first call. We keep Process objects alive across loop iterations
    (module-level _proc_cache) so cpu_percent() has a real baseline each time.
    """
    procs = []
    seen_pids = set()

    for p in psutil.process_iter(['pid']):
        pid = p.pid
        seen_pids.add(pid)
        cached = _proc_cache.get(pid)
        if cached is None:
            try:
                cached = psutil.Process(pid)
                cached.cpu_percent(interval=None)  # prime baseline; discard the 0.0
                _proc_cache[pid] = cached
                continue  # no meaningful delta yet on a brand-new process this cycle
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        try:
            with cached.oneshot():                     # one system call for CPU + memory
                procs.append({
                    "pid": pid,
                    "name": cached.name(),
                    "cpu_percent": round(cached.cpu_percent(interval=None), 2),
                    "mem_percent": round(cached.memory_info().rss / _MEM_TOTAL * 100, 2),
                    # status() on Windows walks every thread (seconds for 300+ processes)
                    # and is "running" for practically everything there.
                    "status": "running" if IS_WINDOWS else cached.status(),
                })
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            _proc_cache.pop(pid, None)

    # Drop cached entries for processes that have exited
    for pid in list(_proc_cache.keys()):
        if pid not in seen_pids:
            _proc_cache.pop(pid, None)

    procs.sort(key=lambda x: x["cpu_percent"], reverse=True)
    return procs[:limit]


# ── system details: load, CPU wait, memory breakdown, interfaces, failed services ──
_net_prev = {"t": None, "nics": {}}


def _os_name():
    if IS_WINDOWS:
        build = platform.version().split(".")[-1]
        major = "11" if build.isdigit() and int(build) >= 22000 else platform.release()   # 11 still reports "10"
        edition = platform.win32_edition() or ""
        return f"Windows {major} {edition} (build {build})".replace("  ", " ")
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return f"{platform.system()} {platform.release()}"


_failed_units_cache = {"at": float("-inf"), "value": None}
FAILED_UNITS_EVERY = 60       # seconds; a systemctl fork+exec on every report is wasted work


def _failed_units():
    """Failed systemd units (Linux with systemd); None where that doesn't apply."""
    if IS_WINDOWS or not os.path.isdir("/run/systemd/system"):
        return None
    now = time.monotonic()
    if now - _failed_units_cache["at"] < FAILED_UNITS_EVERY:
        return _failed_units_cache["value"]
    try:
        out = subprocess.run(["systemctl", "list-units", "--state=failed", "--no-legend", "--plain", "--no-pager"],
                             capture_output=True, text=True, timeout=5).stdout
        value = [line.split()[0] for line in out.splitlines() if line.strip()][:50]
    except (OSError, subprocess.SubprocessError):
        value = None
    _failed_units_cache.update(at=now, value=value)
    return value


def _cidrs(addrs):
    """['192.168.1.5/24', ...] from psutil addresses with a netmask."""
    out = []
    for a in addrs:
        if a.family != socket.AF_INET or not a.netmask:
            continue
        try:
            prefix = sum(bin(int(x)).count("1") for x in a.netmask.split("."))
        except ValueError:
            continue
        out.append(f"{a.address}/{prefix}")
    return out


def _interfaces():
    now = time.time()
    try:
        addrs, stats = psutil.net_if_addrs(), psutil.net_if_stats()
        io = psutil.net_io_counters(pernic=True)
    except (OSError, AttributeError):
        return []
    link = getattr(psutil, "AF_LINK", None)
    dt = now - _net_prev["t"] if _net_prev["t"] else None
    out, prev = [], {}
    for name, st in stats.items():
        low = name.lower()
        if low == "lo" or "loopback" in low:
            continue
        c = io.get(name)
        ipv4 = [a.address for a in addrs.get(name, []) if a.family == socket.AF_INET]
        mac = next((a.address for a in addrs.get(name, []) if a.family == link), None)
        real_ip = [ip for ip in ipv4 if not ip.startswith("169.254.")]
        if not st.isup and not real_ip:
            continue                                    # unplugged / disabled / unused virtual adapters
        nic = {"name": name, "ipv4": ipv4[:3], "mac": mac, "up": bool(st.isup),
               "speed_mbps": st.speed or None, "mtu": st.mtu or None,
               "ipv4_cidr": _cidrs(addrs.get(name, []))[:3]}             # address/prefix: which subnet (Topology)
        if c:
            prev[name] = (c.bytes_recv, c.bytes_sent)
            nic.update(rx_bytes=c.bytes_recv, tx_bytes=c.bytes_sent, errors_in=c.errin, errors_out=c.errout,
                       drops_in=c.dropin, drops_out=c.dropout)
            p0 = _net_prev["nics"].get(name)
            if p0 and dt and dt > 0:
                nic["rx_kbs"] = round(max(0, c.bytes_recv - p0[0]) / 1024 / dt, 1)
                nic["tx_kbs"] = round(max(0, c.bytes_sent - p0[1]) / 1024 / dt, 1)
        out.append(nic)
    _net_prev.update(t=now, nics=prev)
    out.sort(key=lambda n: (not n["up"], not [i for i in n["ipv4"] if not i.startswith("169.254.")], n["name"]))
    return out[:32]


def get_system_info():
    """Everything in the system_info column. Each part is best effort."""
    info = {"kernel": platform.version() if IS_WINDOWS else platform.release(), "os_name": _os_name()}
    try:
        info["load_avg"] = [round(x, 2) for x in psutil.getloadavg()]
    except (AttributeError, OSError):
        pass
    try:
        t = psutil.cpu_times_percent(interval=None)
        for k in ("iowait", "steal"):
            if hasattr(t, k):
                info[f"cpu_{k}"] = round(getattr(t, k), 1)
    except (AttributeError, OSError):
        pass
    try:
        vm = psutil.virtual_memory()
        info["ram_available_gb"] = round(vm.available / 1024 ** 3, 2)
        for k in ("cached", "buffers"):
            if hasattr(vm, k):
                info[f"ram_{k}_gb"] = round(getattr(vm, k) / 1024 ** 3, 2)
    except OSError:
        pass
    try:
        info["process_count"] = len(psutil.pids())
        if not IS_WINDOWS:
            info["zombie_count"] = sum(1 for p in psutil.process_iter(["status"])
                                       if p.info.get("status") == psutil.STATUS_ZOMBIE)
    except (OSError, psutil.Error):
        pass
    info["net_interfaces"] = _interfaces()
    info["failed_units"] = _failed_units()
    return info


def collect_metrics():
    cpu_temp = hwinfo.cpu_temperature() if hwinfo else None

    disk_partitions = []
    for p in psutil.disk_partitions():
        if not p.fstype:
            continue
        try:
            du = psutil.disk_usage(p.mountpoint)
        except (PermissionError, OSError):
            continue
        disk_partitions.append({
            "device": p.device,
            "mountpoint": p.mountpoint,
            "fstype": p.fstype,
            "total_gb": round(du.total / 1024**3, 2),
            "used_gb": round(du.used / 1024**3, 2),
            "free_gb": round(du.free / 1024**3, 2),
            "percent": du.percent
        })

    dio = psutil.disk_io_counters()
    nio = psutil.net_io_counters()
    vm, sm, freq = psutil.virtual_memory(), psutil.swap_memory(), psutil.cpu_freq()   # one reading each

    return {
        "cpu_percent": psutil.cpu_percent(interval=0.1),
        "cpu_per_core": psutil.cpu_percent(interval=0.1, percpu=True),
        "cpu_freq_mhz": freq.current if freq else 0,
        "cpu_temp": cpu_temp,
        "ram_total_gb": round(vm.total / 1024**3, 2),
        "ram_used_gb": round(vm.used / 1024**3, 2),
        "ram_percent": vm.percent,
        "swap_total_gb": round(sm.total / 1024**3, 2),
        "swap_used_gb": round(sm.used / 1024**3, 2),
        "swap_percent": sm.percent,
        "gpu_info": get_gpu_info(),
        "system_info": get_system_info(),
        **(appmon.collect(APPS_INTERVAL) if appmon else {}),
        **(inventory.collect() if inventory else {}),
        "disk_partitions": disk_partitions,
        "disk_io": {
            "read_mb": round(dio.read_bytes / 1024**2, 2) if dio else 0,
            "write_mb": round(dio.write_bytes / 1024**2, 2) if dio else 0,
            "read_count": dio.read_count if dio else 0,
            "write_count": dio.write_count if dio else 0
        },
        "net_bytes_sent": nio.bytes_sent,
        "net_bytes_recv": nio.bytes_recv,
        "net_packets_sent": nio.packets_sent,
        "net_packets_recv": nio.packets_recv,
        "top_processes": get_top_processes(20),
        "pm2_processes": get_pm2_processes(),
        "uptime_seconds": round(time.time() - psutil.boot_time(), 2),
        "boot_time": datetime.fromtimestamp(psutil.boot_time(), timezone.utc).isoformat(),
        "public_ip": get_public_ip(),
        "os_version": platform.platform(),
        "hostname": socket.gethostname(),
        "status": "online"
    }

def send_logs(table_name, headers=None, api_url=None):
    """Send new warning/error log entries (logmon.py). Returns how many were sent."""
    col = logmon.collector() if logmon else None
    if col is None or not logmon.due(LOGS_INTERVAL):
        return 0
    try:
        col.set_pm2_homes([h["home"] for h in _pm2_homes()])
    except Exception:            # no PM2 / not Linux
        pass
    batch = col.collect()
    if not batch:
        return 0
    try:
        r = _http.post(f"{api_url or API_URL}/logs", json={"table_name": table_name, "entries": batch},
                          headers=headers or auth_headers(), timeout=10)
    except requests.RequestException as e:
        log.warning(f"Log send error: {e}")             # kept and retried next time
        return 0
    if r.status_code == 200:
        col.sent(len(batch))
        return len(batch)
    if r.status_code in (404, 405) and "Unknown machine" not in r.text:
        col.sent(len(batch))                            # older server without /logs: drop, don't pile up
        if not _logs_unsupported["warned"]:
            _logs_unsupported["warned"] = True
            log.warning("The server does not accept logs yet (update it); log collection is idle.")
        return 0
    log.warning(f"Log send failed: {r.status_code} {r.text[:200]}")
    return 0


def register():
    for attempt in range(1, 61):
        try:
            resp = _http.post(
                f"{API_URL}/register",
                json={
                    "system_name": SYSTEM_NAME,
                    "location": LOCATION,
                    "os_type": platform.system().lower() or "linux",
                    "hostname": socket.gethostname(),
                    "public_ip": get_public_ip(),
                    "interval": INTERVAL,          # so the server knows when a missing report means offline
                },
                headers=auth_headers(),
                timeout=5
            )
            if resp.status_code == 200:
                table_name = resp.json()["table_name"]
                log.info(f"✅ Registered as: {table_name}")
                return table_name
            log.error(f"Register failed: {resp.status_code} {resp.text}")
        except Exception as e:
            log.error(f"Register attempt {attempt}/60: {e}")
        time.sleep(5)
    sys.exit(1)

def startup_banner():
    homes = _pm2_homes(force=True)
    has_pm2 = bool(homes) or shutil.which("pm2") is not None
    for h in homes:
        state = "ok" if h["pid"] else "UNHEALTHY"
        log.info(f"✅ PM2 {h['user']} ({h['home']}): daemon pid(s) {_pids(h['daemons']) or '-'} [{state}]")
        _log_pm2_issues(h["home"], h["issues"])
    log.info("=======================================================")
    log.info("  InfraPulse Agent")
    log.info(f"  System   : {SYSTEM_NAME}")
    log.info(f"  Location : {LOCATION}")
    log.info(f"  Server   : {API_URL}")
    log.info(f"  Hardware : {hwinfo.summary() if hwinfo else 'hwinfo.py missing'}")
    log.info(f"  PM2      : {', '.join(h['user'] for h in homes) or ('installed, no daemon running' if has_pm2 else 'No')} (read-only)")
    log.info(f"  Logs     : {logmon.collector().describe() if logmon and logmon.collector() else 'off'}")
    log.info(f"  Actions  : {actions.describe() if actions else 'off'} (recovery actions an admin approves)")
    log.info(f"  Run as   : {_AGENT_USER}")
    log.info("=======================================================")


def main():
    if actions:
        actions.boot_check()                  # after a pushed update: roll back if this version keeps failing
    startup_banner()
    table_name = register()
    count = 0

    while True:
        data = None
        try:
            data = collect_metrics()
            data["table_name"] = table_name

            resp = _http.post(
                f"{API_URL}/metrics",
                json=data,
                headers=auth_headers(),
                timeout=5
            )
            if resp.status_code != 200 and inventory:
                inventory.requeue(data)                 # resend the snapshot with the next report

            if resp.status_code == 404:
                # The server no longer knows this machine (deleted in InfraPulse): register again.
                log.warning("Server didn't know this machine; registering again.")
                table_name = register()
                continue
            if resp.status_code == 200:
                count += 1
                if count == 1 and actions:
                    actions.update_confirmed()
                gpu_count = len(data['gpu_info'])
                gpu_usage = data['gpu_info'][0]['gpu_percent'] if gpu_count > 0 else 0
                pm2_count = len(data['pm2_processes'])
                pm2_down  = sum(1 for p in data['pm2_processes'] if p['status'] != 'online')
                pm2_users = sorted({p['pm2_user'] for p in data['pm2_processes']})
                pm2_txt   = (f" | PM2: {pm2_count}({pm2_down} down) [{', '.join(pm2_users)}]"
                             if pm2_count else "")
                log.info(f"📊 {count} sent | CPU: {data['cpu_percent']}% | RAM: {data['ram_percent']}% | GPU: {gpu_usage}% ({gpu_count}) | Temp: {data['cpu_temp']}°C{pm2_txt}")
            else:
                log.error(f"Send failed: {resp.status_code}")
        except Exception as e:
            log.error(f"Send error: {e}")
            if data is not None and inventory:
                inventory.requeue(data)
        try:
            if actions:
                actions.poll(API_URL, table_name, auth_headers())
        except Exception as e:
            log.error(f"Recovery actions: {e}")
        try:
            n = send_logs(table_name)
            if n:
                log.info(f"📝 {n} log entries sent")
        except Exception as e:
            log.error(f"Log error: {e}")

        time.sleep(INTERVAL)

if __name__ == "__main__":
    main()
