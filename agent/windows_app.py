"""
InfraPulse Agent for Windows: an app window + system tray around agent.py.

  InfraPulseAgent.exe                 open the app (first run: setup wizard)
  InfraPulseAgent.exe --minimized     start in the tray (used by "Start with Windows")
  InfraPulseAgent.exe --background    no window; used by the boot task ("Server mode")
  InfraPulseAgent.exe --setup --server URL --access-key IPAK... --secret-key S --accept-privacy
                      [--name N] [--location L] [--interval 10] [--dashboard URL] [--server-mode]
                                      silent setup for mass deployment (the secret can
                                      also come from the INFRAPULSE_SECRET_KEY variable)
  InfraPulseAgent.exe --uninstall     remove it from this computer
  InfraPulseAgent.exe --self-test     load every part and exit 0 (used before a pushed update is swapped in)

Pushed updates (opt-in, "Allow agent updates pushed from InfraPulse" / --allow-updates):
the server's public key is saved in agent.json at setup and only an exe whose
SHA-256 is in a manifest signed with it is installed (see actions.py).

The agent connects with the Access key and Secret access key from
InfraPulse → Settings → Agents.

Only one copy sends at a time: whoever sends writes a heartbeat to
%ProgramData%\\InfraPulse\\status.json; an app window that sees a fresh
heartbeat from another process just shows that process's status.
"""
import argparse
import ctypes
import json
import logging
import logging.handlers
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

import requests

APP = "InfraPulse Agent"
VERSION = "1.0.0"
DATA_DIR = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "InfraPulse"
CONFIG = DATA_DIR / "agent.json"
STATUS = DATA_DIR / "status.json"
LOG_FILE = DATA_DIR / "agent.log"
TASK = "InfraPulseAgent"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
USER_INSTALL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / "InfraPulse" / "InfraPulseAgent.exe"
SYSTEM_INSTALL = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "InfraPulse" / "InfraPulseAgent.exe"
# Server mode runs as SYSTEM but agent.json may be writable by the user who set it up, so the update key
# SYSTEM trusts is copied (by the elevated --install-server-mode) to the admin-only Program Files folder.
SYSTEM_UPDATE_KEY = SYSTEM_INSTALL.parent / "update_key.txt"
FROZEN = getattr(sys, "frozen", False)
# Bundled files (logo, icon): inside the exe, or the repo's static/ when run from source.
RES = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parents[1] / "static"
ICON = RES / ("app.ico" if FROZEN else "favicon.ico")
PRIVACY_FILE = RES / "PRIVACY.md" if FROZEN else Path(__file__).resolve().parent / "PRIVACY.md"
INTERVALS = (5, 10, 15, 30, 60, 120, 300)          # seconds between reports
NAME_RE = re.compile(r"^[\w .@()-]{1,60}$")

if sys.stdout is None or sys.stderr is None:          # windowed exe has no console
    sys.stdout = sys.stderr = open(os.devnull, "w")

DATA_DIR.mkdir(parents=True, exist_ok=True)
log = logging.getLogger("infrapulse")
log.setLevel(logging.INFO)
_fh = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
_fh.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%Y-%m-%d %H:%M:%S"))
log.addHandler(_fh)
logging.getLogger("agent").addHandler(_fh)               # agent.py's own messages (GPU, PM2…)


# ── config / status ──────────────────────────────────────────────────────────

def load_config() -> dict | None:
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_config(cfg: dict) -> None:
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG)


def read_status() -> dict:
    try:
        return json.loads(STATUS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def other_sender_alive(interval: int) -> dict | None:
    """Fresh heartbeat from a different process → it is the sender."""
    st = read_status()
    if not st or st.get("pid") == os.getpid():
        return None
    if time.time() - st.get("heartbeat", 0) > max(60, interval * 3):
        return None
    try:
        import psutil
        if not psutil.pid_exists(int(st.get("pid") or 0)):
            return None                               # crashed / killed: its heartbeat is stale
    except (ImportError, ValueError):
        pass
    return st


def interval_label(secs: int) -> str:
    return f"{secs} seconds" if secs < 60 else "1 minute" if secs == 60 else f"{secs // 60} minutes"


def normalize_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        url = "http://" + url
    return url


def _keys_accepted(url: str, access_key: str, secret_key: str) -> bool:
    """True: the ingest API at url accepts the keys. False: url isn't the ingest API.
    Raises RuntimeError when it is the ingest API but refuses the keys."""
    r = requests.get(f"{url}/auth-check", timeout=15,
                     headers={"X-API-Key": secret_key.strip(), "X-Access-Key": access_key.strip()})
    try:
        body = r.json()
    except ValueError:
        return False                          # a web page (e.g. the dashboard), not the API
    if r.status_code == 401 and isinstance(body, dict) and "detail" in body:
        raise RuntimeError(f"The server refused the keys ({body['detail']}). Copy them again from "
                           "InfraPulse → Settings → Agents.")
    return r.status_code == 200 and isinstance(body, dict) and body.get("ok") is True


def test_connection(address: str, access_key: str, secret_key: str) -> dict:
    """Check the address and keys. The address may be the server address (where agents
    send data) or the dashboard address; returns {"server": ..., "dashboard": ...}."""
    url = normalize_url(address)
    try:
        if _keys_accepted(url, access_key, secret_key):
            return {"server": url, "dashboard": ""}
        # Maybe the dashboard: ask it where agents send data.
        try:
            server = normalize_url(requests.get(f"{url}/api/agent/connect-info", timeout=10).json().get("server") or "")
        except (ValueError, AttributeError):
            server = ""
    except requests.exceptions.ConnectionError:
        raise RuntimeError(f"Can't reach {url}. Check the address and that this computer can reach it.") from None
    except requests.exceptions.Timeout:
        raise RuntimeError(f"{url} didn't answer in time.") from None
    except requests.RequestException as e:
        raise RuntimeError(f"Can't use that address: {str(e)[:160]}") from None
    if server and server != url:
        try:
            if _keys_accepted(server, access_key, secret_key):
                return {"server": server, "dashboard": url}
        except requests.RequestException:
            raise RuntimeError(f"{url} is the InfraPulse dashboard. It says agents send data to {server}, "
                               "but that can't be reached. Is the ingest API running (port 8000)?") from None
    raise RuntimeError(f"{url} isn't an InfraPulse server address. Enter the address agents send data to "
                       "(usually port 8000, e.g. http://monitor.local:8000) or the dashboard address.")


def _protect(path: Path) -> None:
    """The settings file holds the secret access key: only SYSTEM, administrators and this user may read it."""
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".strip("\\")
    grants = ["*S-1-5-18:F", "*S-1-5-32-544:F"] + ([f"{user}:F"] if user and not is_admin_system() else [])
    try:
        subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", *grants], capture_output=True,
                       creationflags=0x08000000, timeout=20)
    except (OSError, subprocess.SubprocessError):
        pass


def is_admin_system() -> bool:
    return os.environ.get("USERNAME", "").endswith("$")        # running as SYSTEM (computer account)


ACTION_CHOICES = (("pm2_restart", "Restart a PM2 app"), ("service_restart", "Restart a Windows service"),
                  ("docker_restart", "Restart a Docker container"))


