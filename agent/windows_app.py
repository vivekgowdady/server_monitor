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
FROZEN = getattr(sys, "frozen", False)
# Bundled files (logo, icon): inside the exe, or the repo's static/ when run from source.
RES = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parents[1] / "static"
ICON = RES / ("app.ico" if FROZEN else "favicon.ico")
PRIVACY_FILE = RES / "PRIVACY.md" if FROZEN else Path(__file__).resolve().parent / "PRIVACY.md"
INTERVALS = (5, 10, 15, 30, 60, 120, 300)          # seconds between reports
NAME_RE = re.compile(r"^[\w .@()-]{1,60}$")

# brand colours (same tokens as the web app)
C = {"bg": "#0a1020", "card": "#101a2e", "card2": "#17233b", "border": "#1f2c45", "text": "#e7eef8",
     "muted": "#93a4bf", "accent": "#38b0f8", "green": "#34d399", "red": "#f87171", "yellow": "#fbbf24"}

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


def test_connection(server: str, access_key: str, secret_key: str) -> str:
    """Ask the server whether it accepts these keys. Returns the cleaned address; raises RuntimeError."""
    server = normalize_url(server)
    try:
        r = requests.get(f"{server}/auth-check", timeout=15,
                         headers={"X-API-Key": secret_key.strip(), "X-Access-Key": access_key.strip()})
    except requests.exceptions.ConnectionError:
        raise RuntimeError(f"Can't reach {server}. Check the address and that this computer can reach it.") from None
    except requests.exceptions.Timeout:
        raise RuntimeError(f"{server} didn't answer in time.") from None
    except requests.RequestException as e:
        raise RuntimeError(f"Can't use that address: {str(e)[:160]}") from None
    if r.status_code == 401:
        try:
            detail = r.json().get("detail") or "invalid key"
        except ValueError:
            detail = "invalid key"
        raise RuntimeError(f"The server refused the keys ({detail}). Copy them again from "
                           "InfraPulse → Settings → Agents.")
    if r.status_code == 404:
        raise RuntimeError(f"{server} answered, but it isn't the InfraPulse server address "
                           "(the address agents send data to, usually port 8000).")
    if r.status_code != 200:
        raise RuntimeError(f"{server} answered HTTP {r.status_code}.")
    return server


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


def configure(server: str, access_key: str, secret_key: str, name: str, location: str,
              interval: int, dashboard: str = "") -> dict:
    name, location = name.strip(), (location.strip() or "default")
    for label, v in (("Computer name", name), ("Location", location)):
        if not NAME_RE.match(v):
            raise ValueError(f"{label}: use letters, numbers, spaces and . _ - @ ( ) only (up to 60).")
    if int(interval) not in INTERVALS:
        raise ValueError("Choose how often to report from the list.")
    cfg = {"platform_url": normalize_url(dashboard), "api_url": normalize_url(server),
           "access_key": access_key.strip(), "api_key": secret_key.strip(), "name": name, "location": location,
           "interval": int(interval), "privacy_accepted": datetime.now().isoformat(timespec="seconds")}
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
                        "hostname": socket.gethostname(), "public_ip": core.get_public_ip()})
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
            except Exception as e:  # network down, server restarting, bad key… keep trying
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


# ── the app window ───────────────────────────────────────────────────────────

PAD = 16            # one spacing scale for the whole window
GAP = 8
FONT = "Segoe UI"


