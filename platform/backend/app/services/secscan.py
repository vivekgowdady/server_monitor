"""
CVE matching and file-integrity monitoring (runs in SecurityRunner, one per deployment).

CVEs: the agent reports installed OS packages (source name + version) and its
OSV ecosystem in inventory_info.packages. When an admin turns on
"vuln_scan_enabled", each server's list is matched against OSV.dev
(https://osv.dev, free, no key) when it changes and at least once a day; the
advisories found are cached in vuln_advisories and shared by all servers.
Only package names and versions leave this server: never host names or IPs.
Windows servers are matched against Microsoft's security updates instead (services/msrc.py,
called from tick()).

File integrity: the agent sends hashes of security-critical files
(fim_info). Each new snapshot is compared with the last one processed
(fim_state); differences become fim_events. The first snapshot is only the
baseline. The comparison happens here, not on the agent, so a tampered agent
state can't hide a change.
"""
import hashlib
import json
import logging
import math
import threading
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.db import lock_connection
from app.models.security import FimEvent, FimState, VulnAdvisory, VulnFinding, VulnScan
from app.services import app_settings as store
from app.services import msrc

log = logging.getLogger("secscan")
OSV = "https://api.osv.dev/v1"
RUNNER_LOCK_ID = 74210417
TICK_SECS = 60
RESCAN_HOURS = 24
ADVISORY_TTL_DAYS = 7
DETAILS_PER_TICK = 400          # advisory look-ups per cycle; the rest wait for the next one
SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "unknown": 4}

# Files whose change is worth waking someone up for.
HIGH_PATHS = ("/etc/shadow", "/etc/passwd", "/etc/gshadow", "/etc/group", "/etc/sudoers", "/etc/sudoers.d/",
              "authorized_keys", "/etc/ld.so.preload", "/etc/pam.d/", "/usr/bin/sudo", "/usr/sbin/sshd",
              "/usr/bin/passwd", "/bin/login", "/usr/bin/login", "/etc/ssh/sshd_config", "\\StartUp\\", "\\Scripts\\")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(v):
    return v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)


def enabled(db: Session) -> bool:
    return store.get(db, "vuln_scan_enabled", "0") == "1"


# ═══════════════════════ CVSS ═══════════════════════

_W = {"AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}, "AC": {"L": 0.77, "H": 0.44},
      "UI": {"N": 0.85, "R": 0.62}, "C": {"H": 0.56, "L": 0.22, "N": 0.0}}


def _roundup(x: float) -> float:
    i = round(x * 100000)
    return i / 100000.0 if i % 10000 == 0 else (math.floor(i / 10000) + 1) / 10.0


def cvss3_score(vector: str) -> float | None:
    """CVSS v3.x base score from its vector string (CVSS:3.1/AV:N/AC:L/...)."""
    try:
        m = dict(p.split(":", 1) for p in vector.split("/")[1:])
        scope_changed = m["S"] == "C"
        pr = {"N": 0.85, "L": 0.68 if scope_changed else 0.62, "H": 0.5 if scope_changed else 0.27}[m["PR"]]
        iss = 1 - (1 - _W["C"][m["C"]]) * (1 - _W["C"][m["I"]]) * (1 - _W["C"][m["A"]])
        impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if scope_changed else 6.42 * iss
        expl = 8.22 * _W["AV"][m["AV"]] * _W["AC"][m["AC"]] * pr * _W["UI"][m["UI"]]
        if impact <= 0:
            return 0.0
        return _roundup(min(1.08 * (impact + expl), 10)) if scope_changed else _roundup(min(impact + expl, 10))
    except (KeyError, ValueError, IndexError):
        return None


def band(score: float) -> str:
    return "critical" if score >= 9 else "high" if score >= 7 else "medium" if score >= 4 else "low" if score > 0 else "unknown"


