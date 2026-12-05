"""
CVE matching for Windows servers, from Microsoft's security update guide (MSRC CVRF API,
https://api.msrc.microsoft.com/cvrf/v3.0, free, no key). Runs inside SecurityRunner
(secscan.tick) when "vuln_scan_enabled" is on and a Windows agent reports windows_updates.

  - The monthly documents ("2026-Nov") of the last MONTHS months are fetched once and kept
    in msrc_documents, reduced to the Windows releases: per release, each CVE with its
    fixing KBs, fixed builds, CVSS score and Microsoft severity. Once a day the index is
    checked; months not cached yet and the latest month are (re)fetched.
  - The agent reports its Windows release, full build (CurrentBuild.UBR) and installed KBs.
    A server is affected by a CVE listed for its release when its build is lower than the
    fixed build (when Microsoft gives one) and none of the fixing KBs, nor a KB that
    replaces one of them, is installed.
  - Findings go into vuln_findings / vuln_advisories with source "msrc", so the Security
    page and the vuln_critical incident rule treat them like Linux (OSV) findings.

Nothing about the servers is sent to Microsoft: only the public documents are downloaded.
Untested on real Windows servers so far (the UI says so).
"""
import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.security import MsrcDocument, VulnAdvisory, VulnFinding, VulnScan
from app.services import app_settings as store

log = logging.getLogger("secscan")
MSRC = "https://api.msrc.microsoft.com/cvrf/v3.0"
HEADERS = {"Accept": "application/json"}
MONTHS = 24                     # months of security updates kept
REFRESH_HOURS = 24
FETCH_PER_TICK = 2              # monthly documents are ~20 MB each: a few per cycle
RESCAN_HOURS = 24
CHECKED_KEY = "msrc_checked_at"
SOURCE = "msrc"
DOC_RE = re.compile(r"^\d{4}-(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)$")
KB_RE = re.compile(r"\b(\d{6,8})\b")
MS_SEVERITY = {"critical": "critical", "important": "high", "moderate": "medium", "low": "low"}
SEV_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3, "unknown": 4, "": 5}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(v):
    return v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)


# ═══════════════════════ release names ═══════════════════════
# Both sides are reduced to one key:
#   "Windows Server 2022", "Windows Server 2022 (Server Core)", "Windows Server 23H2 (Server Core)",
#   "Windows 11 23H2 x64", "Windows 10 22H2 arm64", "Windows 10 1607 x86"

# Major build -> release. The build is more reliable than the names the agent reads:
# Windows 11 still calls itself "Windows 10" in ProductName, and in-place upgrades can leave it stale.
SERVER_BUILDS = {6003: "2008", 7601: "2008 R2", 9200: "2012", 9600: "2012 R2", 14393: "2016", 17763: "2019",
                 20348: "2022", 25398: "23H2", 26100: "2025"}
CLIENT_BUILDS = {10240: ("10", "1507"), 10586: ("10", "1511"), 14393: ("10", "1607"), 15063: ("10", "1703"),
                 16299: ("10", "1709"), 17134: ("10", "1803"), 17763: ("10", "1809"), 18362: ("10", "1903"),
                 18363: ("10", "1909"), 19041: ("10", "2004"), 19042: ("10", "20H2"), 19043: ("10", "21H1"),
                 19044: ("10", "21H2"), 19045: ("10", "22H2"), 22000: ("11", "21H2"), 22621: ("11", "22H2"),
                 22631: ("11", "23H2"), 26100: ("11", "24H2"), 26200: ("11", "25H2"), 26300: ("11", "26H2"),
                 28000: ("11", "26H1")}
ARCH = {"amd64": "x64", "x64": "x64", "x86_64": "x64", "em64t": "x64", "arm64": "arm64", "aarch64": "arm64",
        "x86": "x86", "i386": "x86", "i686": "x86", "32-bit": "x86", "x64-based": "x64", "arm64-based": "arm64"}

_MS_SERVER = re.compile(r"^Windows Server (\d{4}(?: R2)?)(?:, (\d{2}H\d) Edition)?"
                        r"(?: for (?:32-bit|x64-based|Itanium-based) Systems)?(?: Service Pack \d)?"
                        r"( \(Server Core installation\))?$", re.I)