def fetch_update_key(server: str, access_key: str, secret_key: str) -> str:
    """The InfraPulse server's public key for signed updates ("" when the server is too old or unreachable)."""
    try:
        r = requests.get(f"{normalize_url(server)}/agent/update-key", timeout=15,
                         headers={"X-API-Key": secret_key.strip(), "X-Access-Key": access_key.strip()})
        key = r.text.strip() if r.status_code == 200 else ""
    except requests.RequestException:
        return ""
    return key if re.fullmatch(r"[A-Za-z0-9+/]{43}=", key) else ""


def configure(server: str, access_key: str, secret_key: str, name: str, location: str,
              interval: int, dashboard: str = "", allow_actions: list[str] | None = None,
              allow_updates: bool = False) -> dict:
    name, location = name.strip(), (location.strip() or "default")
    for label, v in (("Computer name", name), ("Location", location)):
        if not NAME_RE.match(v):
            raise ValueError(f"{label}: use letters, numbers, spaces and . _ - @ ( ) only (up to 60).")
    if int(interval) not in INTERVALS:
        raise ValueError("Choose how often to report from the list.")
    cfg = {"platform_url": normalize_url(dashboard), "api_url": normalize_url(server),
           "access_key": access_key.strip(), "api_key": secret_key.strip(), "name": name, "location": location,
           "interval": int(interval), "privacy_accepted": datetime.now().isoformat(timespec="seconds"),
           # Recovery actions this computer allows (opt-in; empty = none). See actions.py.
           "allow_actions": [a for a in (allow_actions or []) if a in dict(ACTION_CHOICES)]}
    if allow_updates and FROZEN:
        old = load_config() or {}
        # Keep the key pinned at first setup while the server stays the same; fetch it otherwise.
        key = old.get("update_key") if old.get("api_url") == cfg["api_url"] and old.get("update_key") else \
            fetch_update_key(server, access_key, secret_key)
        if key:
            cfg.update(allow_updates=True, update_key=key)
        else:
            log.warning("Pushed updates stay off: the server didn't give its update key.")
    save_config(cfg)
    _protect(CONFIG)
    log.info("Configured as %s @ %s, reporting every %ss to %s", name, location, cfg["interval"], cfg["api_url"])
    return cfg


def privacy_text() -> str:
    try:
        return PRIVACY_FILE.read_text(encoding="utf-8")
    except OSError:
        return "# Privacy policy\n\nThe privacy policy file is missing from this copy of the agent."


# ── the sender ───────────────────────────────────────────────────────────────

class Sender(threading.Thread):
    """Registers, then collects and sends metrics every interval (agent.py does the measuring)."""

    def __init__(self, cfg: dict, mode: str):
        super().__init__(name="sender", daemon=True)
        self.cfg, self.mode = cfg, mode
        self.stop_event = threading.Event()
        self.state = {"sent": 0, "errors": 0, "last_ok": None, "last_error": None, "table": None}
        self._prev_net = None

    def run(self):
        import agent as core  # noqa: PLC0415  (bundled; reads /opt paths that don't exist on Windows)
        core.API_URL, core.API_KEY = self.cfg["api_url"], self.cfg["api_key"]
        core.SYSTEM_NAME, core.LOCATION = self.cfg["name"], self.cfg["location"]
        try:
            import actions  # noqa: PLC0415
            actions.ALLOWED = set(self.cfg.get("allow_actions") or [])
            if self.mode == "service":                  # SYSTEM: only the key an administrator put in Program Files
                try:
                    key = SYSTEM_UPDATE_KEY.read_text(encoding="ascii").strip()
                except OSError:
                    key = ""
            else:
                key = str(self.cfg.get("update_key") or "")
            actions.UPDATES_ON = bool(self.cfg.get("allow_updates") and key)
            actions.UPDATE_KEY = key
            if actions.updates_supported():
                actions.ALLOWED.add("agent_update")
        except ImportError:
            actions = None
        interval = int(self.cfg.get("interval") or 15)
        headers = {"X-API-Key": self.cfg["api_key"]}
        if self.cfg.get("access_key"):
            headers["X-Access-Key"] = self.cfg["access_key"]
        log.info("Agent started (%s mode): %s @ %s → %s", self.mode, core.SYSTEM_NAME, core.LOCATION, core.API_URL)
        while not self.stop_event.is_set():
            data = None
            try:
                if not self.state["table"]:
                    r = requests.post(f"{core.API_URL}/register", headers=headers, timeout=10, json={
                        "system_name": core.SYSTEM_NAME, "location": core.LOCATION, "os_type": "windows",
                        "hostname": socket.gethostname(), "public_ip": core.get_public_ip(), "interval": interval})
                    if r.status_code != 200:
                        raise RuntimeError(self._explain(r))
                    self.state["table"] = r.json()["table_name"]
                    log.info("Registered as %s", self.state["table"])
                data = core.collect_metrics()
                data["table_name"] = self.state["table"]
                r = requests.post(f"{core.API_URL}/metrics", json=data, headers=headers, timeout=10)
                if r.status_code == 404:
                    self.state["table"] = None            # server forgot us: register again
                    raise RuntimeError("Server didn't know this machine; registering again.")
                if r.status_code != 200:
                    raise RuntimeError(self._explain(r))
                self.state.update(sent=self.state["sent"] + 1, last_ok=time.time(), last_error=None)
                if self.state["sent"] == 1 and actions:
                    actions.update_confirmed()           # first report after a pushed update: keep it
                try:
                    if actions:
                        actions.poll(core.API_URL, self.state["table"], headers)   # only if this computer opted in
                except Exception as e:
                    log.debug("actions: %s", e)
                try:
                    core.send_logs(self.state["table"], headers, core.API_URL)   # Event Log warnings / errors
                except Exception as e:
                    log.debug("logs: %s", e)
            except Exception as e:  # network down, server restarting, bad key… keep trying
                if data is not None and core.inventory:
                    core.inventory.requeue(data)          # resend the snapshot with the next report
                msg = self._plain(e, core.API_URL)
                if msg != self.state["last_error"]:
                    log.warning("Problem: %s", msg)
                self.state.update(errors=self.state["errors"] + 1, last_error=msg)
            self._write_status(data, interval)
            self.stop_event.wait(interval)
        self._write_status(None, interval, stopped=True)
        log.info("Agent stopped")

    @staticmethod
    def _plain(e: Exception, url: str) -> str:
        if isinstance(e, RuntimeError):
            return str(e)
        if isinstance(e, requests.exceptions.ConnectionError):
            return f"Can't reach the server at {url}. Check that it is running and this computer can reach it."
        if isinstance(e, requests.exceptions.Timeout):
            return f"The server at {url} didn't answer in time."
        return f"{e.__class__.__name__}: {str(e)[:160]}"

    @staticmethod
    def _explain(r) -> str:
        if r.status_code == 404 and r.url.rstrip("/").endswith("/register"):
            return (f"{r.url.rsplit('/', 1)[0]} isn't the InfraPulse server address (404). "
                    "Open Settings and check the server address.")
        if r.status_code == 401:
            try:
                detail = r.json().get("detail") or "invalid key"
            except ValueError:
                detail = "invalid key"
            return (f"The server refused the keys ({detail}). Open Settings and enter the keys from "
                    "InfraPulse → Settings → Agents.")
        return f"Server answered {r.status_code}: {r.text[:120]}"

    def _write_status(self, data, interval, stopped=False):
        now = time.time()
        st = {"pid": os.getpid(), "mode": self.mode, "heartbeat": 0 if stopped else now, "interval": interval,
              "name": self.cfg["name"], "location": self.cfg["location"], "api_url": self.cfg["api_url"],
              **{k: self.state[k] for k in ("sent", "errors", "last_ok", "last_error")}}
        if data:
            disks = [d.get("percent") or 0 for d in data.get("disk_partitions") or []]
            st.update(cpu=data.get("cpu_percent"), ram=data.get("ram_percent"), disk=max(disks) if disks else None)
            net = (data.get("net_bytes_recv") or 0, data.get("net_bytes_sent") or 0, now)
            if self._prev_net and now > self._prev_net[2]:
                dt = now - self._prev_net[2]
                st["down_kbs"] = max(0, net[0] - self._prev_net[0]) / 1024 / dt
                st["up_kbs"] = max(0, net[1] - self._prev_net[1]) / 1024 / dt
            self._prev_net = net
        else:
            prev = read_status()
            for k in ("cpu", "ram", "disk", "down_kbs", "up_kbs"):
                st.setdefault(k, prev.get(k) if prev.get("pid") == os.getpid() else None)
        try:
            tmp = STATUS.with_suffix(".tmp")
            tmp.write_text(json.dumps(st), encoding="utf-8")
            os.replace(tmp, STATUS)
        except OSError:
            pass