def severity_of(rec: dict) -> tuple[str, float | None]:
    best = None
    for s in rec.get("severity") or []:
        t, v = s.get("type", ""), str(s.get("score", ""))
        if t.startswith("CVSS_V3"):
            sc = cvss3_score(v)
            if sc is not None and (best is None or sc > best):
                best = sc
    if best is not None:
        return band(best), best
    words = [str(s.get("score", "")).lower() for s in rec.get("severity") or [] if s.get("type") == "Ubuntu"]
    words += [str((rec.get("database_specific") or {}).get("severity", "")).lower()]
    for a in rec.get("affected") or []:
        words.append(str((a.get("ecosystem_specific") or {}).get("urgency", "")).lower())
        words.append(str((a.get("database_specific") or {}).get("severity", "")).lower())
    for w, sev in (("critical", "critical"), ("high", "high"), ("important", "high"), ("medium", "medium"),
                   ("moderate", "medium"), ("low", "low"), ("negligible", "low"), ("unimportant", "low")):
        if w in words:
            return sev, None
    return "unknown", None


def affected_of(rec: dict) -> list[dict]:
    out = []
    for a in rec.get("affected") or []:
        pkg = a.get("package") or {}
        fixed = [e["fixed"] for r in a.get("ranges") or [] for e in r.get("events") or [] if "fixed" in e]
        out.append({"package": pkg.get("name", ""), "ecosystem": pkg.get("ecosystem", ""), "fixed": fixed[-1] if fixed else ""})
    return out


def cves_of(rec: dict) -> list[str]:
    ids = [rec.get("id", "")] + list(rec.get("aliases") or []) + list(rec.get("upstream") or [])
    return sorted({i for i in ids if i.startswith("CVE-")})


# ═══════════════════════ OSV ═══════════════════════

def query_batch(http: httpx.Client, ecosystem: str, pkgs: list[tuple[str, str]]) -> dict[tuple[str, str], list[str]]:
    """{(package, version): [advisory ids]} for every package that has any."""
    out: dict[tuple[str, str], list[str]] = {}
    for i in range(0, len(pkgs), 1000):
        chunk = pkgs[i:i + 1000]
        r = http.post(f"{OSV}/querybatch", json={"queries": [
            {"package": {"name": n, "ecosystem": ecosystem}, "version": v} for n, v in chunk]}, timeout=60)
        r.raise_for_status()
        for (n, v), res in zip(chunk, r.json().get("results") or []):
            ids = [x["id"] for x in (res or {}).get("vulns") or [] if x.get("id")]
            if ids:
                out[(n, v)] = ids
    return out


def fetch_advisory(http: httpx.Client, vid: str) -> dict:
    r = http.get(f"{OSV}/vulns/{vid}", timeout=30)
    r.raise_for_status()
    return r.json()


def store_advisory(db: Session, rec: dict, now: datetime) -> VulnAdvisory:
    sev, score = severity_of(rec)
    adv = db.get(VulnAdvisory, rec["id"]) or VulnAdvisory(id=rec["id"])
    adv.summary = (rec.get("summary") or rec.get("details") or "")[:500]
    adv.severity, adv.score, adv.cves = sev, score, cves_of(rec)
    adv.modified, adv.affected, adv.fetched_at = str(rec.get("modified", ""))[:40], affected_of(rec), now
    db.add(adv)
    return adv


def packages_hash(eco: str, pkgs: list) -> str:
    return hashlib.sha256(json.dumps([eco, sorted(map(list, pkgs))]).encode()).hexdigest()


def apply_scan(db: Session, table: str, eco: str, pkgs: list, hits: dict, now: datetime) -> int:
    """Replace a server's findings with `hits`; keep first_seen of ones still there."""
    old = {(f.package, f.vuln_id): f for f in db.scalars(select(VulnFinding).where(VulnFinding.table_name == table,
                                                                                VulnFinding.source != "msrc"))}
    seen = set()
    for (name, ver), ids in hits.items():
        for vid in ids:
            seen.add((name, vid))
            adv = db.get(VulnAdvisory, vid)
            fixed = next((a["fixed"] for a in (adv.affected if adv else []) or []
                          if a.get("package") == name and a.get("ecosystem", "").split(":")[0] == eco.split(":")[0]), "")
            f = old.get((name, vid))
            if f is None:
                f = VulnFinding(table_name=table, package=name[:200], vuln_id=vid[:80], first_seen=now)
                old[(name, vid)] = f
                db.add(f)
            f.version, f.fixed_version, f.last_seen = ver[:120], (fixed or "")[:120], now
    for key, f in old.items():
        if key not in seen:
            db.delete(f)
    sc = db.get(VulnScan, table) or VulnScan(table_name=table)
    sc.ecosystem, sc.package_count, sc.packages_hash = eco, len(pkgs), packages_hash(eco, pkgs)
    sc.scanned_at, sc.status, sc.error = now, "ok", ""
    db.add(sc)
    return len(seen)