_MS_CLIENT = re.compile(r"^Windows (10|11)(?: Version (\w+))? for (32-bit|x64-based|ARM64-based) Systems$", re.I)


def _server_key(ver: str, core: bool) -> str:
    return f"Windows Server {ver}{' (Server Core)' if core else ''}"


def _client_key(major: str, ver: str, arch: str) -> str:
    return f"Windows {major} {ver.upper()} {arch}"


def product_key(name: str) -> str | None:
    """Key of an MSRC product name, or None when it isn't a Windows release
    (apps "on Windows 11", .NET, Windows Admin Center, Windows Sandbox…)."""
    n = re.sub(r"\s+", " ", (name or "").strip())
    m = _MS_SERVER.match(n)
    if m:
        return _server_key(m.group(2).upper() if m.group(2) else m.group(1).upper(), bool(m.group(3)))
    m = _MS_CLIENT.match(n)
    if m:
        major = m.group(1)
        ver = m.group(2) or ("1507" if major == "10" else "21H2")   # first releases were listed without a version
        return _client_key(major, ver, ARCH[m.group(3).lower()])
    return None


def parse_build(s) -> tuple[int, int] | None:
    """(major build, UBR) from "20348.2849" or "10.0.20348.2849"."""
    parts = [p for p in re.split(r"[.\s]", str(s or "").strip()) if p]
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if len(nums) >= 4:
        nums = nums[2:4]
    if not nums or nums[0] < 1000:
        return None
    return nums[0], (nums[1] if len(nums) > 1 else 0)


def server_key(wu: dict) -> str | None:
    """Key of what a Windows agent reports (inventory windows_updates), or None if unknown."""
    if not isinstance(wu, dict):
        return None
    b = parse_build(wu.get("build"))
    major = b[0] if b else 0
    names = " ".join(str(wu.get(k) or "") for k in ("product", "product_name", "edition")).lower()
    itype = str(wu.get("installation_type") or "").lower()
    is_server = itype.startswith("server") or "server" in names
    core = itype == "server core" or "server core" in names
    ver = str(wu.get("display_version") or "").strip()
    if is_server:
        rel = SERVER_BUILDS.get(major)
        if not rel:
            m = re.search(r"server (\d{4}(?: r2)?)", names)
            rel = m.group(1).upper() if m else None
        return _server_key(rel, core) if rel else None
    arch = ARCH.get(str(wu.get("arch") or "").lower(), "x64")
    if major in CLIENT_BUILDS:
        win, rel = CLIENT_BUILDS[major]
        return _client_key(win, rel, arch)
    m = re.search(r"windows (10|11)\b", names)
    if major >= 22000:
        win = "11"
    elif major >= 10240:
        win = "10"
    else:
        win = m.group(1) if m else None
    if not win or not re.fullmatch(r"\d{2}H\d|\d{4}", ver, re.I):
        return None
    return _client_key(win, ver, arch)


# ═══════════════════════ documents ═══════════════════════

def _kb(desc) -> str | None:
    m = KB_RE.search(str(desc or ""))
    return f"KB{m.group(1)}" if m else None


