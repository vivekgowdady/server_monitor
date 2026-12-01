"""
Run the whole monitor locally with one command:

    python run_all.py

Starts, in this order:
  web      Flask dashboard            http://localhost:5000  (WEBAPP_PORT)
  api      Agent ingest API (FastAPI) http://localhost:8000  (API_PORT)
  checker  Offline / DVR / DB Monitor checker

All three read the same .env. Their output is shown here with a prefix.
Ctrl+C stops everything; if one of them crashes, the others are stopped too.

Production (docker-compose) still runs these as separate containers.
"""
import os
import pathlib
import signal
import socket
import subprocess
import sys
import threading
import time

from dotenv import load_dotenv

ROOT = pathlib.Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

WEB_PORT = int(os.getenv("WEBAPP_PORT", "5000"))
API_PORT = int(os.getenv("API_PORT", "8000"))

env = dict(os.environ)
env.setdefault("PYTHONUNBUFFERED", "1")
env.setdefault("PYTHONIOENCODING", "utf-8")

SERVICES = [
    # name, command, working dir
    ("web", [sys.executable, "app.py"], ROOT),
    ("api", [sys.executable, "-m", "uvicorn", "main:app",
             "--host", os.getenv("API_HOST", "0.0.0.0"), "--port", str(API_PORT)], ROOT / "server"),
    ("checker", [sys.executable, "offline_checker.py"], ROOT),
]

procs = {}
_print_lock = threading.Lock()


def _pump(name, proc):
    # Must never die: if nothing drains the pipe, the child blocks on logging.
    for line in proc.stdout:
        try:
            with _print_lock:
                sys.stdout.write(f"[{name:<7}] {line}")
                sys.stdout.flush()
        except Exception:
            pass


def _start(name, cmd, cwd):
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", bufsize=1)
    procs[name] = proc
    threading.Thread(target=_pump, args=(name, proc), daemon=True).start()
    return proc


def _wait_for_port(port, proc, timeout=60):
    """The webapp creates the tables and the agent API key; wait for it before
    starting the others so they don't race on CREATE TABLE."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def _stop_all():
    for proc in procs.values():
        if proc.poll() is None:
            proc.terminate()
    for proc in procs.values():
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def main():
    # Logs contain emoji; a cp1252 Windows console can't print them.
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    name, cmd, cwd = SERVICES[0]
    web = _start(name, cmd, cwd)
    if not _wait_for_port(WEB_PORT, web):
        print("[run_all] Webapp did not start — see the errors above.")
        _stop_all()
        return 1
    for name, cmd, cwd in SERVICES[1:]:
        _start(name, cmd, cwd)

    print(f"[run_all] Dashboard: http://localhost:{WEB_PORT}   "
          f"Agent API: http://localhost:{API_PORT}   (Ctrl+C to stop)")
    try:
        while True:
            for name, proc in procs.items():
                if proc.poll() is not None:
                    print(f"[run_all] '{name}' exited with code {proc.returncode} — stopping everything.")
                    return proc.returncode or 1
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[run_all] Stopping...")
        return 0
    finally:
        _stop_all()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
    sys.exit(main())
