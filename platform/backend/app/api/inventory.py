"""
Hardware inventory, virtual machines and security (from the agents' inventory snapshots).

  GET /api/inventory     every server: maker, model, serial, CPU, memory, disks, OS, virtualization
  GET /api/vms           virtual machines: agent-detected VMs + EC2 instances from Cloud resources
                         + Proxmox / vCenter VMs from Virtualization sources
  GET /api/security      per-server findings and score; for admins also platform findings
                         (accounts without two-factor sign-in, certificates expiring)
  GET  /api/security/servers/{table}/vulns        CVEs matched in its installed packages (Linux, OSV.dev)
                                                  or its Windows build and updates (Microsoft, MSRC)
  GET  /api/security/servers/{table}/files        changes to its watched files
  POST /api/security/servers/{table}/files/ack    acknowledge changes ({ids} or all)
  POST /api/security/servers/{table}/files/rebaseline   (admin) next snapshot becomes the baseline

Same access rules as Servers.
"""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.servers import allowed_tables, raw_cursor, servers_user
from app.core.access import require_actor, require_page
from app.core.db import get_db
from app.models.check import EndpointCheck
from app.models.cloud import CloudAccount, CloudResource
from app.models.security import FimEvent, FimState, VulnAdvisory, VulnFinding, VulnScan
from app.models.user import User
from app.services import audit, msrc, secscan
from app.services import inventory as inv_svc
from app.services import virtualization as virt_svc

router = APIRouter(tags=["inventory"])


def _cur(db: Session):
    return raw_cursor(db) if db.bind.dialect.name == "postgresql" else None


@router.get("/inventory", dependencies=[Depends(require_page("inventory"))])
def inventory(db: Session = Depends(get_db), user: User = Depends(servers_user)):
    servers = inv_svc.fleet(_cur(db), allowed_tables(db, user))
    have = [s for s in servers if s["inventory"]]
    return {"servers": servers, "summary": {
        "servers": len(servers), "reported": len(have),
        "cores": sum((s["inventory"].get("cpu") or {}).get("cores") or 0 for s in have),
        "memory_gb": round(sum((s["inventory"].get("memory") or {}).get("total_gb") or 0 for s in have), 1),
        "disk_tb": round(sum(d.get("size_gb") or 0 for s in have for d in s["inventory"].get("disks") or []) / 1000, 2),
        "virtual": sum(1 for s in have if ((s["inventory"].get("system") or {}).get("virtualization") or "none") != "none"),
    }}


@router.get("/vms", dependencies=[Depends(require_page("inventory"))])
def vms(db: Session = Depends(get_db), user: User = Depends(servers_user)):
    out = []
    for s in inv_svc.fleet(_cur(db), allowed_tables(db, user)):
        sysinfo = (s["inventory"] or {}).get("system") or {}
        virt = sysinfo.get("virtualization")
        if not virt or virt == "none":
            continue
        cpu, mem = (s["inventory"].get("cpu") or {}), (s["inventory"].get("memory") or {})
        out.append({"source": "agent", "id": s["table_name"], "name": s["system_name"], "location": s["location"],
                    "platform": virt, "state": "running" if s["status"] == "online" else "offline (agent)",
                    "health": "ok" if s["status"] == "online" else "unknown",
                    "vcpus": cpu.get("threads"), "memory_gb": mem.get("total_gb"),
                    "os": (s["inventory"].get("os") or {}).get("name"), "link": f"/servers/{s['table_name']}"})
    accounts = {a.id: a.name for a in db.scalars(select(CloudAccount))}
    for r in db.scalars(select(CloudResource).where(CloudResource.kind == "ec2").order_by(CloudResource.name)):
        out.append({"source": "aws", "id": r.resource_id, "name": r.name, "location": f"{accounts.get(r.account_id, '')} · {r.region}",
                    "platform": f"AWS EC2 · {r.type}", "state": r.state, "health": r.health, "vcpus": None, "memory_gb": None,
                    "os": (r.details or {}).get("platform"), "cpu_percent": r.cpu_percent, "link": "/cloud"})
    out += virt_svc.vm_rows(db)
    return {"vms": out, "summary": {"total": len(out), "running": sum(1 for v in out if v["state"] == "running"),
                                    "agent": sum(1 for v in out if v["source"] == "agent"),
                                    "aws": sum(1 for v in out if v["source"] == "aws"),
                                    "hypervisor": sum(1 for v in out if v["source"] in ("proxmox", "vmware")),
                                    "platforms": sorted({v["platform"].split(" · ")[0] for v in out})}}