def parse_document(doc: dict) -> dict:
    """Reduce one monthly CVRF document to the Windows releases:
    {"products": {key: {cve: [kbs, fixed_builds, score, severity]}}, "titles": {cve: title},
     "supersedes": {kb: [older kbs it replaces]}}"""
    keys = {}
    for p in (doc.get("ProductTree") or {}).get("FullProductName") or []:
        k = product_key(p.get("Value", ""))
        if k:
            keys[str(p.get("ProductID"))] = k
    products: dict[str, dict] = {}
    titles: dict[str, str] = {}
    supersedes: dict[str, set] = {}
    for v in doc.get("Vulnerability") or []:
        cve = str(v.get("CVE") or "")
        if not cve.startswith("CVE-"):
            continue
        affected = {pid for s in v.get("ProductStatuses") or [] if s.get("Type") == 3
                    for pid in s.get("ProductID") or [] if pid in keys}
        if not affected:
            continue
        titles[cve] = str((v.get("Title") or {}).get("Value") or "")[:300]
        score: dict[str, float] = {}
        for s in v.get("CVSSScoreSets") or []:
            for pid in s.get("ProductID") or []:
                if isinstance(s.get("BaseScore"), (int, float)):
                    score[pid] = max(score.get(pid, 0.0), float(s["BaseScore"]))
        sev: dict[str, str] = {}
        for t in v.get("Threats") or []:
            if t.get("Type") == 3:
                word = MS_SEVERITY.get(str((t.get("Description") or {}).get("Value") or "").lower(), "")
                for pid in t.get("ProductID") or []:
                    if SEV_RANK[word] < SEV_RANK[sev.get(pid, "")]:
                        sev[pid] = word
        fixes: dict[str, list] = {}
        for r in v.get("Remediations") or []:
            if r.get("Type") != 2:                     # 2 = vendor fix
                continue
            kb = _kb((r.get("Description") or {}).get("Value"))
            if not kb:
                continue
            old = {f"KB{x}" for x in KB_RE.findall(str(r.get("Supercedence") or ""))}
            if old:
                supersedes.setdefault(kb, set()).update(old)
            for pid in r.get("ProductID") or []:
                fixes.setdefault(pid, []).append((kb, str(r.get("FixedBuild") or "")))
        for pid in affected:
            e = products.setdefault(keys[pid], {}).setdefault(cve, [[], [], None, ""])
            for kb, fb in fixes.get(pid, []):
                if kb not in e[0]:
                    e[0].append(kb)
                if fb and fb not in e[1]:
                    e[1].append(fb)
            if pid in score and (e[2] is None or score[pid] > e[2]):
                e[2] = score[pid]
            if SEV_RANK[sev.get(pid, "")] < SEV_RANK[e[3]]:
                e[3] = sev[pid]
    return {"products": products, "titles": titles, "supersedes": {k: sorted(v) for k, v in supersedes.items()}}


def monthly_docs(index: dict) -> list[dict]:
    """Monthly security update documents from /updates, newest first (skips Mariner notes, early releases)."""
    out = [u for u in index.get("value") or [] if DOC_RE.match(str(u.get("ID") or ""))
           and "security update" in str(u.get("DocumentTitle") or "").lower()]
    return sorted(out, key=lambda u: str(u.get("InitialReleaseDate") or ""), reverse=True)


def _dt(s) -> datetime | None:
    try:
        return _aware(datetime.fromisoformat(str(s).replace("Z", "+00:00")))
    except ValueError:
        return None


def refresh(db: Session, http: httpx.Client, now: datetime) -> int:
    """Fetch documents missing from the cache (and the latest month once a day). Returns documents fetched."""
    last = _dt(store.get(db, CHECKED_KEY, ""))
    if last and now - last < timedelta(hours=REFRESH_HOURS):
        return 0
    r = http.get(f"{MSRC}/updates", headers=HEADERS, timeout=60)
    r.raise_for_status()
    docs = monthly_docs(r.json())[:MONTHS]
    have = {d.id: d for d in db.scalars(select(MsrcDocument))}
    keep = {u["ID"] for u in docs}
    todo = [u for u in docs if u["ID"] not in have]
    latest = have.get(docs[0]["ID"]) if docs else None
    if latest is not None and now - _aware(latest.fetched_at) >= timedelta(hours=REFRESH_HOURS):
        todo.insert(0, docs[0])                        # the latest month is revised often: once a day
    n = 0
    for u in todo[:FETCH_PER_TICK]:
        rr = http.get(f"{MSRC}/cvrf/{u['ID']}", headers=HEADERS, timeout=180)
        rr.raise_for_status()
        data = parse_document(rr.json())
        d = have.get(u["ID"]) or MsrcDocument(id=u["ID"])
        d.released_at, d.current_release = _dt(u.get("InitialReleaseDate")), str(u.get("CurrentReleaseDate") or "")[:40]
        d.data, d.cves, d.fetched_at = data, len(data["titles"]), now
        db.add(d)
        db.commit()
        n += 1
    for i, d in have.items():
        if i not in keep and docs:
            db.delete(d)
    if len(todo) <= FETCH_PER_TICK:                    # everything fetched: next check tomorrow
        store.put(db, CHECKED_KEY, now.isoformat())
    db.commit()
    return n


