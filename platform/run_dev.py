"""
Run the new platform locally with one command:

    python platform/run_dev.py

  1. Creates the tables shared with the legacy app (users, settings, machines, DB Monitor,
     DVR) on a new database, then applies database migrations (alembic upgrade head)
  2. Starts the backend   FastAPI  http://localhost:8100  (auto-reload)
  3. Starts the frontend  Vite     http://localhost:5173  ← open this
  4. Starts the agent ingest API   http://localhost:8000  (where agents send data;
     skipped if something already uses the port, e.g. the legacy run_all.py)

The frontend proxies /api to the backend, so use port 5173 in the browser.
Ctrl+C stops both. The legacy app (python run_all.py) can run alongside.

Ports, host and domain come from the repo .env (variables already set win):
  PLATFORM_WEB_PORT=5173        the web app (open this one)
  PLATFORM_BACKEND_PORT=8100    the backend API (127.0.0.1 only; the web app proxies /api to it)
  API_PORT=8000  API_HOST=0.0.0.0   the agent ingest API
  PLATFORM_HOST=                web app listen address (empty = all interfaces, 127.0.0.1 = local only)
  PLATFORM_ALLOWED_HOSTS=       extra domains allowed to open the web app (the domain in
                                PLATFORM_PUBLIC_URL is always allowed)
  PLATFORM_DIAGRAM_EDITOR=1     0 = don't download the Network diagram editor (14 MB, once) on start
  PLATFORM_AGENT_URL=           address agents send data to, e.g. https://ingest.example.com
"""
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
try:
    from dotenv import load_dotenv
    load_dotenv(HERE.parent / ".env")          # never overrides variables already set
except ImportError:
    pass
BACKEND = HERE / "backend"
FRONTEND = HERE / "frontend"


def _port(name: str, default: int) -> str:
    """A port from the environment. Stray text after the number (a pasted "│", a comment) is
    ignored; anything else that isn't a port stops here instead of silently using another one."""
    raw = (os.getenv(name) or "").strip()
    m = re.match(r"\d+", raw)
    if not raw:
        return str(default)
    if not m or not 1 <= int(m.group()) <= 65535:
        sys.exit(f"[run_dev] {name}={raw!r} in .env is not a port number (1-65535). Fix it and run again.")
    return m.group()


BACKEND_PORT = _port("PLATFORM_BACKEND_PORT", 8100)
REPO = HERE.parent
INGEST_DIR = REPO / "server"
INGEST_PORT = int(_port("API_PORT", 8000))
WEB_PORT = _port("PLATFORM_WEB_PORT", 5173)

env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8",
           PLATFORM_BACKEND_URL=f"http://127.0.0.1:{BACKEND_PORT}", PLATFORM_WEB_PORT=WEB_PORT,
           PLATFORM_BACKEND_PORT=BACKEND_PORT,
           API_PORT=str(INGEST_PORT))
# Local dev runs over plain http, so the session cookie can't be Secure.
env.setdefault("SESSION_COOKIE_SECURE", "0")
env.setdefault("PGAPPNAME", "infrapulse-run_dev")      # names their database sessions

procs: dict[str, subprocess.Popen] = {}
_lock = threading.Lock()


def _pump(name, proc):
    for line in proc.stdout:
        try:
            with _lock:
                sys.stdout.write(f"[{name:<8}] {line}")
                sys.stdout.flush()
        except Exception:
            pass


def _start(name, cmd, cwd):
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", bufsize=1)
    procs[name] = proc
    threading.Thread(target=_pump, args=(name, proc), daemon=True).start()


def _stop_all():
    for p in procs.values():
        if p.poll() is None:
            if os.name == "nt":  # npm/vite spawn children; kill the whole tree
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
            else:
                p.terminate()
    for p in procs.values():
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()


def _port_in_use(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _diagram_editor() -> None:
    """Install the Network diagram editor if it's missing or out of date. In the background: nothing waits for it,
    and without internet only that page is affected."""
    if (os.getenv("PLATFORM_DIAGRAM_EDITOR") or "1").strip() == "0":
        return
    r = subprocess.run([sys.executable, str(FRONTEND / "get_diagram_editor.py"), "--if-needed"], env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (r.stdout + r.stderr).strip().splitlines()
    if out:
        with _lock:
            print(f"[run_dev] Network diagram editor: {out[-1]}", flush=True)


def main() -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass

    npm = shutil.which("npm")
    if not npm:
        print("[run_dev] npm not found — install Node.js 20+ first.")
        return 1
    if not (FRONTEND / "node_modules").exists():
        print("[run_dev] Installing frontend packages (first run only)...")
        if subprocess.run([npm, "install", "--no-audit", "--no-fund"], cwd=FRONTEND).returncode:
            return 1

    # A session left idle in a transaction (e.g. a program stopped with Ctrl+C) would make the
    # ingest API and sign-in wait for it: offer to end it before starting anything.
    subprocess.run([sys.executable, str(HERE / "db_sessions.py"), "--startup"], cwd=REPO, env=env)
    print("[run_dev] Preparing the shared tables...")
    # The platform shares the legacy app's tables (webapp_users, app_settings, machine_registry ...);
    # on a new database nothing has created them yet (see shared_tables.py).
    if subprocess.run([sys.executable, str(HERE / "shared_tables.py")], cwd=REPO, env=env).returncode == 1:
        print("[run_dev] Could not prepare the database — check the database settings in .env")
        return 1
    print("[run_dev] Applying database migrations...")
    if subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, env=env).returncode:
        print("[run_dev] Migration failed — check the database settings in .env")
        return 1

    _start("backend", [sys.executable, "-m", "uvicorn", "app.main:app", "--reload",
                       "--host", "127.0.0.1", "--port", BACKEND_PORT], BACKEND)
    _start("frontend", [npm, "run", "dev"], FRONTEND)
    threading.Thread(target=_diagram_editor, daemon=True).start()
    if _port_in_use(INGEST_PORT):
        print(f"[run_dev] Port {INGEST_PORT} is in use; assuming the agent ingest API is already running there.")
    else:
        # Agents on other machines must reach it, so listen on all interfaces.
        _start("ingest", [sys.executable, "-m", "uvicorn", "main:app", "--host", os.getenv("API_HOST") or "0.0.0.0",
                          "--port", str(INGEST_PORT)], INGEST_DIR)
    public = (os.getenv("PLATFORM_PUBLIC_URL") or "").rstrip("/")
    agents = (os.getenv("PLATFORM_AGENT_URL") or "").rstrip("/") or f"http://<this computer>:{INGEST_PORT}"
    print(f"[run_dev] Open http://localhost:{WEB_PORT}" + (f" or {public}" if public else "")
          + f"   (agents send data to {agents})   Ctrl+C to stop")

    try:
        while True:
            for name, p in list(procs.items()):
                if p.poll() is None:
                    continue
                if name == "ingest":
                    # The app and sign-in still work without it; only agent data stops arriving.
                    print(f"[run_dev] The agent ingest API stopped (code {p.returncode}); the web app keeps running, "
                          "but agents can't send data. What is using the database right now:")
                    with _lock:
                        subprocess.run([sys.executable, str(HERE / "db_sessions.py")], cwd=REPO, env=env)
                    print("[run_dev] To end what is BLOCKING: python platform/db_sessions.py --kill  "
                          "(then restart run_dev.py)")
                    procs.pop(name)
                    continue
                print(f"[run_dev] '{name}' exited with code {p.returncode} — stopping.")
                return p.returncode or 1
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[run_dev] Stopping...")
        return 0
    finally:
        _stop_all()


if __name__ == "__main__":
    sys.exit(main())