@router.get("/security", dependencies=[Depends(require_page("security"))])
def security(db: Session = Depends(get_db), user: User = Depends(servers_user)):
    servers = []
    vulns = _vuln_counts(db)
    fim = _fim_counts(db)
    scans = {s.table_name: s for s in db.scalars(select(VulnScan))}
    for s in inv_svc.fleet(_cur(db), allowed_tables(db, user)):
        t = s["table_name"]
        fs = inv_svc.findings(s["inventory"], vulns.get(t), fim.get(t))
        sec = (s["inventory"] or {}).get("security") or {}
        sc = scans.get(t)
        pk = (s["inventory"] or {}).get("packages") or {}
        wu = (s["inventory"] or {}).get("windows_updates") or {}
        if not isinstance(wu, dict) or not wu.get("build"):
            wu = {}
        servers.append({**{k: s[k] for k in ("table_name", "system_name", "location", "status", "collected_at")},
                        "reported": s["inventory"] is not None, "findings": fs, "score": inv_svc.score(fs) if s["inventory"] else None,
                        "firewall": sec.get("firewall"), "ssh": sec.get("ssh"), "antivirus": sec.get("antivirus"),
                        "pending_updates": sec.get("pending_updates"), "reboot_required": sec.get("reboot_required"),
                        "failed_ssh_24h": sec.get("failed_ssh_24h"),
                        "security_updates": sec.get("security_updates"),
                        "vulns": {**{k: 0 for k in secscan.SEVERITY_ORDER}, **vulns.get(t, {}),
                                  "ecosystem": pk.get("ecosystem") or (msrc.server_key(wu) or wu.get("product") if wu else None),
                                  "packages": len(pk.get("list") or []) if not wu else len(wu.get("hotfixes") or []),
                                  "source": "msrc" if wu else "osv" if pk.get("ecosystem") else None,
                                  "build": wu.get("build") if wu else None,
                                  "scanned_at": sc.scanned_at.isoformat() if sc and sc.scanned_at else None,
                                  "status": sc.status if sc else None, "error": sc.error if sc else ""},
                        "files": {"high": 0, "medium": 0, **fim.get(t, {})},
                        "open_ports": inv_svc.exposed(sec)})
    platform = []
    if user.is_admin:
        for u in db.scalars(select(User).where(User.is_active.is_(True))):
            if not getattr(u, "totp_enabled", False):
                platform.append({"severity": "high" if u.is_admin else "low",
                                 "title": f"{'Admin' if u.is_admin else 'User'} '{u.username}' signs in without two-factor",
                                 "detail": "Turn on two-factor sign-in for this account (Users page)."})
        soon = datetime.now(timezone.utc) + timedelta(days=14)
        for c in db.scalars(select(EndpointCheck).where(EndpointCheck.enabled.is_(True), EndpointCheck.cert_expires_at.is_not(None))):
            exp = c.cert_expires_at if c.cert_expires_at.tzinfo else c.cert_expires_at.replace(tzinfo=timezone.utc)
            if exp <= soon:
                platform.append({"severity": "high" if exp <= datetime.now(timezone.utc) + timedelta(days=3) else "medium",
                                 "title": f"Certificate for {c.name} expires {exp:%d %b %Y}", "detail": c.target})
        platform.sort(key=lambda f: inv_svc.SEVERITY_ORDER[f["severity"]])
    all_f = [f for s in servers for f in s["findings"]] + platform
    reported = [s for s in servers if s["reported"]]
    return {"servers": servers, "platform": platform, "summary": {
        "high": sum(1 for f in all_f if f["severity"] == "high"), "medium": sum(1 for f in all_f if f["severity"] == "medium"),
        "low": sum(1 for f in all_f if f["severity"] == "low"),
        "score": round(sum(s["score"] for s in reported) / len(reported)) if reported else None,
        "reported": len(reported), "servers": len(servers),
        "open_risky": sum(1 for s in servers for p in s["open_ports"] if p.get("risky")),
        "vulns_critical": sum(s["vulns"]["critical"] for s in servers), "vulns_high": sum(s["vulns"]["high"] for s in servers),
        "file_changes": sum(s["files"]["high"] + s["files"]["medium"] for s in servers),
        "vuln_scan_enabled": secscan.enabled(db)}}


def _vuln_counts(db: Session) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    q = (select(VulnFinding.table_name, VulnAdvisory.severity, func.count(func.distinct(VulnFinding.vuln_id)))
         .join(VulnAdvisory, VulnAdvisory.id == VulnFinding.vuln_id, isouter=True)
         .group_by(VulnFinding.table_name, VulnAdvisory.severity))
    for t, sev, n in db.execute(q):
        out.setdefault(t, {})[sev or "unknown"] = out.get(t, {}).get(sev or "unknown", 0) + n
    return out