def scan_server(db: Session, table: str, packages: dict, http: httpx.Client, now: datetime, budget: list[int]) -> int:
    eco = str(packages.get("ecosystem") or "")
    pkgs = [(str(p[0]), str(p[1])) for p in packages.get("list") or [] if isinstance(p, (list, tuple)) and len(p) == 2]
    hits = query_batch(http, eco, pkgs)
    ids = {vid for v in hits.values() for vid in v}
    fresh = now - timedelta(days=ADVISORY_TTL_DAYS)
    have = {a.id: a for a in db.scalars(select(VulnAdvisory).where(VulnAdvisory.id.in_(ids)))} if ids else {}
    for vid in sorted(ids):
        a = have.get(vid)
        if a is not None and _aware(a.fetched_at) > fresh:
            continue
        if budget[0] <= 0:
            break
        budget[0] -= 1
        try:
            store_advisory(db, fetch_advisory(http, vid), now)
        except (httpx.HTTPError, KeyError, ValueError) as e:
            log.debug("advisory %s: %s", vid, e)
    db.flush()
    return apply_scan(db, table, eco, pkgs, hits, now)


def due_for_scan(db: Session, table: str, packages: dict, now: datetime) -> bool:
    sc = db.get(VulnScan, table)
    if sc is None or sc.scanned_at is None:
        return True
    eco = str(packages.get("ecosystem") or "")
    pk = [tuple(p) for p in packages.get("list") or [] if isinstance(p, (list, tuple)) and len(p) == 2]
    return sc.packages_hash != packages_hash(eco, pk) or now - _aware(sc.scanned_at) > timedelta(hours=RESCAN_HOURS)


# ═══════════════════════ file integrity ═══════════════════════

def path_severity(path: str) -> str:
    return "high" if any(h in path for h in HIGH_PATHS) else "medium"


def diff_files(old: dict, new: dict) -> list[dict]:
    """[{path, change, severity, detail}] between two snapshots {path: [sha, size, mtime, mode, uid]}."""
    out = []
    for p in sorted(set(old) | set(new)):
        a, b = old.get(p), new.get(p)
        if a == b:
            continue
        if a is None:
            change, detail = "added", {"sha256": b[0][:16], "size": b[1], "mode": b[3], "uid": b[4]}
        elif b is None:
            change, detail = "removed", {"sha256": a[0][:16], "size": a[1]}
        elif a[0] != b[0] or a[1] != b[1]:
            change, detail = "modified", {"sha256": [a[0][:16], b[0][:16]], "size": [a[1], b[1]],
                                          "mtime": datetime.fromtimestamp(b[2], timezone.utc).isoformat()}
        elif a[3] != b[3]:
            change, detail = "permissions", {"mode": [a[3], b[3]]}
        elif a[4] != b[4]:
            change, detail = "owner", {"uid": [a[4], b[4]]}
        else:
            continue                                   # only mtime moved (touch): not a content change
        out.append({"path": p, "change": change, "severity": path_severity(p), "detail": detail})
    return out


def process_fim(db: Session, table: str, rows: list[tuple[datetime, dict]]) -> int:
    """Feed new fim_info snapshots (oldest first) for one server; returns events written."""
    st = db.get(FimState, table)
    n = 0
    for ts, info in rows:
        files = (info or {}).get("files")
        if not isinstance(files, dict):
            continue
        files = {str(k)[:500]: v for k, v in files.items() if isinstance(v, list) and len(v) == 5}
        if st is None:
            st = FimState(table_name=table, baseline_at=_aware(ts), files=files, last_ts=_aware(ts))
            db.add(st)
            continue
        for e in diff_files(st.files or {}, files):
            db.add(FimEvent(table_name=table, path=e["path"], change=e["change"], severity=e["severity"], detail=e["detail"],
                            detected_at=_aware(ts)))
            n += 1
        st.files, st.last_ts = files, _aware(ts)
    return n


