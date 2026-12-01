"""
Run the new platform locally with one command:

    python platform/run_dev.py

  1. Applies database migrations (alembic upgrade head)
  2. Starts the backend   FastAPI  http://localhost:8100  (auto-reload)
  3. Starts the frontend  Vite     http://localhost:5173  ← open this
  4. Starts the agent ingest API   http://localhost:8000  (where agents send data;
     skipped if something already uses the port, e.g. the legacy run_all.py)

The frontend proxies /api to the backend, so use port 5173 in the browser.
Ctrl+C stops both. The legacy app (python run_all.py) can run alongside.
"""
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
BACKEND = HERE / "backend"
FRONTEND = HERE / "frontend"
BACKEND_PORT = os.getenv("PLATFORM_BACKEND_PORT", "8100")
INGEST_DIR = HERE.parent / "server"
INGEST_PORT = int(os.getenv("API_PORT", "8000"))

env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8",
           PLATFORM_BACKEND_URL=f"http://127.0.0.1:{BACKEND_PORT}")
# Local dev runs over plain http, so the session cookie can't be Secure.
env.setdefault("SESSION_COOKIE_SECURE", "0")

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

    print("[run_dev] Applying database migrations...")
    if subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, env=env).returncode:
        print("[run_dev] Migration failed — check the database settings in .env")
        return 1

    _start("backend", [sys.executable, "-m", "uvicorn", "app.main:app", "--reload",
                       "--host", "127.0.0.1", "--port", BACKEND_PORT], BACKEND)
    _start("frontend", [npm, "run", "dev"], FRONTEND)
    if _port_in_use(INGEST_PORT):
        print(f"[run_dev] Port {INGEST_PORT} is in use; assuming the agent ingest API is already running there.")
    else:
        # Agents on other machines must reach it, so listen on all interfaces.
        _start("ingest", [sys.executable, "-m", "uvicorn", "main:app", "--host", os.getenv("API_HOST", "0.0.0.0"),
                          "--port", str(INGEST_PORT)], INGEST_DIR)
    print(f"[run_dev] Open http://localhost:5173   (agents send data to http://<this computer>:{INGEST_PORT})   Ctrl+C to stop")

    try:
        while True:
            for name, p in procs.items():
                if p.poll() is not None:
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