# ── Windows integration ──────────────────────────────────────────────────────

def exe_path() -> str:
    return sys.executable if FROZEN else f'"{sys.executable}" "{Path(__file__).resolve()}"'


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def run_elevated(*args: str) -> bool:
    """Re-launch this program as administrator (UAC prompt) with args; waits for it."""
    params = " ".join(f'"{a}"' for a in args)
    exe, script = (sys.executable, "") if FROZEN else (sys.executable, f'"{Path(__file__).resolve()}" ')
    SEE_MASK_NOCLOSEPROCESS = 0x40

    class SEI(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_ulong), ("fMask", ctypes.c_ulong), ("hwnd", ctypes.c_void_p),
                    ("lpVerb", ctypes.c_wchar_p), ("lpFile", ctypes.c_wchar_p), ("lpParameters", ctypes.c_wchar_p),
                    ("lpDirectory", ctypes.c_wchar_p), ("nShow", ctypes.c_int), ("hInstApp", ctypes.c_void_p),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", ctypes.c_wchar_p), ("hkeyClass", ctypes.c_void_p),
                    ("dwHotKey", ctypes.c_ulong), ("hIcon", ctypes.c_void_p), ("hProcess", ctypes.c_void_p)]
    sei = SEI(cbSize=ctypes.sizeof(SEI), fMask=SEE_MASK_NOCLOSEPROCESS, lpVerb="runas", lpFile=exe,
              lpParameters=script + params, nShow=0)
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
        return False                                   # UAC cancelled
    ctypes.windll.kernel32.WaitForSingleObject(sei.hProcess, 60000)
    ctypes.windll.kernel32.CloseHandle(sei.hProcess)
    return True


def autostart_enabled() -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "InfraPulseAgent")
            return True
    except OSError:
        return False


def set_autostart(on: bool) -> None:
    """Start in the tray when this user signs in (no admin needed)."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            target = exe_path()
            if FROZEN:                                  # run from a stable place, not Downloads
                USER_INSTALL.parent.mkdir(parents=True, exist_ok=True)
                if Path(sys.executable).resolve() != USER_INSTALL.resolve():
                    shutil.copy2(sys.executable, USER_INSTALL)
                target = f'"{USER_INSTALL}"'
            winreg.SetValueEx(k, "InfraPulseAgent", 0, winreg.REG_SZ, f"{target} --minimized")
        else:
            try:
                winreg.DeleteValue(k, "InfraPulseAgent")
            except OSError:
                pass


def server_mode_enabled() -> bool:
    r = subprocess.run(["schtasks", "/Query", "/TN", TASK], capture_output=True, creationflags=0x08000000)
    return r.returncode == 0


def install_server_mode() -> None:
    """(admin) Boot task running as SYSTEM, from Program Files so normal users can't replace it."""
    target = exe_path()
    if FROZEN:
        SYSTEM_INSTALL.parent.mkdir(parents=True, exist_ok=True)
        if Path(sys.executable).resolve() != SYSTEM_INSTALL.resolve():
            shutil.copy2(sys.executable, SYSTEM_INSTALL)
        target = f'"{SYSTEM_INSTALL}"'
    cfg = load_config() or {}
    try:
        SYSTEM_UPDATE_KEY.parent.mkdir(parents=True, exist_ok=True)
        if cfg.get("allow_updates") and cfg.get("update_key"):
            SYSTEM_UPDATE_KEY.write_text(str(cfg["update_key"]), encoding="ascii")
        elif SYSTEM_UPDATE_KEY.exists():
            SYSTEM_UPDATE_KEY.unlink()
    except OSError as e:
        log.warning("Couldn't save the update key for server mode: %s", e)
    subprocess.run(["schtasks", "/Create", "/TN", TASK, "/TR", f"{target} --background", "/SC", "ONSTART",
                    "/RU", "SYSTEM", "/RL", "HIGHEST", "/F"], check=True, capture_output=True, creationflags=0x08000000)
    subprocess.run(["schtasks", "/End", "/TN", TASK], capture_output=True, creationflags=0x08000000)
    subprocess.run(["schtasks", "/Run", "/TN", TASK], capture_output=True, creationflags=0x08000000)
    log.info("Server mode on: boot task %s created", TASK)


def remove_server_mode() -> None:
    subprocess.run(["schtasks", "/End", "/TN", TASK], capture_output=True, creationflags=0x08000000)
    subprocess.run(["schtasks", "/Delete", "/TN", TASK, "/F"], capture_output=True, creationflags=0x08000000)
    log.info("Server mode off: boot task removed")


def _delete_later(path: Path) -> None:
    """Delete a folder a moment after we exit (a running exe can't delete itself)."""
    if not path.exists():
        return
    subprocess.Popen(f'cmd /c ping -n 3 127.0.0.1 >nul & rmdir /s /q "{path}"',
                     creationflags=0x08000000 | 0x00000008, close_fds=True)   # no window, detached


def remove_server_files() -> None:
    """(admin) Boot task + the Program Files copy."""
    remove_server_mode()
    _delete_later(SYSTEM_INSTALL.parent)


def uninstall(ask_admin=True) -> list[str]:
    """Remove everything this app added to the computer. Returns what was done."""
    done = []
    try:
        if autostart_enabled():
            set_autostart(False)
            done.append("Start with Windows turned off")
    except OSError:
        pass
    if server_mode_enabled():
        if is_admin():
            remove_server_files()
            done.append("Server mode removed")
        elif ask_admin and run_elevated("--remove-server-files"):
            done.append("Server mode removed")
        else:
            done.append("Server mode NOT removed (needs administrator)")
    for h in list(log.handlers) + list(logging.getLogger("agent").handlers):
        if isinstance(h, logging.FileHandler):
            h.close()
    shutil.rmtree(DATA_DIR, ignore_errors=True)
    done.append("Settings and logs deleted")
    if USER_INSTALL.parent.exists():
        _delete_later(USER_INSTALL.parent)
        done.append("Installed copy removed")
    return done