def reset_baseline(db: Session, table: str) -> None:
    db.execute(delete(FimState).where(FimState.table_name == table))


# ═══════════════════════ runner (PostgreSQL) ═══════════════════════

def _machines(cur) -> list[str]:
    cur.execute("""SELECT r.table_name FROM machine_registry r JOIN information_schema.columns c
                   ON c.table_name = r.table_name AND c.column_name = 'fim_info'""")
    return [r["table_name"] for r in cur.fetchall()]


def tick(session_factory, http: httpx.Client | None = None) -> dict:
    from psycopg2 import sql
    from psycopg2.extras import RealDictCursor
    from app.services import inventory as inv
    from app.services import metrics as m
    stats = {"fim_events": 0, "scanned": 0}
    now = utcnow()
    with session_factory() as db:
        cur = db.connection().connection.cursor(cursor_factory=RealDictCursor)
        tables = [t for t in _machines(cur) if m.TABLE_RE.match(t)]
        for t in tables:
            st = db.get(FimState, t)
            since = _aware(st.last_ts) if st and st.last_ts else now - timedelta(days=2)
            cur.execute(sql.SQL("SELECT ts, fim_info FROM {} WHERE fim_info IS NOT NULL AND ts > %s ORDER BY ts LIMIT 50")
                        .format(sql.Identifier(t)), (since,))
            rows = [(r["ts"], m.as_json(r["fim_info"])) for r in cur.fetchall()]
            if rows:
                stats["fim_events"] += process_fim(db, t, rows)
        db.commit()
        if not enabled(db):
            return stats
        own = http is None
        http = http or httpx.Client(headers={"User-Agent": "InfraPulse-vulnscan"})
        budget = [DETAILS_PER_TICK]
        windows: dict[str, dict] = {}                  # Windows servers: matched against MSRC below
        try:
            for t in tables:
                cur = db.connection().connection.cursor(cursor_factory=RealDictCursor)
                inventory, _ = inv.latest(cur, t)
                wu = (inventory or {}).get("windows_updates")
                if isinstance(wu, dict) and wu.get("build"):
                    windows[t] = wu
                if budget[0] <= 0:
                    continue
                pk = (inventory or {}).get("packages")
                if not isinstance(pk, dict) or not pk.get("ecosystem") or not due_for_scan(db, t, pk, now):
                    continue
                try:
                    scan_server(db, t, pk, http, now, budget)
                    stats["scanned"] += 1
                except httpx.HTTPError as e:
                    db.rollback()
                    sc = db.get(VulnScan, t) or VulnScan(table_name=t)
                    sc.status, sc.error, sc.scanned_at = "error", f"OSV.dev: {e}"[:500], now
                    db.add(sc)
                db.commit()
            stats["windows"] = msrc.run(db, windows, http, now)
        finally:
            if own:
                http.close()
    return stats


class SecurityRunner(threading.Thread):
    """Background loop; holds a Postgres advisory lock so only one runs."""

    def __init__(self, engine, session_factory):
        super().__init__(name="secscan", daemon=True)
        self.engine, self.session_factory = engine, session_factory
        self.stop_event = threading.Event()

    def run(self):
        lock_conn = None
        while not self.stop_event.is_set():
            try:
                if lock_conn is None:
                    lock_conn = lock_connection(self.engine)
                    cur = lock_conn.cursor()
                    cur.execute("SELECT pg_try_advisory_lock(%s)", (RUNNER_LOCK_ID,))
                    got = cur.fetchone()[0]
                    lock_conn.commit()
                    if not got:
                        lock_conn.close()
                        lock_conn = None
                        self.stop_event.wait(60)
                        continue
                    log.info("Security scanner started")
                tick(self.session_factory)
            except Exception:
                log.exception("Security scan cycle failed")
                if lock_conn is not None:
                    try:
                        lock_conn.close()
                    except Exception:
                        pass
                    lock_conn = None
            self.stop_event.wait(TICK_SECS)
        if lock_conn is not None:
            lock_conn.close()