def data_version(db: Session) -> str:
    """Changes whenever a cached document is added or refetched (servers are then re-matched)."""
    ver = [f"{i}@{_aware(at).isoformat() if at else ''}" for i, at in
           db.execute(select(MsrcDocument.id, MsrcDocument.fetched_at).order_by(MsrcDocument.id))]
    return hashlib.sha256("|".join(ver).encode()).hexdigest()[:16] if ver else ""


def merged(db: Session) -> dict:
    """All cached months combined: {"products": {key: {cve: [...]}}, "titles", "supersedes", "version"}."""
    products: dict[str, dict] = {}
    titles: dict[str, str] = {}
    sup: dict[str, set] = {}
    for d in db.scalars(select(MsrcDocument).order_by(MsrcDocument.released_at)):
        data = d.data or {}
        titles.update(data.get("titles") or {})
        for kb, old in (data.get("supersedes") or {}).items():
            sup.setdefault(kb, set()).update(old)
        for key, cves in (data.get("products") or {}).items():
            dst = products.setdefault(key, {})
            for cve, (kbs, builds, score, sev) in cves.items():
                e = dst.setdefault(cve, [[], [], None, ""])
                e[0] += [k for k in kbs if k not in e[0]]
                e[1] += [b for b in builds if b not in e[1]]
                if score is not None and (e[2] is None or score > e[2]):
                    e[2] = score
                if SEV_RANK.get(sev, 5) < SEV_RANK.get(e[3], 5):
                    e[3] = sev
    return {"products": products, "titles": titles, "supersedes": sup, "version": data_version(db)}


# ═══════════════════════ matching ═══════════════════════

def covered_kbs(installed, supersedes: dict) -> set[str] | None:
    """Installed KBs plus every KB they replace, directly or through a chain."""
    if installed is None:
        return None
    seen = {str(k).upper() for k in installed}
    todo = list(seen)
    while todo:
        for old in supersedes.get(todo.pop(), ()):
            if old not in seen:
                seen.add(old)
                todo.append(old)
    return seen


def is_affected(entry: list, build: tuple[int, int] | None, covered: set[str] | None) -> bool:
    """entry = [kbs, fixed_builds, score, severity]. Without a comparable fixed build and without
    the KB list there's nothing to go on: not reported (no guessing)."""
    kbs, builds = entry[0], entry[1]
    fixed = [b for b in map(parse_build, builds) if b and build and b[0] == build[0]]
    if fixed and build:
        if build >= min(fixed):                       # the lowest fixed build (hotpatch or regular) is enough
            return False
        return not (covered and covered & set(kbs))
    if covered is None or not kbs:
        return False
    return not (covered & set(kbs))


def match(wu: dict, data: dict) -> list[dict]:
    """[{cve, kbs, fixed_build, score, severity, title}] affecting one Windows server."""
    key = server_key(wu)
    if not key:
        return []
    build = parse_build(wu.get("build"))
    installed = wu.get("hotfixes")
    covered = covered_kbs(installed if isinstance(installed, list) else None, data.get("supersedes") or {})
    out = []
    for cve, e in (data.get("products") or {}).get(key, {}).items():
        if is_affected(e, build, covered):
            fixed = sorted((b for b in map(parse_build, e[1]) if b and build and b[0] == build[0]), reverse=True)
            out.append({"cve": cve, "kbs": e[0], "fixed_build": f"{fixed[0][0]}.{fixed[0][1]}" if fixed else "",
                        "score": e[2], "severity": e[3], "title": (data.get("titles") or {}).get(cve, "")})
    return sorted(out, key=lambda x: x["cve"])


def _band(score, ms_sev: str) -> str:
    if score is not None and score > 0:
        return "critical" if score >= 9 else "high" if score >= 7 else "medium" if score >= 4 else "low"
    return ms_sev or "unknown"