def _fim_counts(db: Session) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    q = (select(FimEvent.table_name, FimEvent.severity, func.count()).where(FimEvent.acknowledged_at.is_(None))
         .group_by(FimEvent.table_name, FimEvent.severity))
    for t, sev, n in db.execute(q):
        out.setdefault(t, {})[sev] = n
    return out


def _check_table(db: Session, user: User, table: str) -> None:
    allowed = allowed_tables(db, user)
    if allowed is not None and table not in allowed:
        raise HTTPException(404, "Server not found.")


def _iso(v):
    if v is None:
        return None
    return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()


@router.get("/security/servers/{table}/vulns", dependencies=[Depends(require_page("security"))])
def server_vulns(table: str, severity: str = Query("", pattern="^(|critical|high|medium|low|unknown)$"),
                 db: Session = Depends(get_db), user: User = Depends(servers_user)):
    _check_table(db, user, table)
    rows = db.execute(select(VulnFinding, VulnAdvisory).join(VulnAdvisory, VulnAdvisory.id == VulnFinding.vuln_id, isouter=True)
                      .where(VulnFinding.table_name == table)).all()
    out = []
    for f, a in rows:
        sev = a.severity if a else "unknown"
        if severity and sev != severity:
            continue
        out.append({"id": f.vuln_id, "package": f.package, "version": f.version, "fixed_version": f.fixed_version,
                    "severity": sev, "score": a.score if a else None, "cves": (a.cves if a else []) or [],
                    "summary": a.summary if a else "", "first_seen": _iso(f.first_seen), "source": f.source or "osv",
                    "url": (f"https://msrc.microsoft.com/update-guide/vulnerability/{f.vuln_id.removeprefix('MSRC-')}"
                            if f.source == "msrc" else f"https://osv.dev/vulnerability/{f.vuln_id}")})
    out.sort(key=lambda v: (secscan.SEVERITY_ORDER.get(v["severity"], 9), -(v["score"] or 0), v["package"]))
    sc = db.get(VulnScan, table)
    return {"vulns": out, "scan": {"scanned_at": _iso(sc.scanned_at) if sc else None, "status": sc.status if sc else None,
                                   "error": sc.error if sc else "", "packages": sc.package_count if sc else 0,
                                   "ecosystem": sc.ecosystem if sc else ""},
            "enabled": secscan.enabled(db)}


@router.get("/security/servers/{table}/files", dependencies=[Depends(require_page("security"))])
def server_files(table: str, days: int = Query(30, ge=1, le=365), all: bool = False,
                 db: Session = Depends(get_db), user: User = Depends(servers_user)):
    _check_table(db, user, table)
    since = datetime.now(timezone.utc) - timedelta(days=days)
    q = select(FimEvent).where(FimEvent.table_name == table)
    if not all:
        q = q.where((FimEvent.acknowledged_at.is_(None)) | (FimEvent.detected_at >= since))
    names = dict(db.execute(select(User.id, User.username)).all())
    st = db.get(FimState, table)
    return {"events": [{"id": e.id, "path": e.path, "change": e.change, "severity": e.severity, "detail": e.detail or {},
                        "detected_at": _iso(e.detected_at), "acknowledged_at": _iso(e.acknowledged_at),
                        "acknowledged_by": names.get(e.acknowledged_by) if e.acknowledged_by else None}
                       for e in db.scalars(q.order_by(FimEvent.detected_at.desc()).limit(500))],
            "baseline_at": _iso(st.baseline_at) if st else None, "last_snapshot_at": _iso(st.last_ts) if st else None,
            "watched": len(st.files or {}) if st else 0}


class AckIn(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=1000)
    all: bool = False
    note: str = Field(default="", max_length=300)


@router.post("/security/servers/{table}/files/ack", dependencies=[Depends(require_page("security"))])
def ack_files(table: str, body: AckIn, request: Request, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    _check_table(db, user, table)
    q = select(FimEvent).where(FimEvent.table_name == table, FimEvent.acknowledged_at.is_(None))
    if not body.all:
        if not body.ids:
            raise HTTPException(422, "Choose the changes to acknowledge.")
        q = q.where(FimEvent.id.in_(body.ids))
    now = datetime.now(timezone.utc)
    evs = db.scalars(q).all()
    for e in evs:
        e.acknowledged_at, e.acknowledged_by = now, user.id
    audit.log(db, request, "security.files_ack", target=f"server:{table}",
              detail={"count": len(evs), "paths": sorted({e.path for e in evs})[:20], "note": body.note})
    return {"acknowledged": len(evs)}


@router.post("/security/servers/{table}/files/rebaseline")
def rebaseline(table: str, request: Request, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    secscan.reset_baseline(db, table)
    audit.log(db, request, "security.files_rebaseline", target=f"server:{table}")
    return {"ok": True}