# ── the app window (native Windows look) ─────────────────────────────────────

PAD = 12
GREY, GREEN, AMBER, RED = "#5f5f5f", "#107c10", "#9d5d00", "#c42b1c"
STEPS = (("Welcome to InfraPulse Agent setup", "This wizard connects this computer to your InfraPulse server."),
         ("Privacy policy", "Please read the following before continuing."),
         ("Connect to the server", "Enter the server address and the keys from InfraPulse → Settings → Agents."),
         ("This computer", "Choose how this computer appears in InfraPulse and how often it reports."),
         ("Options", "Choose when the agent runs. You can change these later in Settings."),
         ("Ready to connect", "Check the settings, then click Connect."))


class Grid:
    """Label / field rows, like a Windows dialog."""

    def __init__(self, parent):
        self.p, self.r = parent, 0
        parent.columnconfigure(1, weight=1)

    def entry(self, label, value="", show=""):
        ttk.Label(self.p, text=label).grid(row=self.r, column=0, sticky="w", padx=(0, PAD), pady=3)
        e = ttk.Entry(self.p, show=show, width=44)
        e.insert(0, value)
        e.grid(row=self.r, column=1, sticky="ew", pady=3)
        self.r += 1
        return e

    def combo(self, label, values, index):
        ttk.Label(self.p, text=label).grid(row=self.r, column=0, sticky="w", padx=(0, PAD), pady=3)
        c = ttk.Combobox(self.p, values=values, state="readonly", width=26)
        c.current(index)
        c.grid(row=self.r, column=1, sticky="w", pady=3)
        self.r += 1
        return c

    def note(self, text):
        ttk.Label(self.p, text=text, foreground=GREY).grid(row=self.r, column=1, sticky="w", pady=(0, 4))
        self.r += 1

    def widget(self, w, **kw):
        w.grid(row=self.r, column=1, sticky="w", **{"pady": 3, **kw})
        self.r += 1
        return w

    def value(self, label, text):
        ttk.Label(self.p, text=label).grid(row=self.r, column=0, sticky="w", padx=(0, PAD), pady=2)
        v = ttk.Label(self.p, text=text)
        v.grid(row=self.r, column=1, sticky="w", pady=2)
        self.r += 1
        return v


INTERVAL_LABELS = [interval_label(v) + (" (recommended)" if v == 10 else "") for v in INTERVALS]