class App:
    def __init__(self, start_minimized: bool):
        self.root = tk.Tk()
        self.root.title(APP)
        self.root.geometry("600x660")
        self.root.minsize(560, 560)
        self.root.configure(bg=C["bg"])
        try:
            self.root.iconbitmap(str(ICON))
        except tk.TclError:
            pass
        self._style()
        self.cfg = load_config()
        self.sender: Sender | None = None
        self.tray = None
        self.body = tk.Frame(self.root, bg=C["bg"])
        self.body.pack(fill="both", expand=True)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        if self.cfg:
            self.show_main()
            self.start_sending()
        else:
            self.show_setup()
        self._tray()
        if start_minimized and self.cfg:
            self.root.withdraw()
        self.root.after(1000, self.refresh)

    # ── building blocks ──
    def _style(self):
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure(".", background=C["bg"], foreground=C["text"], font=(FONT, 10))
        s.configure("TEntry", fieldbackground=C["card2"], foreground=C["text"], bordercolor=C["border"],
                    lightcolor=C["border"], darkcolor=C["border"], insertcolor=C["text"], padding=8)
        s.map("TEntry", bordercolor=[("focus", C["accent"])], lightcolor=[("focus", C["accent"])])
        for name, bg, fg, active in (("Accent", C["accent"], "#03223a", "#5cc0fa"),
                                     ("Ghost", C["card2"], C["text"], C["border"]),
                                     ("Danger", C["card2"], C["red"], "#3a1d26")):
            s.configure(f"{name}.TButton", background=bg, foreground=fg, borderwidth=0, focusthickness=0,
                        padding=(16, 8), font=(f"{FONT} Semibold", 10))
            s.map(f"{name}.TButton", background=[("active", active), ("disabled", C["card2"])],
                  foreground=[("disabled", C["muted"])])
        s.configure("TCombobox", fieldbackground=C["card2"], background=C["card2"], foreground=C["text"],
                    arrowcolor=C["text"], bordercolor=C["border"], lightcolor=C["border"], darkcolor=C["border"], padding=6)
        s.map("TCombobox", fieldbackground=[("readonly", C["card2"])], foreground=[("readonly", C["text"])],
              selectbackground=[("readonly", C["card2"])], selectforeground=[("readonly", C["text"])],
              bordercolor=[("focus", C["accent"])])
        self.root.option_add("*TCombobox*Listbox.background", C["card2"])
        self.root.option_add("*TCombobox*Listbox.foreground", C["text"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", C["accent"])
        self.root.option_add("*TCombobox*Listbox.font", (FONT, 10))
        s.configure("Vertical.TScrollbar", background=C["card2"], troughcolor=C["card"], bordercolor=C["card"],
                    arrowcolor=C["muted"], lightcolor=C["card2"], darkcolor=C["card2"])
        s.configure("Card.TCheckbutton", background=C["card"], foreground=C["text"], font=(FONT, 10),
                    indicatorbackground=C["card2"], indicatorforeground=C["accent"], focuscolor=C["card"])
        s.map("Card.TCheckbutton", background=[("active", C["card"])], indicatorbackground=[("selected", C["card2"])])

    def _clear(self):
        for w in self.body.winfo_children():
            w.destroy()

    def _card(self, parent, title=None, row=None, pady=(0, GAP + 4)):
        """A bordered card with an optional section title; returns its inner frame."""
        outer = tk.Frame(parent, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        outer.grid(row=row, column=0, sticky="ew", pady=pady) if row is not None else outer.pack(fill="x", pady=pady)
        inner = tk.Frame(outer, bg=C["card"])
        inner.pack(fill="both", expand=True, padx=PAD, pady=(12, PAD - 2))
        if title:
            tk.Label(inner, text=title.upper(), fg=C["muted"], bg=C["card"],
                     font=(f"{FONT} Semibold", 8)).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, GAP))
        return inner

    def _header(self, right=None):
        bar = tk.Frame(self.body, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        bar.pack(fill="x")
        row = tk.Frame(bar, bg=C["card"])
        row.pack(fill="x", padx=PAD, pady=12)
        try:
            self._logo = tk.PhotoImage(file=str(RES / "logo.png")).subsample(6, 6)
            tk.Label(row, image=self._logo, bg=C["card"]).pack(side="left", padx=(0, 12))
        except tk.TclError:
            pass
        name = tk.Frame(row, bg=C["card"])
        name.pack(side="left")
        line = tk.Frame(name, bg=C["card"])
        line.pack(anchor="w")
        for text, font, fg in (("Infra", (f"{FONT} Black", 15), C["text"]), ("Pulse", (f"{FONT} Black", 15), C["accent"]),
                               ("  Agent", (FONT, 13), C["muted"])):
            tk.Label(line, text=text, font=font, fg=fg, bg=C["card"], padx=0, pady=0, bd=0,
                     highlightthickness=0).pack(side="left", anchor="s")
        tk.Label(name, text=f"Version {VERSION}", fg=C["muted"], bg=C["card"], font=(FONT, 8)).pack(anchor="w")
        if right:
            right(row)

    def _content(self):
        f = tk.Frame(self.body, bg=C["bg"])
        f.pack(fill="both", expand=True, padx=PAD, pady=PAD)
        f.columnconfigure(0, weight=1)
        return f

    # ── setup wizard ──
    STEPS = ("Welcome", "Privacy", "Connection", "This computer", "Options", "Finish")

    def show_setup(self):
        cfg = self.cfg or {}
        self.wiz = {"accepted": bool(cfg.get("privacy_accepted")), "server": cfg.get("api_url", ""),
                    "access": cfg.get("access_key", ""), "secret": cfg.get("api_key", ""),
                    "dashboard": cfg.get("platform_url", ""), "name": cfg.get("name") or socket.gethostname(),
                    "location": cfg.get("location", "default"), "interval": int(cfg.get("interval") or 10),
                    "autostart": autostart_enabled() if self.cfg else True,
                    "server_mode": server_mode_enabled() if self.cfg else False, "tested": None}
        if self.wiz["interval"] not in INTERVALS:
            self.wiz["interval"] = 10
        self._step(0)

    def _step(self, i):
        self.step, self._collect = i, None
        last = len(self.STEPS) - 1
        self._clear()
        self._header()
        foot = tk.Frame(self.body, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        foot.pack(fill="x", side="bottom")
        row = tk.Frame(foot, bg=C["card"])
        row.pack(fill="x", padx=PAD, pady=10)
        self.nav = []
        if i > 0:
            b = ttk.Button(row, text="Back", style="Ghost.TButton", command=lambda: self._go(i - 1))
            b.pack(side="left")
            self.nav.append(b)
        if self.cfg:
            ttk.Button(row, text="Cancel", style="Ghost.TButton", command=self.show_main).pack(
                side="left", padx=(GAP if i > 0 else 0, 0))
        nxt = ttk.Button(row, text="Connect and start" if i == last else "Next", style="Accent.TButton", command=self._next)
        nxt.pack(side="right")
        self.nav.append(nxt)
        tk.Label(row, text=f"Step {i + 1} of {last + 1}", fg=C["muted"], bg=C["card"], font=(FONT, 9)).pack(side="right", padx=PAD)

        content = self._content()
        bar = tk.Frame(content, bg=C["bg"])
        bar.grid(row=0, column=0, sticky="ew", pady=(0, PAD))
        for j, name in enumerate(self.STEPS):
            bar.columnconfigure(j, weight=1, uniform="step")
            tk.Frame(bar, bg=C["accent"] if j <= i else C["border"], height=3).grid(
                row=0, column=j, sticky="ew", padx=(0 if j == 0 else 3, 0))
            tk.Label(bar, text=name, fg=C["text"] if j == i else C["muted"], bg=C["bg"],
                     font=(f"{FONT} Semibold" if j == i else FONT, 8)).grid(row=1, column=j, sticky="w", pady=(4, 0))
        self.msg = tk.Label(content, text="", fg=C["red"], bg=C["bg"], wraplength=540, justify="left", anchor="w")
        self.msg.grid(row=9, column=0, sticky="ew", pady=(GAP, 0))
        (self._w_welcome, self._w_privacy, self._w_connection, self._w_computer, self._w_options, self._w_finish)[i](content)

    def _go(self, i):
        if self._collect:
            self._collect(quiet=True)
        self._step(i)

    def _next(self):
        err = self._collect() if self._collect else None
        if err == "wait":
            return
        if err:
            self.msg.config(text=err, fg=C["red"])
            return
        if self.step == len(self.STEPS) - 1:
            self._finish()
        else:
            self._step(self.step + 1)

    def _title(self, parent, title, sub):
        tk.Label(parent, text=title, font=(f"{FONT} Semibold", 14), fg=C["text"], bg=C["bg"]).grid(row=1, column=0, sticky="w")
        tk.Label(parent, text=sub, fg=C["muted"], bg=C["bg"], wraplength=550, justify="left").grid(
            row=2, column=0, sticky="w", pady=(2, PAD - 4))

    def _field(self, card, r, label, value, hint="", show=""):
        tk.Label(card, text=label, fg=C["text"], bg=C["card"], font=(f"{FONT} Semibold", 9)).grid(
            row=r, column=0, columnspan=2, sticky="w", pady=(0 if r <= 1 else 10, 4))
        e = ttk.Entry(card, show=show)
        e.insert(0, value)
        e.grid(row=r + 1, column=0, sticky="ew")
        if hint:
            tk.Label(card, text=hint, fg=C["muted"], bg=C["card"], font=(FONT, 8)).grid(
                row=r + 2, column=0, columnspan=2, sticky="w", pady=(3, 0))
        return e

    def _w_welcome(self, content):
        self._title(content, "Connect this computer to InfraPulse",
                    "This app sends this computer's health (CPU, memory, disks, network, running programs) "
                    "to your InfraPulse server so your IT team can watch it and get alerts.")
        card = self._card(content, "You will need", row=3)
        for k, (head, text) in enumerate((
            ("Server address", "Where agents send data, e.g. http://monitor.local:8000"),
            ("Access key and Secret access key", "From InfraPulse → Settings → Agents (ask your admin)"),
            ("How often to report", "Every 10 seconds suits most computers"),
        )):
            tk.Label(card, text="•  " + head, fg=C["text"], bg=C["card"], font=(f"{FONT} Semibold", 10)).grid(
                row=1 + k * 2, column=0, sticky="w", pady=(0 if k == 0 else 8, 0))
            tk.Label(card, text=text, fg=C["muted"], bg=C["card"]).grid(row=2 + k * 2, column=0, sticky="w", padx=(18, 0))

    def _w_privacy(self, content):
        self._title(content, "Privacy policy", "Please read what the agent collects and where it goes.")
        content.rowconfigure(3, weight=1)
        outer = tk.Frame(content, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        outer.grid(row=3, column=0, sticky="nsew")
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(0, weight=1)
        t = tk.Text(outer, bg=C["card"], fg=C["text"], relief="flat", wrap="word", font=(FONT, 9), padx=PAD, pady=12,
                    borderwidth=0, highlightthickness=0, height=10, spacing1=1, spacing3=2)
        sb = ttk.Scrollbar(outer, orient="vertical", command=t.yview, style="Vertical.TScrollbar")
        t.configure(yscrollcommand=sb.set)
        t.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        t.tag_configure("h1", font=(f"{FONT} Semibold", 12), spacing3=6)
        t.tag_configure("h2", font=(f"{FONT} Semibold", 10), foreground=C["accent"], spacing1=10, spacing3=3)
        t.tag_configure("li", lmargin1=6, lmargin2=20)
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
        var = tk.BooleanVar(value=self.wiz["accepted"])
        chk = tk.Frame(content, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        chk.grid(row=4, column=0, sticky="ew", pady=(GAP, 0))
        ttk.Checkbutton(chk, text="I have read and accept the privacy policy", variable=var,
                        style="Card.TCheckbutton").pack(anchor="w", padx=PAD - 4, pady=8)

        def collect(quiet=False):
            self.wiz["accepted"] = var.get()
            if not var.get() and not quiet:
                return "Please accept the privacy policy to continue."
        self._collect = collect

    def _w_connection(self, content):
        self._title(content, "Connection",
                    "Enter the server address and the two keys from InfraPulse → Settings → Agents.")
        card = self._card(content, row=3)
        card.columnconfigure(0, weight=1)
        server = self._field(card, 1, "Server address", self.wiz["server"], "Where agents send data, e.g. http://monitor.local:8000")
        access = self._field(card, 4, "Access key (starts with IPAK)", self.wiz["access"])
        secret = self._field(card, 7, "Secret access key", self.wiz["secret"], show="•")
        show = tk.BooleanVar(value=False)
        ttk.Checkbutton(card, text="Show", variable=show, style="Card.TCheckbutton",
                        command=lambda: secret.config(show="" if show.get() else "•")).grid(row=8, column=1, padx=(GAP, 0))
        test_btn = ttk.Button(card, text="Test connection", style="Ghost.TButton")
        test_btn.grid(row=10, column=0, sticky="w", pady=(PAD, 0))

        def values():
            return server.get().strip(), access.get().strip(), secret.get().strip()

        def collect(quiet=False):
            self.wiz.update(server=server.get().strip(), access=access.get().strip(), secret=secret.get().strip())
            if quiet:
                return None
            if not all(values()):
                return "Server address, access key and secret access key are all needed."
            if self.wiz["tested"] == (normalize_url(values()[0]),) + values()[1:]:
                return None
            run_test(then_next=True)
            return "wait"

        def run_test(then_next=False):
            vals = values()
            if not all(vals):
                self.msg.config(text="Server address, access key and secret access key are all needed.", fg=C["red"])
                return
            for b in (*self.nav, test_btn):
                b.state(["disabled"])
            self.msg.config(text="Testing the connection…", fg=C["muted"])
            result: dict = {}

            def work():                       # network only; never touches tkinter
                try:
                    result["url"] = test_connection(*vals)
                except Exception as e:  # shown in the window
                    result["error"] = str(e)

            def poll():                       # main thread
                if not result:
                    self.root.after(100, poll)
                    return
                if not test_btn.winfo_exists():
                    return
                for b in (*self.nav, test_btn):
                    b.state(["!disabled"])
                if "error" in result:
                    self.msg.config(text=result["error"], fg=C["red"])
                    return
                url = result["url"]
                self.wiz.update(server=url, tested=(url, vals[1], vals[2]))
                server.delete(0, "end")
                server.insert(0, url)
                if then_next:
                    self._step(self.step + 1)
                else:
                    self.msg.config(text=f"✔ Connected: {url} accepted the keys.", fg=C["green"])
            threading.Thread(target=work, daemon=True).start()
            self.root.after(100, poll)
        test_btn.configure(command=run_test)
        self._collect = collect
        (server if not self.wiz["server"] else access if not self.wiz["access"] else secret).focus_set()

    def _w_computer(self, content):
        self._title(content, "This computer", "How it appears in InfraPulse, and how often it reports.")
        card = self._card(content, row=3)
        card.columnconfigure(0, weight=1)
        name = self._field(card, 1, "Computer name", self.wiz["name"], "How it appears on the dashboard")
        loc = self._field(card, 4, "Location", self.wiz["location"], "Site, branch or room")
        tk.Label(card, text="Send data every", fg=C["text"], bg=C["card"], font=(f"{FONT} Semibold", 9)).grid(
            row=7, column=0, sticky="w", pady=(10, 4))
        labels = [interval_label(v) + ("  (recommended)" if v == 10 else "") for v in INTERVALS]
        combo = ttk.Combobox(card, values=labels, state="readonly", font=(FONT, 10), width=28)
        combo.current(INTERVALS.index(self.wiz["interval"]))
        combo.grid(row=8, column=0, sticky="w")
        tk.Label(card, text="Shorter is more detailed; longer uses less network and storage.", fg=C["muted"],
                 bg=C["card"], font=(FONT, 8)).grid(row=9, column=0, sticky="w", pady=(3, 0))

        def collect(quiet=False):
            self.wiz.update(name=name.get().strip(), location=loc.get().strip() or "default",
                            interval=INTERVALS[combo.current()])
            if quiet:
                return None
            for label, v in (("Computer name", self.wiz["name"]), ("Location", self.wiz["location"])):
                if not NAME_RE.match(v):
                    return f"{label}: use letters, numbers, spaces and . _ - @ ( ) only (up to 60)."
        self._collect = collect
        name.focus_set()

    def _w_options(self, content):
        self._title(content, "Install options", "Choose when the agent runs. You can change these later.")
        card = self._card(content, row=3)
        auto = tk.BooleanVar(value=self.wiz["autostart"])
        srv = tk.BooleanVar(value=self.wiz["server_mode"])
        for k, (var, text, hint) in enumerate((
            (auto, "Start with Windows when I sign in", "Runs in the system tray while you are signed in."),
            (srv, "Server mode: run at boot, even when nobody is signed in",
             "For servers. Installs a background task; asks for administrator permission."),
        )):
            ttk.Checkbutton(card, text=text, variable=var, style="Card.TCheckbutton").grid(
                row=1 + k * 2, column=0, sticky="w", pady=(0 if k == 0 else 10, 0))
            tk.Label(card, text=hint, fg=C["muted"], bg=C["card"], font=(FONT, 8)).grid(
                row=2 + k * 2, column=0, sticky="w", padx=(24, 0))
        card2 = self._card(content, row=4)
        card2.columnconfigure(0, weight=1)
        dash = self._field(card2, 1, "Dashboard address (optional)", self.wiz["dashboard"],
                           "The InfraPulse web page, for the Open dashboard button, e.g. http://monitor.local")

        def collect(quiet=False):
            self.wiz.update(autostart=auto.get(), server_mode=srv.get(), dashboard=dash.get().strip())
        self._collect = collect

    def _w_finish(self, content):
        w = self.wiz
        self._title(content, "Ready to connect", "Check the details, then connect. The agent starts reporting right away.")
        card = self._card(content, "Summary", row=3)
        card.columnconfigure(1, weight=1)
        secret = w["secret"]
        rows = (("Server address", w["server"]), ("Access key", w["access"]),
                ("Secret access key", "•" * 8 + secret[-4:] if len(secret) > 8 else "•" * 8),
                ("Computer name", w["name"]), ("Location", w["location"]),
                ("Sends data every", interval_label(w["interval"])),
                ("Start with Windows", "Yes" if w["autostart"] else "No"),
                ("Server mode", "Yes (administrator permission needed)" if w["server_mode"] else "No"),
                ("Privacy policy", "Accepted"))
        for k, (label, value) in enumerate(rows):
            tk.Label(card, text=label, fg=C["muted"], bg=C["card"]).grid(row=k + 1, column=0, sticky="w", padx=(0, PAD), pady=2)
            tk.Label(card, text=value, fg=C["text"], bg=C["card"], anchor="w").grid(row=k + 1, column=1, sticky="ew", pady=2)

    def _finish(self):
        w = self.wiz
        try:
            cfg = configure(w["server"], w["access"], w["secret"], w["name"], w["location"], w["interval"], w["dashboard"])
        except (ValueError, OSError) as e:
            self.msg.config(text=f"Couldn't save the settings: {e}", fg=C["red"])
            return
        self.cfg = cfg
        self.stop_sending()
        if FROZEN:                                           # from source, never touch this user's start-up
            try:
                set_autostart(w["autostart"])
            except OSError as e:
                log.warning("Couldn't change Start with Windows: %s", e)
        had = server_mode_enabled()
        if w["server_mode"] or had != w["server_mode"]:
            # (re)install restarts the boot task so it uses the new settings
            if not run_elevated("--install-server-mode" if w["server_mode"] else "--remove-server-mode"):
                messagebox.showinfo(APP, "Administrator permission is needed to change server mode. "
                                         "The agent runs in this app instead.")
        self.show_main()
        if not server_mode_enabled():
            self.start_sending()

    # ── main screen ──
    def show_main(self):
        self._clear()

        def pill(parent):
            self.pill = tk.Label(parent, text="  Starting…  ", bg=C["card2"], fg=C["muted"], font=(f"{FONT} Semibold", 9), padx=6, pady=4)
            self.pill.pack(side="right")
        self._header(pill)

        # Footer first: when space is short the log shrinks, never the buttons.
        foot = tk.Frame(self.body, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        foot.pack(fill="x", side="bottom")
        row = tk.Frame(foot, bg=C["card"])
        row.pack(fill="x", padx=PAD, pady=10)
        self.toggle_btn = ttk.Button(row, text="Stop", style="Ghost.TButton", command=self._toggle_sending)
        self.toggle_btn.pack(side="left")
        ttk.Button(row, text="Settings", style="Ghost.TButton", command=self.show_setup).pack(side="left", padx=GAP)
        ttk.Button(row, text="Uninstall", style="Danger.TButton", command=self._uninstall).pack(side="left")
        ttk.Button(row, text="Open dashboard", style="Accent.TButton",
                   command=lambda: webbrowser.open(self.cfg.get("platform_url", ""))).pack(side="right")

        content = self._content()

        # This computer
        info = self._card(content, "This computer", row=0)
        info.columnconfigure(1, weight=1)
        self.info = {}
        for i, (k, label) in enumerate((("name", "Name"), ("server", "Sending to"), ("every", "Sends every"),
                                        ("mode", "Mode"))):
            tk.Label(info, text=label, fg=C["muted"], bg=C["card"]).grid(row=i + 1, column=0, sticky="w", padx=(0, PAD), pady=2)
            v = tk.Label(info, text="–", fg=C["text"], bg=C["card"], anchor="w")
            v.grid(row=i + 1, column=1, sticky="ew", pady=2)
            self.info[k] = v

        # Live tiles: four equal columns
        tiles = tk.Frame(content, bg=C["bg"])
        tiles.grid(row=1, column=0, sticky="ew", pady=(0, GAP + 4))
        self.tile = {}
        for i, (k, label) in enumerate((("cpu", "CPU"), ("ram", "Memory"), ("disk", "Fullest disk"), ("net", "Network"))):
            tiles.columnconfigure(i, weight=1, uniform="tile")
            f = tk.Frame(tiles, bg=C["card"], highlightbackground=C["border"], highlightthickness=1, height=74)
            f.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else GAP // 2, 0 if i == 3 else GAP // 2))
            f.grid_propagate(False)
            tk.Label(f, text=label, fg=C["muted"], bg=C["card"], font=(f"{FONT} Semibold", 8)).place(x=12, y=8)
            v = tk.Label(f, text="–", fg=C["text"], bg=C["card"], font=(f"{FONT} Semibold", 17 if k != "net" else 9), justify="left")
            v.place(x=12, y=28 if k != "net" else 26)
            self.tile[k] = v

        # Activity
        act = self._card(content, "Activity", row=2)
        act.columnconfigure(1, weight=1)
        for i, (k, label) in enumerate((("last", "Last report"), ("sent", "Reports sent"), ("error", "Last problem"))):
            tk.Label(act, text=label, fg=C["muted"], bg=C["card"]).grid(row=i + 1, column=0, sticky="nw", padx=(0, PAD), pady=2)
            v = tk.Label(act, text="–", fg=C["text"], bg=C["card"], anchor="w", justify="left", wraplength=400)
            v.grid(row=i + 1, column=1, sticky="ew", pady=2)
            self.info[k] = v

        # Options
        opts = self._card(content, "Options", row=3)
        self.autostart_var = tk.BooleanVar(value=autostart_enabled())
        ttk.Checkbutton(opts, text="Start with Windows when I sign in", variable=self.autostart_var, style="Card.TCheckbutton",
                        command=self._toggle_autostart).grid(row=1, column=0, sticky="w", pady=2)
        self.server_var = tk.BooleanVar(value=server_mode_enabled())
        ttk.Checkbutton(opts, text="Server mode: run at boot, even when nobody is signed in (administrator)",
                        variable=self.server_var, style="Card.TCheckbutton",
                        command=self._toggle_server_mode).grid(row=2, column=0, sticky="w", pady=2)

        # Log
        content.rowconfigure(4, weight=1)
        logcard = self._card(content, "Log", row=4, pady=(0, 0))
        logcard.columnconfigure(0, weight=1)
        logcard.rowconfigure(1, weight=1)
        logcard.master.grid_configure(sticky="nsew")
        self.logbox = tk.Text(logcard, height=3, bg=C["card"], fg=C["muted"], relief="flat", font=("Consolas", 8),
                              borderwidth=0, highlightthickness=0, state="disabled", wrap="none")
        self.logbox.grid(row=1, column=0, sticky="nsew")

    def _toggle_autostart(self):
        try:
            set_autostart(self.autostart_var.get())
        except OSError as e:
            messagebox.showerror(APP, f"Couldn't change the start-up setting: {e}")
            self.autostart_var.set(autostart_enabled())

    def _toggle_server_mode(self):
        want = self.server_var.get()
        if want:
            self.stop_sending()           # the boot task takes over sending
        ok = run_elevated("--install-server-mode" if want else "--remove-server-mode")
        self.server_var.set(server_mode_enabled())
        if not ok:
            messagebox.showinfo(APP, "Administrator permission is needed to change server mode.")
        if not self.server_var.get():
            self.start_sending()

    def _uninstall(self):
        if not messagebox.askyesno(APP, "Uninstall InfraPulse Agent from this computer?\n\n"
                                   "It stops reporting, removes start-up and server mode, and deletes its settings "
                                   "and logs. The computer stays listed in InfraPulse as offline until an admin removes it.",
                                   icon="warning"):
            return
        self.stop_sending()
        done = uninstall()
        messagebox.showinfo(APP, "InfraPulse Agent was uninstalled.\n\n• " + "\n• ".join(done)
                            + "\n\nYou can delete InfraPulseAgent.exe from your Downloads folder.")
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
            if self.cfg and hasattr(self, "pill") and self.pill.winfo_exists():
                self._paint()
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
            text, color, mode = "● Running as background service", C["green"], "Background service (server mode)"
        elif mine and not fresh and st.get("last_error"):
            text, color, mode = "● Can't reach the server", C["yellow"], "App"
        elif mine:
            text, color, mode = "● Connected", C["green"], "App (runs while you're signed in)"
        else:
            text, color, mode = "○ Stopped", C["red"], "Stopped"
        self.pill.config(text=f"  {text}  ", fg=color)
        self.toggle_btn.config(text="Stop" if mine else "Start")
        self.toggle_btn.state(["disabled"] if other else ["!disabled"])
        fmt = lambda v: "–" if v is None else f"{v:.0f}%"  # noqa: E731
        self.tile["cpu"].config(text=fmt(st.get("cpu")))
        self.tile["ram"].config(text=fmt(st.get("ram")))
        self.tile["disk"].config(text=fmt(st.get("disk")))
        self.tile["net"].config(text=f"↓ {st['down_kbs']:.0f} KB/s\n↑ {st.get('up_kbs') or 0:.0f} KB/s"
                                if st.get("down_kbs") is not None else "–")
        self.info["name"].config(text=f"{self.cfg['name']}  ·  {self.cfg['location']}")
        self.info["server"].config(text=self.cfg.get("api_url", "–"))
        self.info["every"].config(text=interval_label(interval))
        self.info["mode"].config(text=mode)
        last = st.get("last_ok")
        self.info["last"].config(text=f"{datetime.fromtimestamp(last):%H:%M:%S}  ({int(time.time() - last)}s ago)" if last else "–")
        self.info["sent"].config(text=str(st.get("sent", "–")))
        err = st.get("last_error")
        self.info["error"].config(text=err or "None", fg=C["yellow"] if err else C["text"])
        try:
            lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]
        except OSError:
            lines = []
        self.logbox.config(state="normal")
        self.logbox.delete("1.0", "end")
        self.logbox.insert("end", "\n".join(lines))
        self.logbox.see("end")
        self.logbox.config(state="disabled")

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
            img = Image.new("RGB", (64, 64), C["accent"])
        menu = pystray.Menu(
            pystray.MenuItem("Open InfraPulse Agent", lambda: self.root.after(0, self.show), default=True),
            pystray.MenuItem("Open dashboard", lambda: webbrowser.open((self.cfg or {}).get("platform_url", ""))),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda: self.root.after(0, self.quit)),
        )
        self.tray = pystray.Icon("InfraPulseAgent", img, APP, menu)
        self.tray.run_detached()

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def hide(self):
        if self.tray is None or not self.cfg:
            self.quit()
            return
        self.root.withdraw()
        try:
            self.tray.notify("Still running in the tray. Right-click the icon to quit.", APP)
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
    p.add_argument("--uninstall", action="store_true", help="remove the agent from this computer (silent)")
    p.add_argument("--install-server-mode", action="store_true")
    p.add_argument("--remove-server-mode", action="store_true")
    p.add_argument("--remove-server-files", action="store_true")
    a = p.parse_args()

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
            server = test_connection(a.server, a.access_key, secret)
            configure(server, a.access_key, secret, a.name or socket.gethostname(), a.location or "default",
                      a.interval, a.dashboard or "")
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
    App(start_minimized=a.minimized).run()


if __name__ == "__main__":
    main()