def scan_hash(key: str, wu: dict, version: str) -> str:
    return hashlib.sha256(json.dumps([key, str(wu.get("build") or ""), sorted(wu.get("hotfixes") or []), version]).encode()).hexdigest()


def due(db: Session, table: str, wu: dict, version: str, now: datetime) -> bool:
    sc = db.get(VulnScan, table)
    if sc is None or sc.scanned_at is None:
        return True
    return sc.packages_hash != scan_hash(server_key(wu) or "", wu, version) or now - _aware(sc.scanned_at) > timedelta(hours=RESCAN_HOURS)


def scan_server(db: Session, table: str, wu: dict, data: dict, now: datetime) -> int:
    """Replace a Windows server's MSRC findings; keeps first_seen of ones still there."""
    key = server_key(wu)
    sc = db.get(VulnScan, table) or VulnScan(table_name=table)
    sc.ecosystem, sc.package_count = f"MSRC:{key or 'unknown'}"[:60], len(wu.get("hotfixes") or [])
    sc.packages_hash, sc.scanned_at = scan_hash(key or "", wu, data.get("version", "")), now
    db.add(sc)
    if not key:
        sc.status, sc.error = "error", f"Windows release not recognised ({wu.get('product') or '?'}, build {wu.get('build') or '?'})."[:500]
        return 0
    hits = match(wu, data)
    old = {f.vuln_id: f for f in db.scalars(select(VulnFinding).where(VulnFinding.table_name == table, VulnFinding.source == SOURCE))}
    seen = set()
    build = str(wu.get("build") or "")
    for h in hits:
        vid = f"MSRC-{h['cve']}"[:80]
        seen.add(vid)
        adv = db.get(VulnAdvisory, vid) or VulnAdvisory(id=vid)
        adv.summary, adv.severity, adv.score = h["title"][:500], _band(h["score"], h["severity"]), h["score"]
        adv.cves, adv.modified, adv.affected, adv.fetched_at, adv.source = [h["cve"]], "", [], now, SOURCE
        db.add(adv)
        f = old.get(vid)
        if f is None:
            f = VulnFinding(table_name=table, package=key[:200], vuln_id=vid, first_seen=now, source=SOURCE)
            old[vid] = f
            db.add(f)
        fixed = " / ".join(h["kbs"][:3]) + (f" (build {h['fixed_build']})" if h["fixed_build"] else "")
        f.package, f.version, f.fixed_version, f.last_seen = key[:200], build[:120], fixed[:120], now
    for vid, f in old.items():
        if vid not in seen:
            db.delete(f)
    sc.status, sc.error = "ok", ""
    return len(seen)


def run(db: Session, windows: dict[str, dict], http: httpx.Client, now: datetime) -> int:
    """One cycle for the Windows servers {table: windows_updates}. Returns servers scanned."""
    if not windows:
        return 0
    err = ""
    try:
        refresh(db, http, now)
    except (httpx.HTTPError, ValueError, KeyError) as e:
        db.rollback()
        err = f"Microsoft (MSRC): {e}"[:500]
        log.warning("MSRC update guide: %s", e)
        store.put(db, CHECKED_KEY, (now - timedelta(hours=REFRESH_HOURS - 1)).isoformat())   # try again in an hour
        db.commit()
    has_docs = db.scalar(select(MsrcDocument.id).limit(1)) is not None
    if not has_docs:                                   # nothing to match against yet
        if err:
            for t in windows:
                sc = db.get(VulnScan, t) or VulnScan(table_name=t)
                sc.ecosystem = f"MSRC:{server_key(windows[t]) or 'unknown'}"[:60]
                sc.status, sc.error, sc.scanned_at = "error", err, now
                db.add(sc)
            db.commit()
        return 0
    data = None
    n = 0
    version = data_version(db)
    for t, wu in windows.items():
        if not due(db, t, wu, version, now):
            continue
        data = data or merged(db)
        scan_server(db, t, wu, data, now)
        db.commit()
        n += 1
    return n