class App:
    def __init__(self, start_minimized: bool):
        self.root = tk.Tk()
        self.root.title(APP)
        try:
            self.root.iconbitmap(str(ICON))
        except tk.TclError:
            pass
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Title.TLabel", font=("Segoe UI", 12))
        self.cfg = load_config()
        self.sender: Sender | None = None
        self.tray = None
        self.frame = None
        self.v: dict = {}
        self._log_mtime = 0.0
        try:
            self._logo = tk.PhotoImage(file=str(RES / "logo.png")).subsample(6, 6)
        except tk.TclError:
            self._logo = None
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        if self.cfg:
            self.show_main()
            self.start_sending()
        else:
            self.show_wizard()
        self._tray()
        if start_minimized and self.cfg:
            self.root.withdraw()
        self.root.after(1000, self.refresh)

    def _size(self, w, h):
        """Window size in 96-dpi pixels, scaled for this screen."""
        k = self.root.winfo_fpixels("1i") / 96
        self.root.minsize(int(w * k * 0.9), int(h * k * 0.85))
        self.root.geometry(f"{int(w * k)}x{int(h * k)}")

    def _swap(self):
        if self.frame is not None:
            self.frame.destroy()
        self.v = {}
        self.root.unbind("<Return>")
        self.frame = ttk.Frame(self.root)
        self.frame.pack(fill="both", expand=True)
        return self.frame

    def _bg(self, fn, done):
        """Run fn on a worker thread; call done(result, error) on the UI thread."""
        out: dict = {}

        def work():
            try:
                out["ok"] = fn()
            except Exception as e:  # reported in the window
                out["err"] = str(e)

        def poll():
            if not out:
                self.root.after(100, poll)
            else:
                done(out.get("ok"), out.get("err"))
        threading.Thread(target=work, daemon=True).start()
        self.root.after(100, poll)

    # ── shared field groups (wizard pages and the Settings tab) ──
    def _connection_fields(self, g: Grid, vals: dict) -> dict:
        f = {"server": g.entry("Server address:", vals.get("server", ""))}
        g.note("Where agents send data (port 8000). The dashboard address also works.")
        f["access"] = g.entry("Access key:", vals.get("access", ""))
        f["secret"] = g.entry("Secret access key:", vals.get("secret", ""), show="•")
        show = tk.BooleanVar(value=False)
        g.widget(ttk.Checkbutton(g.p, text="Show secret access key", variable=show,
                                 command=lambda: f["secret"].config(show="" if show.get() else "•")))
        return f

    def _computer_fields(self, g: Grid, vals: dict) -> dict:
        iv = vals.get("interval", 10)
        return {"name": g.entry("Computer name:", vals.get("name", socket.gethostname())),
                "location": g.entry("Location:", vals.get("location", "default")),
                "interval": g.combo("Send data every:", INTERVAL_LABELS, INTERVALS.index(iv if iv in INTERVALS else 10))}

    @staticmethod
    def _read(fields: dict) -> dict:
        out = {}
        for k, w in fields.items():
            if isinstance(w, ttk.Combobox):
                out[k] = INTERVALS[w.current()]
            elif isinstance(w, tk.BooleanVar):
                out[k] = w.get()
            else:
                out[k] = w.get().strip()
        return out

    @staticmethod
    def _check_computer(v: dict) -> str | None:
        for label, key in (("Computer name", "name"), ("Location", "location")):
            if not NAME_RE.match(v.get(key) or ""):
                return f"{label}: use letters, numbers, spaces and . _ - @ ( ) only (up to 60)."
        return None

    def _apply(self, v: dict) -> None:
        """Save settings and (re)start reporting with them."""
        self.cfg = configure(v["server"], v["access"], v["secret"], v["name"], v["location"] or "default",
                             v["interval"], v.get("dashboard", ""), v.get("allow_actions", self.cfg.get("allow_actions") if self.cfg else []),
                             v.get("allow_updates", bool(self.cfg.get("allow_updates")) if self.cfg else False))
        self.stop_sending()
        if FROZEN:                                           # from source, never touch this user's start-up
            try:
                set_autostart(v["autostart"])
            except OSError as e:
                log.warning("Couldn't change Start with Windows: %s", e)
        if v["server_mode"] or server_mode_enabled():
            # (re)installing restarts the boot task so it uses the new settings
            if not run_elevated("--install-server-mode" if v["server_mode"] else "--remove-server-mode"):
                messagebox.showwarning(APP, "Administrator permission is needed to change server mode. "
                                            "The agent runs in this app instead.", parent=self.root)
        if not server_mode_enabled():
            self.start_sending()

    # ── first-run wizard ──
    def show_wizard(self):
        self.wiz = {"accepted": False, "server": "", "access": "", "secret": "", "dashboard": "",
                    "name": socket.gethostname(), "location": "default", "interval": 10,
                    "autostart": True, "server_mode": False, "tested": None, "allow_actions": [], "allow_updates": True}
        self._size(560, 440)
        self._wstep(0)

    def _wstep(self, i):
        f = self._swap()
        self.step, self._collect = i, None
        last = len(STEPS) - 1
        title, sub = STEPS[i]
        banner = tk.Frame(f, bg="white")
        banner.pack(fill="x")
        inner = tk.Frame(banner, bg="white")
        inner.pack(fill="x", padx=PAD + 4, pady=10)
        if self._logo:
            tk.Label(inner, image=self._logo, bg="white").pack(side="right")
        tk.Label(inner, text=title, bg="white", font=("Segoe UI", 9, "bold")).pack(anchor="w")
        tk.Label(inner, text=sub, bg="white").pack(anchor="w", padx=(14, 0), pady=(2, 0))
        ttk.Separator(f).pack(fill="x")

        bottom = ttk.Frame(f, padding=(PAD, 10, PAD, PAD))
        bottom.pack(side="bottom", fill="x")
        ttk.Separator(f).pack(side="bottom", fill="x")
        ttk.Button(bottom, text="Cancel", command=self._wcancel).pack(side="right")
        self.next_btn = ttk.Button(bottom, text="Connect" if i == last else "Next >", command=self._wnext, default="active")
        self.next_btn.pack(side="right", padx=(0, 8))
        self.back_btn = ttk.Button(bottom, text="< Back", command=lambda: self._wgo(i - 1))
        self.back_btn.pack(side="right")
        if i == 0:
            self.back_btn.state(["disabled"])
        ttk.Label(bottom, text=f"Step {i + 1} of {last + 1}", foreground=GREY).pack(side="left")

        body = ttk.Frame(f, padding=(PAD * 2, PAD, PAD * 2, 0))
        body.pack(fill="both", expand=True)
        self.msg = ttk.Label(body, text="", wraplength=500, foreground=RED)
        self.msg.pack(side="bottom", anchor="w", pady=(0, 6))
        (self._p_welcome, self._p_privacy, self._p_connection, self._p_computer, self._p_options, self._p_finish)[i](body)
        self.root.bind("<Return>", lambda e: self._wnext())

    def _wgo(self, i):
        if self._collect:
            self._collect(quiet=True)
        self._wstep(i)

    def _wnext(self):
        if "disabled" in self.next_btn.state():
            return
        err = self._collect() if self._collect else None
        if err == "wait":
            return
        if err:
            self.msg.config(text=err, foreground=RED)
            return
        if self.step == len(STEPS) - 1:
            self._wfinish()
        else:
            self._wstep(self.step + 1)

    def _wcancel(self):
        if messagebox.askyesno(APP, "Cancel setup? The agent won't be connected.", parent=self.root):
            self.quit()

    def _p_welcome(self, body):
        for text, pad in (("InfraPulse Agent sends this computer's health (CPU, memory, disks, network and "
                           "running programs) to your organisation's InfraPulse server, so your IT team can "
                           "watch it and get alerts.", 0),
                          ("You will need:", 12),
                          ("•  The server address (ask your IT team), e.g. http://monitor.local:8000", 4),
                          ("•  The Access key and Secret access key from InfraPulse → Settings → Agents", 2),
                          ("Click Next to continue.", 16)):
            ttk.Label(body, text=text, wraplength=500, justify="left").pack(anchor="w", pady=(pad, 0))

    def _p_privacy(self, body):
        box = ttk.Frame(body)
        box.pack(fill="both", expand=True)
        t = tk.Text(box, wrap="word", height=12, relief="solid", borderwidth=1, font=("Segoe UI", 9), padx=8, pady=6)
        sb = ttk.Scrollbar(box, orient="vertical", command=t.yview)
        t.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        t.pack(side="left", fill="both", expand=True)
        t.tag_configure("h1", font=("Segoe UI", 11, "bold"), spacing3=4)
        t.tag_configure("h2", font=("Segoe UI", 9, "bold"), spacing1=8, spacing3=2)
        t.tag_configure("li", lmargin1=4, lmargin2=18)
        for line in privacy_text().splitlines():
            plain = re.sub(r"\*\*|`", "", line)
            if plain.startswith("# "):
                t.insert("end", plain[2:] + "\n", "h1")
            elif plain.startswith("## "):
                t.insert("end", plain[3:] + "\n", "h2")
            elif plain.startswith("- "):
                t.insert("end", "•  " + plain[2:] + "\n", "li")
            elif plain.startswith("  ") and plain.strip():
                t.delete("end-2c")                                 # continuation of the previous line
                t.insert("end", " " + plain.strip() + "\n", "li")
            else:
                t.insert("end", plain + "\n")
        t.config(state="disabled")
        choice = tk.StringVar(value="yes" if self.wiz["accepted"] else "no")
        ttk.Radiobutton(body, text="I accept the privacy policy", variable=choice, value="yes").pack(anchor="w", pady=(8, 0))
        ttk.Radiobutton(body, text="I do not accept the privacy policy", variable=choice, value="no").pack(anchor="w")

        def sync(*_):
            self.wiz["accepted"] = choice.get() == "yes"
            self.next_btn.state(["!disabled"] if self.wiz["accepted"] else ["disabled"])
        choice.trace_add("write", sync)
        sync()

    def _p_connection(self, body):
        form = ttk.Frame(body)
        form.pack(fill="x")
        g = Grid(form)
        fields = self._connection_fields(g, self.wiz)
        test_btn = g.widget(ttk.Button(form, text="Test connection"), pady=(8, 0))

        def vals():
            return fields["server"].get().strip(), fields["access"].get().strip(), fields["secret"].get().strip()

        def run_test(then_next=False):
            v = vals()
            if not all(v):
                self.msg.config(text="Server address, access key and secret access key are all needed.", foreground=RED)
                return
            for b in (self.next_btn, self.back_btn, test_btn):
                b.state(["disabled"])
            self.msg.config(text="Testing the connection…", foreground=GREY)

            def done(res, err):
                if not test_btn.winfo_exists():
                    return
                for b in (self.next_btn, self.back_btn, test_btn):
                    b.state(["!disabled"])
                if err:
                    self.msg.config(text=err, foreground=RED)
                    return
                self.wiz.update(server=res["server"], access=v[1], secret=v[2], tested=(res["server"], v[1], v[2]))
                if res["dashboard"]:
                    self.wiz["dashboard"] = res["dashboard"]
                fields["server"].delete(0, "end")
                fields["server"].insert(0, res["server"])
                if then_next:
                    self._wstep(self.step + 1)
                else:
                    self.msg.config(text=f"Connected. {res['server']} accepted the keys.", foreground=GREEN)
            self._bg(lambda: test_connection(*v), done)

        def collect(quiet=False):
            v = vals()
            if self.wiz["tested"] and v[0] in (self.wiz["tested"][0],) and v[1:] == self.wiz["tested"][1:]:
                return None
            self.wiz.update(server=v[0], access=v[1], secret=v[2], tested=None)
            if quiet:
                return None
            run_test(then_next=True)
            return "wait"
        test_btn.configure(command=run_test)
        self._collect = collect
        fields["server" if not self.wiz["server"] else "access" if not self.wiz["access"] else "secret"].focus_set()

    def _p_computer(self, body):
        form = ttk.Frame(body)
        form.pack(fill="x")
        g = Grid(form)
        fields = self._computer_fields(g, self.wiz)
        g.note("Shorter is more detailed; longer uses less network and storage.")

        def collect(quiet=False):
            self.wiz.update(self._read(fields))
            self.wiz["location"] = self.wiz["location"] or "default"
            return None if quiet else self._check_computer(self.wiz)
        self._collect = collect
        fields["name"].focus_set()

    def _p_options(self, body):
        auto = tk.BooleanVar(value=self.wiz["autostart"])
        srv = tk.BooleanVar(value=self.wiz["server_mode"])
        ttk.Checkbutton(body, text="Start with Windows when I sign in", variable=auto).pack(anchor="w")
        ttk.Label(body, text="Runs in the notification area while you are signed in.", foreground=GREY).pack(anchor="w", padx=(20, 0))
        ttk.Checkbutton(body, text="Server mode: run at startup, even when nobody is signed in", variable=srv).pack(anchor="w", pady=(10, 0))
        ttk.Label(body, text="For servers. Needs administrator permission.", foreground=GREY).pack(anchor="w", padx=(20, 0))
        form = ttk.Frame(body)
        form.pack(fill="x", pady=(16, 0))
        g = Grid(form)
        dash = g.entry("Dashboard address:", self.wiz["dashboard"])
        g.note("Optional: the InfraPulse web page, for Open dashboard")
        ttk.Label(body, text="Recovery actions (optional, off by default)", font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(16, 0))
        ttk.Label(body, text="Let InfraPulse admins restart these on this computer. Each restart must be approved by an "
                             "admin and is logged. Nothing else can ever be run.", foreground=GREY, wraplength=440).pack(anchor="w")
        act_vars = {}
        for key, label in ACTION_CHOICES:
            act_vars[key] = tk.BooleanVar(value=key in self.wiz.get("allow_actions", []))
            ttk.Checkbutton(body, text=label, variable=act_vars[key]).pack(anchor="w", padx=(4, 0))

        upd = tk.BooleanVar(value=self.wiz.get("allow_updates", True))
        ttk.Checkbutton(body, text="Allow agent updates pushed from InfraPulse", variable=upd).pack(anchor="w", pady=(12, 0))
        ttk.Label(body, text="Admins can update this agent without visiting the computer. Only a version signed by your "
                             "InfraPulse server is installed, and it rolls back if it fails.", foreground=GREY, wraplength=440).pack(anchor="w", padx=(20, 0))

        def collect(quiet=False):
            self.wiz.update(autostart=auto.get(), server_mode=srv.get(), dashboard=dash.get().strip(),
                            allow_actions=[k for k, v in act_vars.items() if v.get()], allow_updates=upd.get())
        self._collect = collect

    def _p_finish(self, body):
        w = self.wiz
        ttk.Label(body, text="InfraPulse Agent is ready to connect with these settings:").pack(anchor="w", pady=(0, 8))
        form = ttk.Frame(body)
        form.pack(fill="x", padx=(14, 0))
        g = Grid(form)
        secret = w["secret"]
        for label, value in (("Server address:", w["server"]), ("Access key:", w["access"]),
                             ("Secret access key:", "•" * 8 + secret[-4:] if len(secret) > 8 else "•" * 8),
                             ("Computer name:", w["name"]), ("Location:", w["location"]),
                             ("Sends data every:", interval_label(w["interval"])),
                             ("Start with Windows:", "Yes" if w["autostart"] else "No"),
                             ("Server mode:", "Yes" if w["server_mode"] else "No"),
                             ("Dashboard:", w["dashboard"] or "—"),
                             ("Recovery actions:", ", ".join(dict(ACTION_CHOICES)[a] for a in w.get("allow_actions", [])) or "Off"),
                             ("Pushed updates:", "Allowed" if w.get("allow_updates") else "Off")):
            g.value(label, value)

    def _wfinish(self):
        try:
            self._apply(self.wiz)
        except (ValueError, OSError) as e:
            self.msg.config(text=f"Couldn't save the settings: {e}", foreground=RED)
            return
        self.show_main()

    # ── main window: Status / Settings / Log ──
    def show_main(self, tab=0):
        f = self._swap()
        self._size(560, 640)
        bottom = ttk.Frame(f, padding=(PAD, 8, PAD, PAD))
        bottom.pack(side="bottom", fill="x")
        ttk.Button(bottom, text="Close", command=self.hide).pack(side="right")
        ttk.Button(bottom, text="Open dashboard", command=self._open_dashboard).pack(side="right", padx=(0, 8))
        nb = ttk.Notebook(f)
        nb.pack(fill="both", expand=True, padx=PAD, pady=(PAD, 0))
        self.nb = nb
        tabs = []
        for name, build in (("Status", self._status_tab), ("Settings", self._settings_tab), ("Log", self._log_tab)):
            t = ttk.Frame(nb, padding=PAD)
            nb.add(t, text=name)
            build(t)
            tabs.append(t)
        nb.select(tabs[tab])
        nb.bind("<<NotebookTabChanged>>", lambda e: self._paint_log(force=True))

    def _status_tab(self, t):
        top = ttk.Frame(t)
        top.pack(fill="x")
        self.v["state"] = ttk.Label(top, text="Starting…", style="Title.TLabel")
        self.v["state"].pack(side="left")
        self.toggle_btn = ttk.Button(top, text="Stop", command=self._toggle_sending)
        self.toggle_btn.pack(side="right")

        conn = ttk.LabelFrame(t, text="Connection", padding=(PAD, 6))
        conn.pack(fill="x", pady=(PAD, 0))
        g = Grid(conn)
        for k, label in (("name", "Computer:"), ("server", "Sending to:"), ("every", "Sends every:"), ("mode", "Runs as:"),
                         ("last", "Last report:"), ("sent", "Reports sent:"), ("error", "Last problem:")):
            self.v[k] = g.value(label, "–")
        self.v["error"].configure(wraplength=380, justify="left")

        now = ttk.LabelFrame(t, text="This computer now", padding=(PAD, 6))
        now.pack(fill="x", pady=(PAD, 0))
        now.columnconfigure(1, weight=1)
        self.bars = {}
        for r, (k, label) in enumerate((("cpu", "CPU:"), ("ram", "Memory:"), ("disk", "Fullest disk:"))):
            ttk.Label(now, text=label).grid(row=r, column=0, sticky="w", padx=(0, PAD), pady=3)
            bar = ttk.Progressbar(now, maximum=100)
            bar.grid(row=r, column=1, sticky="ew", pady=3)
            pct = ttk.Label(now, text="–", width=5, anchor="e")
            pct.grid(row=r, column=2, sticky="e", padx=(8, 0))
            self.bars[k] = (bar, pct)
        ttk.Label(now, text="Network:").grid(row=3, column=0, sticky="w", padx=(0, PAD), pady=3)
        self.v["net"] = ttk.Label(now, text="–")
        self.v["net"].grid(row=3, column=1, columnspan=2, sticky="w", pady=3)

        ttk.Button(t, text="Uninstall…", command=self._uninstall).pack(side="bottom", anchor="w", pady=(PAD, 0))

    def _settings_tab(self, t):
        cfg = self.cfg or {}
        vals = {"server": cfg.get("api_url", ""), "access": cfg.get("access_key", ""), "secret": cfg.get("api_key", ""),
                "name": cfg.get("name", ""), "location": cfg.get("location", "default"),
                "interval": int(cfg.get("interval") or 10)}
        conn = ttk.LabelFrame(t, text="Server", padding=(PAD, 6))
        conn.pack(fill="x")
        g = Grid(conn)
        fields = self._connection_fields(g, vals)
        fields["dashboard"] = g.entry("Dashboard address:", cfg.get("platform_url", ""))

        comp = ttk.LabelFrame(t, text="This computer", padding=(PAD, 6))
        comp.pack(fill="x", pady=(PAD, 0))
        fields.update(self._computer_fields(Grid(comp), vals))

        opts = ttk.LabelFrame(t, text="Startup", padding=(PAD, 6))
        opts.pack(fill="x", pady=(PAD, 0))
        fields["autostart"] = tk.BooleanVar(value=autostart_enabled())
        fields["server_mode"] = tk.BooleanVar(value=server_mode_enabled())
        ttk.Checkbutton(opts, text="Start with Windows when I sign in", variable=fields["autostart"]).pack(anchor="w")
        ttk.Checkbutton(opts, text="Server mode: run at startup, even when nobody is signed in (administrator)",
                        variable=fields["server_mode"]).pack(anchor="w", pady=(4, 0))
        fields["allow_updates"] = tk.BooleanVar(value=bool(cfg.get("allow_updates")))
        ttk.Checkbutton(opts, text="Allow agent updates pushed from InfraPulse (signed by the server)",
                        variable=fields["allow_updates"]).pack(anchor="w", pady=(4, 0))

        row = ttk.Frame(t)
        row.pack(fill="x", pady=(PAD, 0))
        msg = ttk.Label(t, text="", wraplength=480, foreground=GREY)
        msg.pack(fill="x", pady=(6, 0))
        save = ttk.Button(row, text="Save")
        save.pack(side="right")
        test = ttk.Button(row, text="Test connection")
        test.pack(side="left")

        def check(and_save: bool):
            v = self._read(fields)
            if not (v["server"] and v["access"] and v["secret"]):
                msg.config(text="Server address, access key and secret access key are all needed.", foreground=RED)
                return
            err = self._check_computer(v)
            if and_save and err:
                msg.config(text=err, foreground=RED)
                return
            for b in (save, test):
                b.state(["disabled"])
            msg.config(text="Testing the connection…", foreground=GREY)

            def done(res, error):
                if not save.winfo_exists():
                    return
                for b in (save, test):
                    b.state(["!disabled"])
                if error:
                    msg.config(text=error, foreground=RED)
                    return
                fields["server"].delete(0, "end")
                fields["server"].insert(0, res["server"])
                if res["dashboard"] and not v["dashboard"]:
                    fields["dashboard"].insert(0, res["dashboard"])
                if not and_save:
                    msg.config(text=f"Connected. {res['server']} accepted the keys.", foreground=GREEN)
                    return
                v.update(server=res["server"], dashboard=v["dashboard"] or res["dashboard"])
                try:
                    self._apply(v)
                except (ValueError, OSError) as e:
                    msg.config(text=f"Couldn't save the settings: {e}", foreground=RED)
                    return
                msg.config(text="Saved. The agent is now using these settings.", foreground=GREEN)
            self._bg(lambda: test_connection(v["server"], v["access"], v["secret"]), done)
        save.configure(command=lambda: check(True))
        test.configure(command=lambda: check(False))

    def _log_tab(self, t):
        bar = ttk.Frame(t)
        bar.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(bar, text="Open log folder", command=lambda: os.startfile(DATA_DIR)).pack(side="left")
        box = ttk.Frame(t)
        box.pack(fill="both", expand=True)
        self.logbox = tk.Text(box, wrap="none", font=("Consolas", 9), relief="solid", borderwidth=1, state="disabled")
        sy = ttk.Scrollbar(box, orient="vertical", command=self.logbox.yview)
        sx = ttk.Scrollbar(box, orient="horizontal", command=self.logbox.xview)
        self.logbox.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        sy.pack(side="right", fill="y")
        sx.pack(side="bottom", fill="x")
        self.logbox.pack(side="left", fill="both", expand=True)
        self._log_mtime = 0.0

    def _open_dashboard(self):
        url = (self.cfg or {}).get("platform_url", "")
        if url:
            webbrowser.open(url)
        else:
            messagebox.showinfo(APP, "No dashboard address is set. Add it on the Settings tab.", parent=self.root)

    def _uninstall(self):
        if not messagebox.askyesno(APP, "Uninstall InfraPulse Agent from this computer?\n\n"
                                   "It stops reporting, removes startup and server mode, and deletes its settings "
                                   "and logs. The computer stays listed in InfraPulse as offline until an admin removes it.",
                                   icon="warning", parent=self.root):
            return
        self.stop_sending()
        done = uninstall()
        messagebox.showinfo(APP, "InfraPulse Agent was uninstalled.\n\n• " + "\n• ".join(done)
                            + "\n\nYou can delete InfraPulseAgent.exe from your Downloads folder.", parent=self.root)
        self.quit()

    def _toggle_sending(self):
        if self.sender and self.sender.is_alive():
            self.stop_sending()
        else:
            self.start_sending()

    def start_sending(self):
        if not self.cfg or (self.sender and self.sender.is_alive()):
            return
        if other_sender_alive(int(self.cfg.get("interval") or 15)):
            return                           # the background service is sending; just show it
        self.sender = Sender(self.cfg, "app")
        self.sender.start()

    def stop_sending(self):
        if self.sender and self.sender.is_alive():
            self.sender.stop_event.set()
            self.sender.join(timeout=5)
        self.sender = None

    def refresh(self):
        try:
            if self.cfg and "state" in self.v and self.v["state"].winfo_exists():
                self._paint()
                self._paint_log()
        finally:
            self.root.after(1000, self.refresh)

    def _paint(self):
        interval = int(self.cfg.get("interval") or 15)
        mine = self.sender is not None and self.sender.is_alive()
        other = None if mine else other_sender_alive(interval)
        st = read_status() if (mine or other) else {}
        if mine and st.get("pid") != os.getpid():
            st = {}
        fresh = st.get("last_ok") and time.time() - st["last_ok"] <= max(60, interval * 3)
        if other:
            text, color, mode = "● Running as a background service", GREEN, "Background service (server mode)"
        elif mine and not fresh and st.get("last_error"):
            text, color, mode = "● Can't send data", AMBER, "This app (while you're signed in)"
        elif mine:
            text, color, mode = "● Connected", GREEN, "This app (while you're signed in)"
        else:
            text, color, mode = "○ Stopped", RED, "Stopped"
        self.v["state"].config(text=text, foreground=color)
        self.toggle_btn.config(text="Stop" if mine else "Start")
        self.toggle_btn.state(["disabled"] if other else ["!disabled"])
        for k, (bar, pct) in self.bars.items():
            val = st.get(k)
            bar["value"] = val or 0
            pct.config(text="–" if val is None else f"{val:.0f}%")
        self.v["net"].config(text=f"↓ {st['down_kbs']:.0f} KB/s    ↑ {st.get('up_kbs') or 0:.0f} KB/s"
                             if st.get("down_kbs") is not None else "–")
        self.v["name"].config(text=f"{self.cfg['name']}  ({self.cfg['location']})")
        self.v["server"].config(text=self.cfg.get("api_url", "–"))
        self.v["every"].config(text=interval_label(interval))
        self.v["mode"].config(text=mode)
        last = st.get("last_ok")
        self.v["last"].config(text=f"{datetime.fromtimestamp(last):%H:%M:%S}  ({int(time.time() - last)} s ago)" if last else "–")
        self.v["sent"].config(text=str(st.get("sent", "–")))
        err = st.get("last_error")
        self.v["error"].config(text=err or "None", foreground=AMBER if err else "")

    def _paint_log(self, force=False):
        if not hasattr(self, "logbox") or not self.logbox.winfo_exists():
            return
        try:
            mtime = LOG_FILE.stat().st_mtime
        except OSError:
            mtime = 0.0
        if not force and mtime == self._log_mtime:
            return
        self._log_mtime = mtime
        try:
            lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]
        except OSError:
            lines = ["(no log yet)"]
        at_end = self.logbox.yview()[1] >= 0.999
        self.logbox.config(state="normal")
        self.logbox.delete("1.0", "end")
        self.logbox.insert("end", "\n".join(lines))
        self.logbox.config(state="disabled")
        if at_end or force:
            self.logbox.see("end")

    # ── tray ──
    def _tray(self):
        try:
            import pystray
            from PIL import Image
        except ImportError:
            return
        try:
            img = Image.open(RES / "logo.png")
        except OSError:
            img = Image.new("RGB", (64, 64), "#38b0f8")
        menu = pystray.Menu(
            pystray.MenuItem("Open InfraPulse Agent", lambda: self.root.after(0, self.show), default=True),
            pystray.MenuItem("Settings", lambda: self.root.after(0, lambda: self.show(tab=1))),
            pystray.MenuItem("Open dashboard", lambda: self.root.after(0, self._open_dashboard)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda: self.root.after(0, self.quit)),
        )
        self.tray = pystray.Icon("InfraPulseAgent", img, APP, menu)
        self.tray.run_detached()

    def show(self, tab=None):
        if tab is not None and self.cfg and hasattr(self, "nb") and self.nb.winfo_exists():
            self.nb.select(tab)
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def hide(self):
        if self.tray is None or not self.cfg:
            self.quit()
            return
        self.root.withdraw()
        try:
            self.tray.notify("Still running in the notification area. Right-click the icon to quit.", APP)
        except Exception:
            pass

    def quit(self):
        self.stop_sending()
        if self.tray:
            self.tray.stop()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


