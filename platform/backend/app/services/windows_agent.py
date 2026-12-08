"""
Keeps InfraPulseAgent.exe (Settings → Agents → Download for Windows) available
without anyone running the build by hand.

  On Windows with PyInstaller installed: builds it (agent/build_windows.py)
  when it's missing or older than the agent's code.
  Anywhere else (the Linux server): downloads the latest build from the GitHub
  release that .github/workflows/windows-agent.yml publishes, when it's missing
  or a newer build exists. Checked at startup and every 6 hours.

AGENT_WINDOWS_RELEASE=owner/repo@tag picks the release; set it empty to turn
the download off (e.g. a server without internet access). PLATFORM_AGENT_FETCH=0
turns building and downloading off altogether (tests).

Besides the startup thread, kick() starts a pass on demand (the Agents page, the
download link) when the exe is missing, so it also arrives on deployments where
the background runners are switched off (PLATFORM_ENGINE=0).
"""
import importlib.util
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

from app.core.config import REPO_ROOT

log = logging.getLogger("windows_agent")

EXE = Path(__file__).resolve().parents[2] / "downloads" / "InfraPulseAgent.exe"
STAMP = EXE.with_name(EXE.name + ".json")          # which release asset the local copy came from
DEFAULT_RELEASE = "vivekgowdady/server_monitor@windows-agent"
EVERY_SECS = 6 * 3600

# What the Agents page shows while there's no exe yet: activity "", "checking", "downloading" or "building";
# error: why the last pass failed.
state = {"activity": "", "error": ""}
_busy = threading.Lock()
_last_try = 0.0
RETRY_SECS = 60


def enabled() -> bool:
    return os.getenv("PLATFORM_AGENT_FETCH", "1") != "0"


def _release() -> tuple[str, str] | None:
    spec = os.getenv("AGENT_WINDOWS_RELEASE", DEFAULT_RELEASE).strip()
    if not spec or "@" not in spec:
        return None
    repo, tag = spec.split("@", 1)
    return repo.strip(), tag.strip()


def _can_build() -> bool:
    return sys.platform == "win32" and importlib.util.find_spec("PyInstaller") is not None \
        and (REPO_ROOT / "agent" / "build_windows.py").exists()


def _sources_newer() -> bool:
    if not EXE.exists():
        return True
    built = EXE.stat().st_mtime
    return any(p.stat().st_mtime > built for p in (REPO_ROOT / "agent").glob("*.py") if p.name != "build_windows.py")


def build() -> None:
    state.update(activity="building", error="")
    log.info("Building InfraPulseAgent.exe (agent code changed or no build yet)…")
    r = subprocess.run([sys.executable, str(REPO_ROOT / "agent" / "build_windows.py")], cwd=REPO_ROOT,
                       capture_output=True, text=True, errors="replace",
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode:
        raise RuntimeError(f"build failed: {(r.stderr or r.stdout).strip().splitlines()[-1:] or ['?']}")
    log.info("Built %s (%.1f MB)", EXE, EXE.stat().st_size / 1e6)


def download(repo: str, tag: str) -> bool:
    """Fetch the release's exe if it's newer than ours. True when a new copy was saved."""
    r = requests.get(f"https://api.github.com/repos/{repo}/releases/tags/{tag}", timeout=20,
                     headers={"Accept": "application/vnd.github+json", "User-Agent": "InfraPulse"})
    if r.status_code == 404:
        raise RuntimeError(f"no '{tag}' release on github.com/{repo} yet (the Windows agent workflow hasn't run)")
    r.raise_for_status()
    asset = next((a for a in r.json().get("assets", []) if a.get("name") == EXE.name), None)
    if asset is None:
        raise RuntimeError(f"the '{tag}' release has no {EXE.name}")
    try:
        have = json.loads(STAMP.read_text()) if EXE.exists() and STAMP.exists() else {}
    except (OSError, ValueError):
        have = {}
    if have.get("id") == asset["id"] and have.get("updated_at") == asset["updated_at"]:
        return False
    state.update(activity="downloading", error="")
    log.info("Downloading %s from github.com/%s (%s)…", EXE.name, repo, asset["updated_at"])
    EXE.parent.mkdir(parents=True, exist_ok=True)
    part = EXE.with_name(EXE.name + ".part")
    with requests.get(asset["browser_download_url"], stream=True, timeout=60, headers={"User-Agent": "InfraPulse"}) as d:
        d.raise_for_status()
        with open(part, "wb") as f:
            for chunk in d.iter_content(1 << 20):
                f.write(chunk)
    if part.stat().st_size != asset.get("size", part.stat().st_size) or part.read_bytes()[:2] != b"MZ":
        part.unlink(missing_ok=True)
        raise RuntimeError("the download was incomplete or isn't a Windows program")
    os.replace(part, EXE)                            # never serve a half-written file
    STAMP.write_text(json.dumps({"id": asset["id"], "updated_at": asset["updated_at"], "repo": repo, "tag": tag}))
    log.info("Saved %s (%.1f MB)", EXE, EXE.stat().st_size / 1e6)
    return True


def refresh() -> None:
    """One pass: build or download if needed. Never raises; one pass at a time."""
    global _last_try
    if not enabled() or not _busy.acquire(blocking=False):
        return
    _last_try = time.monotonic()
    state.update(activity="checking", error="")
    try:
        if _can_build():
            if _sources_newer():
                build()
        elif (rel := _release()) is not None:
            download(*rel)
        elif not EXE.exists():
            raise RuntimeError("downloading is turned off: set AGENT_WINDOWS_RELEASE=vivekgowdady/server_monitor@windows-agent "
                               "in .env (or remove the empty AGENT_WINDOWS_RELEASE= line) and restart")
        state.update(activity="", error="")
    except Exception as e:  # a failed fetch must never affect the platform
        state.update(activity="", error=str(e)[:300])
        log.warning("Windows agent not updated: %s", e)
    finally:
        _busy.release()


def kick() -> None:
    """Start a pass in the background when the exe is missing (at most once a minute)."""
    if EXE.exists() or not enabled() or _busy.locked() or time.monotonic() - _last_try < RETRY_SECS and _last_try:
        return
    threading.Thread(target=refresh, name="windows-agent-kick", daemon=True).start()


class WindowsAgentFetcher(threading.Thread):
    def __init__(self):
        super().__init__(name="windows-agent", daemon=True)
        self.stop_event = threading.Event()

    def run(self):
        while not self.stop_event.is_set():
            refresh()
            self.stop_event.wait(EVERY_SECS)
