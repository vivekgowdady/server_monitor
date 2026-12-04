"""
Hardware inventory, virtual machines and security (from the agents' inventory snapshots).

  GET /api/inventory     every server: maker, model, serial, CPU, memory, disks, OS, virtualization
  GET /api/vms           virtual machines: agent-detected VMs + EC2 instances from Cloud resources
  GET /api/security      per-server findings and score; for admins also platform findings
                         (accounts without two-factor sign-in, certificates expiring)

Same access rules as Servers.
"""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.servers import allowed_tables, raw_cursor, servers_user
from app.core.access import require_page
from app.core.db import get_db
from app.models.check import EndpointCheck
from app.models.cloud import CloudAccount, CloudResource
from app.models.user import User
from app.services import inventory as inv_svc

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
    return {"vms": out, "summary": {"total": len(out), "running": sum(1 for v in out if v["state"] == "running"),
                                    "agent": sum(1 for v in out if v["source"] == "agent"),
                                    "aws": sum(1 for v in out if v["source"] == "aws"),
                                    "platforms": sorted({v["platform"].split(" · ")[0] for v in out})}}


@router.get("/security", dependencies=[Depends(require_page("security"))])
def security(db: Session = Depends(get_db), user: User = Depends(servers_user)):
    servers = []
    for s in inv_svc.fleet(_cur(db), allowed_tables(db, user)):
        fs = inv_svc.findings(s["inventory"])
        sec = (s["inventory"] or {}).get("security") or {}
        servers.append({**{k: s[k] for k in ("table_name", "system_name", "location", "status", "collected_at")},
                        "reported": s["inventory"] is not None, "findings": fs, "score": inv_svc.score(fs) if s["inventory"] else None,
                        "firewall": sec.get("firewall"), "ssh": sec.get("ssh"), "antivirus": sec.get("antivirus"),
                        "pending_updates": sec.get("pending_updates"), "reboot_required": sec.get("reboot_required"),
                        "failed_ssh_24h": sec.get("failed_ssh_24h"),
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
        "open_risky": sum(1 for s in servers for p in s["open_ports"] if p.get("risky"))}}