# ── entry point ──────────────────────────────────────────────────────────────

def single_instance() -> bool:
    """One app window per user session."""
    ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\InfraPulseAgentWindow")
    return ctypes.windll.kernel32.GetLastError() != 183      # ERROR_ALREADY_EXISTS


def main():
    p = argparse.ArgumentParser(prog="InfraPulseAgent")
    p.add_argument("--background", action="store_true")
    p.add_argument("--minimized", action="store_true")
    p.add_argument("--setup", action="store_true", help="silent setup with the options below")
    p.add_argument("--server", help="server address agents send data to (port 8000)")
    p.add_argument("--access-key"), p.add_argument("--secret-key"), p.add_argument("--name"), p.add_argument("--location")
    p.add_argument("--interval", type=int, default=10, choices=INTERVALS)
    p.add_argument("--dashboard", help="InfraPulse web address (Open dashboard button)")
    p.add_argument("--accept-privacy", action="store_true")
    p.add_argument("--server-mode", action="store_true")
    p.add_argument("--allow-actions", default="", help="opt in to approved recovery actions: "
                   "comma list of pm2_restart, service_restart, docker_restart (default: none)")
    p.add_argument("--allow-updates", default="no", choices=("yes", "no"),
                   help="accept agent updates an admin pushes from InfraPulse (signed by the server)")
    p.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--uninstall", action="store_true", help="remove the agent from this computer (silent)")
    p.add_argument("--install-server-mode", action="store_true")
    p.add_argument("--remove-server-mode", action="store_true")
    p.add_argument("--remove-server-files", action="store_true")
    a = p.parse_args()

    if a.self_test:                                    # a pushed update runs this before it is swapped in
        import actions, agent, appmon, hwinfo, inventory, logmon  # noqa: PLC0415, E401
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: PLC0415
        _ = (actions, agent, appmon, hwinfo, inventory, logmon, Ed25519PublicKey)   # loading them is the test
        print("ok")
        return
    if a.install_server_mode:
        install_server_mode()
        return
    if a.remove_server_mode:
        remove_server_mode()
        return
    if a.remove_server_files:
        remove_server_files()
        return
    if a.uninstall:                                    # silent removal (scripts, RMM tools)
        for line in uninstall(ask_admin=False):
            print(line)
        return
    if a.setup:                                        # silent setup (scripts, GPO, RMM tools)
        secret = a.secret_key or os.environ.get("INFRAPULSE_SECRET_KEY", "")
        if not (a.server and a.access_key and secret):
            sys.exit("--setup needs --server, --access-key and --secret-key (or INFRAPULSE_SECRET_KEY)")
        if not a.accept_privacy:
            sys.exit(f"Add --accept-privacy to accept the agent privacy policy ({PRIVACY_FILE.name}).")
        try:
            found = test_connection(a.server, a.access_key, secret)
            configure(found["server"], a.access_key, secret, a.name or socket.gethostname(), a.location or "default",
                      a.interval, a.dashboard or found["dashboard"],
                      [x.strip() for x in a.allow_actions.split(",") if x.strip()], a.allow_updates == "yes")
        except (RuntimeError, ValueError) as e:
            sys.exit(str(e))
        if a.server_mode:
            install_server_mode() if is_admin() else sys.exit("--server-mode needs an administrator prompt")
        elif FROZEN:
            set_autostart(True)
        print("InfraPulse Agent is set up.")
        return
    if a.background:                                   # boot task: no window
        cfg = load_config()
        if not cfg:
            log.error("Not set up yet: open InfraPulse Agent once to connect it.")
            sys.exit(1)
        s = Sender(cfg, "service")
        s.start()
        s.join()
        return
    if not single_instance():
        ctypes.windll.user32.MessageBoxW(None, "InfraPulse Agent is already running (look in the system tray).", APP, 0x40)
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    App(start_minimized=a.minimized).run()


if __name__ == "__main__":
    main()
