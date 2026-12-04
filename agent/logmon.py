"""
Log collection for the InfraPulse agent. Read-only: it only reads logs.

  Linux    journald (journalctl -o json), plus any files in INFRAPULSE_LOG_FILES
           (tailed like `tail -F`, rotation-safe), plus PM2 error logs
           (~/.pm2/logs/*-error.log of every PM2 daemon the agent found).
           Without journald it tails /var/log/syslog or /var/log/messages.
  Windows  Event Log: System and Application (INFRAPULSE_WIN_LOGS) via wevtutil.

Only entries at INFRAPULSE_LOG_LEVEL or worse are sent (default: warning).
On the first run journald / Event Log entries from the last BACKFILL_SECS are
sent; files start at their end, so old history is never shipped. Batches are
capped (MAX_BATCH) and identical consecutive messages are folded into one
"(repeated N times)" entry. INFRAPULSE_LOGS=0 turns collection off.
"""
import glob
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

log = logging.getLogger("agent")
IS_WIN = sys.platform == "win32"

LEVELS = ("emergency", "alert", "critical", "error", "warning", "notice", "info", "debug")
RANK = {name: i for i, name in enumerate(LEVELS)}
MAX_BATCH = 500
MAX_MESSAGE = 4000
BACKFILL_SECS = 3600
MAX_PENDING = 2000           # kept for retry while the server is unreachable


def _env(name, default):
    return os.getenv(f"INFRAPULSE_{name}") or os.getenv(f"REFORMMED_{name}") or default


ENABLED = _env("LOGS", "1") != "0"
MIN_LEVEL = _env("LOG_LEVEL", "warning").strip().lower()
if MIN_LEVEL not in RANK:
    MIN_LEVEL = "warning"
EXTRA_FILES = [f.strip() for f in _env("LOG_FILES", "").split(",") if f.strip()]
WIN_LOGS = [x.strip() for x in _env("WIN_LOGS", "System,Application").split(",") if x.strip()]

_ERR_RE = re.compile(r"\b(emerg|panic|fatal|crit(ical)?|error|err|exception|traceback|failed|failure|segfault|oom)\b", re.I)
_WARN_RE = re.compile(r"\b(warn(ing)?|deprecated|timeout|timed out|refused|denied|unreachable|retry(ing)?)\b", re.I)
_CRIT_RE = re.compile(r"\b(emerg|panic|fatal|crit(ical)?|segfault|out of memory|oom-kill)\b", re.I)


def classify(text: str, default: str = "info") -> str:
    """Level of a plain-text log line from its wording."""
    if _CRIT_RE.search(text):
        return "critical"
    if _ERR_RE.search(text):
        return "error"
    if _WARN_RE.search(text):
        return "warning"
    return default


def wanted(level: str) -> bool:
    return RANK.get(level, 6) <= RANK[MIN_LEVEL]


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def entry(ts: float, level: str, source: str, app: str, message: str) -> dict:
    message = (message or "").replace("\x00", "").rstrip()
    if len(message) > MAX_MESSAGE:
        message = message[:MAX_MESSAGE] + " …"
    return {"ts": _iso(ts), "level": level, "source": source[:120], "app": (app or "")[:120], "message": message}


def fold_repeats(entries: list[dict]) -> list[dict]:
    """Collapse identical consecutive messages from the same source/app."""
    out: list[dict] = []
    count = 1
    for e in entries:
        prev = out[-1] if out else None
        if prev and (prev["source"], prev["app"], prev["level"], prev["message"].split(" (repeated ")[0]) == \
                (e["source"], e["app"], e["level"], e["message"]):
            count += 1
            base = prev["message"].split(" (repeated ")[0]
            prev["message"] = f"{base} (repeated {count} times)"
            prev["ts"] = e["ts"]
            continue
        count = 1
        out.append(dict(e))
    return out


# ── journald ─────────────────────────────────────────────────────────────────

_JOURNAL_LEVEL = {0: "emergency", 1: "alert", 2: "critical", 3: "error", 4: "warning", 5: "notice", 6: "info", 7: "debug"}


def _jtext(v) -> str:
    if isinstance(v, list):                 # binary MESSAGE: list of byte values
        try:
            return bytes(v).decode("utf-8", "replace")
        except (TypeError, ValueError):
            return ""
    return str(v or "")


class Journal:
    def __init__(self):
        self.cursor = None

    @staticmethod
    def available() -> bool:
        return not IS_WIN and shutil.which("journalctl") is not None

    def read(self) -> list[dict]:
        prio = str(min(RANK[MIN_LEVEL], 7))
        cmd = ["journalctl", "-o", "json", "--no-pager", "-q", "-p", prio]
        if self.cursor:
            cmd += ["--after-cursor", self.cursor]
        else:
            cmd += ["--since", f"-{BACKFILL_SECS}s"]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=20, errors="replace")
        except (OSError, subprocess.TimeoutExpired) as e:
            log.debug("journalctl: %s", e)
            return []
        out = []
        for line in res.stdout.splitlines():
            try:
                j = json.loads(line)
            except ValueError:
                continue
            self.cursor = j.get("__CURSOR") or self.cursor
            try:
                prio_n = int(j.get("PRIORITY", 6))
            except (TypeError, ValueError):
                prio_n = 6
            try:
                ts = int(j.get("__REALTIME_TIMESTAMP")) / 1e6
            except (TypeError, ValueError):
                ts = time.time()
            app = _jtext(j.get("SYSLOG_IDENTIFIER")) or _jtext(j.get("_SYSTEMD_UNIT")) or _jtext(j.get("_COMM"))
            unit = _jtext(j.get("_SYSTEMD_UNIT"))
            out.append(entry(ts, _JOURNAL_LEVEL.get(prio_n, "info"), f"journal:{unit}" if unit else "journal",
                             app, _jtext(j.get("MESSAGE"))))
        return out[-MAX_BATCH:]


# ── plain files (tail -F) ────────────────────────────────────────────────────

class FileTail:
    def __init__(self, path: str, source: str | None = None, app: str = "", default_level: str = "info"):
        self.path, self.source, self.app, self.default_level = path, source or path, app, default_level
        self.inode = None
        self.pos = None
        self.partial = ""

    def read(self) -> list[dict]:
        try:
            st = os.stat(self.path)
        except OSError:
            self.inode = None
            return []
        if self.pos is None:                      # first sight: start at the end, ship no history
            self.inode, self.pos = st.st_ino, st.st_size
            return []
        if st.st_ino != self.inode or st.st_size < self.pos:
            self.inode, self.pos, self.partial = st.st_ino, 0, ""      # rotated or truncated
        if st.st_size == self.pos:
            return []
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                chunk = f.read(min(st.st_size - self.pos, 4 * 1024 * 1024))
                self.pos = f.tell()
        except OSError as e:
            log.debug("log file %s: %s", self.path, e)
            return []
        text = self.partial + chunk.decode("utf-8", "replace")
        lines = text.split("\n")
        self.partial = lines.pop()                # unfinished last line: wait for the rest
        now = time.time()
        out = []
        for line in lines:
            line = line.rstrip("\r")
            if not line.strip():
                continue
            level = classify(line, self.default_level)
            if wanted(level):
                out.append(entry(now, level, self.source, self.app, line))
        return out[-MAX_BATCH:]


def _pm2_error_logs(pm2_homes: list[str]) -> dict[str, str]:
    """{path: app name} for every PM2 *-error.log."""
    out = {}
    for home in pm2_homes:
        for p in glob.glob(os.path.join(home, "logs", "*-error.log")):
            name = os.path.basename(p)[: -len("-error.log")]
            name = re.sub(r"-\d+$", "", name)           # cluster instances: app-0-error.log
            out[p] = name
    return out


# ── Windows Event Log ────────────────────────────────────────────────────────

_WIN_LEVEL = {"1": "critical", "2": "error", "3": "warning", "4": "info", "0": "info", "5": "debug"}
_NS = "{http://schemas.microsoft.com/win/2004/08/events/event}"


def parse_events(xml_text: str, log_name: str) -> list[tuple[int, dict]]:
    """[(record id, entry)] from wevtutil /f:RenderedXml output."""
    out = []
    try:
        root = ET.fromstring(f"<Events>{xml_text}</Events>")
    except ET.ParseError as e:
        log.debug("eventlog %s: %s", log_name, e)
        return out
    for ev in root.findall(f"{_NS}Event"):
        sysn = ev.find(f"{_NS}System")
        if sysn is None:
            continue
        try:
            rid = int(sysn.findtext(f"{_NS}EventRecordID") or 0)
        except ValueError:
            continue
        prov = sysn.find(f"{_NS}Provider")
        app = prov.get("Name", "") if prov is not None else ""
        tc = sysn.find(f"{_NS}TimeCreated")
        ts = _win_time(tc.get("SystemTime") if tc is not None else None)
        level = _WIN_LEVEL.get(sysn.findtext(f"{_NS}Level") or "4", "info")
        msg = ev.findtext(f"{_NS}RenderingInfo/{_NS}Message") or ""
        if not msg:
            data = [d.text or "" for d in ev.iter(f"{_NS}Data") if d.text]
            msg = " | ".join(data)
        event_id = sysn.findtext(f"{_NS}EventID") or ""
        msg = f"[{event_id}] {msg.strip()}" if event_id else msg.strip()
        out.append((rid, entry(ts, level, f"eventlog:{log_name}", app, msg)))
    return out


def _win_time(v: str | None) -> float:
    """'2026-12-04T10:15:30.1234567Z' (7 fraction digits) → epoch seconds."""
    try:
        s = (v or "").strip().rstrip("Z")
        if "." in s:
            main, frac = s.split(".", 1)
            s = f"{main}.{frac[:6]}"
        return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return time.time()


class EventLog:
    def __init__(self, name: str):
        self.name = name
        self.last_id = None

    def read(self) -> list[dict]:
        # Event Log levels: 1 critical, 2 error, 3 warning (information is too noisy to ship).
        levels = [k for k, v in (("1", "critical"), ("2", "error"), ("3", "warning")) if wanted(v)] or ["1"]
        cond = " or ".join(f"Level={k}" for k in levels)
        if self.last_id is None:
            q = f"*[System[({cond}) and TimeCreated[timediff(@SystemTime) <= {BACKFILL_SECS * 1000}]]]"
        else:
            q = f"*[System[({cond}) and EventRecordID > {self.last_id}]]"
        cmd = ["wevtutil", "qe", self.name, f"/q:{q}", "/f:RenderedXml", "/rd:true", f"/c:{MAX_BATCH}"]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=30, errors="replace",
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired) as e:
            log.debug("wevtutil %s: %s", self.name, e)
            return []
        events = parse_events(res.stdout, self.name)
        if self.last_id is None and not events:
            self.last_id = self._latest_id()
            return []
        if events:
            self.last_id = max(self.last_id or 0, max(r for r, _ in events))
        events.sort(key=lambda x: x[0])                   # /rd:true returns newest first
        return [e for _, e in events]

    def _latest_id(self) -> int:
        try:
            res = subprocess.run(["wevtutil", "qe", self.name, "/f:RenderedXml", "/rd:true", "/c:1"],
                                 capture_output=True, text=True, timeout=15, errors="replace",
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            ev = parse_events(res.stdout, self.name)
            return ev[0][0] if ev else 0
        except (OSError, subprocess.TimeoutExpired):
            return 0


# ── collector ────────────────────────────────────────────────────────────────

class Collector:
    def __init__(self):
        self.journal = Journal() if Journal.available() else None
        self.files: dict[str, FileTail] = {}
        self.events = [EventLog(n) for n in WIN_LOGS] if IS_WIN else []
        self.pending: list[dict] = []
        paths = list(EXTRA_FILES)
        if not IS_WIN and not self.journal:
            paths += [p for p in ("/var/log/syslog", "/var/log/messages") if os.path.exists(p)][:1]
        for p in paths:
            self.files[p] = FileTail(p)

    def describe(self) -> str:
        parts = []
        if self.journal:
            parts.append("journald")
        if self.events:
            parts.append("Event Log (" + ", ".join(e.name for e in self.events) + ")")
        files = [p for p, t in self.files.items() if not t.source.startswith("pm2:")]
        if files:
            parts.append(f"{len(files)} file(s)")
        pm2 = sum(1 for t in self.files.values() if t.source.startswith("pm2:"))
        if pm2:
            parts.append(f"{pm2} PM2 error log(s)")
        return (", ".join(parts) or "nothing to read") + f"; {MIN_LEVEL} and worse"

    def set_pm2_homes(self, homes: list[str]) -> None:
        for path, name in _pm2_error_logs(homes).items():
            if path not in self.files:
                # PM2 error logs are a program's stderr: unknown wording counts as a warning.
                self.files[path] = FileTail(path, source=f"pm2:{name}", app=name, default_level="warning")

    def collect(self) -> list[dict]:
        batch: list[dict] = []
        for src in ([self.journal] if self.journal else []) + self.events + list(self.files.values()):
            try:
                batch += [e for e in src.read() if wanted(e["level"])]
            except Exception as e:                # never let one source break reporting
                log.debug("log source failed: %s", e)
        batch.sort(key=lambda e: e["ts"])
        self.pending = (self.pending + fold_repeats(batch))[-MAX_PENDING:]
        return self.pending[:MAX_BATCH]

    def sent(self, n: int) -> None:
        """The first n pending entries reached the server."""
        self.pending = self.pending[n:]


_collector: Collector | None = None
_last = {"t": 0.0}


def collector() -> Collector | None:
    global _collector
    if not ENABLED:
        return None
    if _collector is None:
        _collector = Collector()
    return _collector


def due(interval: float) -> bool:
    now = time.time()
    if now - _last["t"] < interval:
        return False
    _last["t"] = now
    return True
