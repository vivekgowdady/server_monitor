"""
Virtualization sources (Infrastructure → Virtual machines): Proxmox VE, VMware vCenter, Kubernetes.

  GET    /api/virtualization                    sources + hypervisor hosts + Kubernetes clusters
  POST   /api/virtualization/test               try the connection without saving      (admin)
  POST   /api/virtualization/sources            add a source (saved even if the first read fails) (admin)
  PUT    /api/virtualization/sources/{id}       change it (blank secret = keep)         (admin)
  DELETE /api/virtualization/sources/{id}       remove it                               (admin)
  POST   /api/virtualization/sources/{id}/sync  read it now                             (admin)

Hypervisor VMs also appear in GET /api/vms. Anyone with the inventory page sees
the results; only admins see or change sources' settings. Secrets are never returned.
"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.servers import servers_user
from app.core.access import require_page
from app.core.db import get_db
from app.models.user import User
from app.models.virtualization import KIND_LABELS, KINDS, SYNC_INTERVALS, VirtSource
from app.services import notify
from app.services import virtualization as svc

router = APIRouter(prefix="/virtualization", tags=["virtualization"], dependencies=[Depends(require_page("inventory"))])

# Which credential fields each type takes; the first is shown back to admins, the rest are secret.
CRED_FIELDS = {"proxmox": ("token_id", "secret"), "vmware": ("username", "password"), "kubernetes": ("", "token")}


def _iso(v):
    if v is None:
        return None
    return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()


class SourceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str
    url: str = Field(min_length=8, max_length=500)
    token_id: str = Field(default="", max_length=200)       # Proxmox: user@realm!tokenid
    username: str = Field(default="", max_length=200)       # vCenter
    secret: str = Field(default="", max_length=8000)        # Proxmox token secret / vCenter password / Kubernetes token
    ca_cert: str = Field(default="", max_length=20000)
    verify_tls: bool = True
    sync_secs: int = 300
    enabled: bool = True
    alerts_enabled: bool = True

    @field_validator("name", "url", "token_id", "username", "secret", "ca_cert")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        if v not in KINDS:
            raise ValueError(f"Type must be one of {', '.join(KINDS)}")
        return v

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        if not v.lower().startswith(("https://", "http://")):
            raise ValueError("URL must start with https://")
        return v.rstrip("/")

    @field_validator("sync_secs")
    @classmethod
    def _interval(cls, v: int) -> int:
        if v not in SYNC_INTERVALS:
            raise ValueError(f"Sync interval must be one of {', '.join(map(str, SYNC_INTERVALS))} seconds")
        return v

    def ident(self) -> str:
        return {"proxmox": self.token_id, "vmware": self.username}.get(self.kind, "")


def _creds(body: SourceIn, secret: str) -> dict:
    ident_key, secret_key = CRED_FIELDS[body.kind]
    out = {secret_key: secret}
    if ident_key:
        out[ident_key] = body.ident()
    return out


def _need_ident(body: SourceIn) -> None:
    if body.kind == "proxmox" and "!" not in body.token_id:
        raise HTTPException(422, "Token ID looks wrong: use user@realm!tokenid (e.g. monitor@pve!infrapulse).")
    if body.kind == "vmware" and not body.username:
        raise HTTPException(422, "Enter the vCenter user name.")


def _encrypt(cfg: dict) -> str:
    try:
        return notify.encrypt_config(cfg)
    except notify.ChannelConfigError as e:
        raise HTTPException(503, str(e).replace("channel secrets", "credentials"))


def _source_out(s: VirtSource, admin: bool) -> dict:
    snap = s.snapshot or {}
    out = {"id": s.id, "name": s.name, "kind": s.kind, "kind_label": KIND_LABELS.get(s.kind, s.kind), "url": s.url,
           "verify_tls": s.verify_tls, "has_ca_cert": bool(s.ca_cert), "sync_secs": s.sync_secs, "enabled": s.enabled,
           "alerts_enabled": s.alerts_enabled, "status": s.status, "last_sync_at": _iso(s.last_sync_at),
           "last_ok_at": _iso(s.last_ok_at), "last_sync_ms": s.last_sync_ms, "last_error": s.last_error or "",
           "version": snap.get("version") or "", "untested": True,
           "counts": {"hosts": len(snap.get("hosts") or snap.get("nodes") or []), "vms": len(snap.get("vms") or []),
                      "pods": ((snap.get("pods") or {}).get("total")) if s.kind == "kubernetes" else None}}
    if admin:
        out["ca_cert"] = s.ca_cert or ""
        ident_key, secret_key = CRED_FIELDS.get(s.kind, ("", "secret"))
        try:
            cfg = notify.decrypt_config(s.config_enc)
            out["ident"] = cfg.get(ident_key, "") if ident_key else ""
            out["secret_mask"] = notify.mask(cfg.get(secret_key, ""))
        except notify.ChannelConfigError as e:
            out["ident"], out["secret_mask"], out["config_error"] = "", "", str(e)
    return out


def _cluster_out(s: VirtSource) -> dict:
    snap = s.snapshot or {}
    deps = snap.get("deployments") or []
    return {"source_id": s.id, "name": s.name, "status": s.status, "version": snap.get("version") or "",
            "last_ok_at": _iso(s.last_ok_at), "metrics": bool(snap.get("metrics")), "nodes": snap.get("nodes") or [],
            "pods": snap.get("pods"), "unhealthy_pods": snap.get("unhealthy_pods") or [],
            "deployments_total": len(deps),
            "deployments_degraded": [d for d in deps if d.get("available", 0) < d.get("desired", 0)]}


@router.get("")
def overview(db: Session = Depends(get_db), user: User = Depends(servers_user)):
    sources = list(db.scalars(select(VirtSource).order_by(VirtSource.name)))
    hosts = [{**h, "source_id": s.id, "source": s.name, "kind": s.kind}
             for s in sources if s.enabled and s.kind != "kubernetes" for h in (s.snapshot or {}).get("hosts") or []]
    return {"sources": [_source_out(s, user.is_admin) for s in sources],
            "hosts": hosts,
            "clusters": [_cluster_out(s) for s in sources if s.enabled and s.kind == "kubernetes"],
            "can_manage": user.is_admin, "kinds": KIND_LABELS, "intervals": list(SYNC_INTERVALS)}


def _get(db: Session, sid: int) -> VirtSource:
    s = db.get(VirtSource, sid)
    if s is None:
        raise HTTPException(404, "Source not found")
    return s


@router.post("/test")
async def test(body: SourceIn, _: User = Depends(require_admin)):
    _need_ident(body)
    if not body.secret:
        raise HTTPException(422, "Enter the secret / password / token.")
    try:
        res = await run_in_threadpool(svc.collect, body.kind, body.url, _creds(body, body.secret), body.verify_tls, body.ca_cert)
    except svc.VirtError as e:
        raise HTTPException(422, str(e))
    snap = res["snapshot"]
    return {"ok": True, "version": snap.get("version") or "", "warnings": res["errors"],
            "hosts": len(snap.get("hosts") or snap.get("nodes") or []), "vms": len(snap.get("vms") or []),
            "pods": (snap.get("pods") or {}).get("total") if body.kind == "kubernetes" else None}


@router.post("/sources", status_code=201)
async def create(body: SourceIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    _need_ident(body)
    if not body.secret:
        raise HTTPException(422, "Enter the secret / password / token.")
    s = VirtSource(name=body.name, kind=body.kind, url=body.url, config_enc=_encrypt(_creds(body, body.secret)),
                   ca_cert=body.ca_cert, verify_tls=body.verify_tls, sync_secs=body.sync_secs, enabled=body.enabled,
                   alerts_enabled=body.alerts_enabled, created_at=datetime.now(timezone.utc), status="unknown", last_error="")
    try:
        with db.begin_nested():
            db.add(s)
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A source with that name already exists.")
    if s.enabled:
        await run_in_threadpool(svc.sync, db, s)
    return _source_out(s, True)


@router.put("/sources/{sid}")
async def update(sid: int, body: SourceIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    s = _get(db, sid)
    _need_ident(body)
    try:
        old = notify.decrypt_config(s.config_enc)
    except notify.ChannelConfigError:
        old = {}
    ident_key, secret_key = CRED_FIELDS[body.kind]
    same_login = s.kind == body.kind and (not ident_key or old.get(ident_key) == body.ident())
    secret = body.secret or (old.get(secret_key, "") if same_login else "")
    if not secret:
        raise HTTPException(422, "Enter the secret / password / token again (the type or user changed).")
    s.config_enc = _encrypt(_creds(body, secret))
    if s.kind != body.kind or s.url != body.url:           # another server: forget what the old one listed
        s.snapshot, s.status, s.last_ok_at, s.last_error = None, "unknown", None, ""
    s.name, s.kind, s.url, s.ca_cert, s.verify_tls = body.name, body.kind, body.url, body.ca_cert, body.verify_tls
    s.sync_secs, s.enabled, s.alerts_enabled = body.sync_secs, body.enabled, body.alerts_enabled
    s.last_sync_at = None                                  # re-read soon with the new settings
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A source with that name already exists.")
    return _source_out(s, True)


@router.delete("/sources/{sid}", status_code=204)
def remove(sid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    db.delete(_get(db, sid))


@router.post("/sources/{sid}/sync")
async def sync_now(sid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    s = _get(db, sid)
    await run_in_threadpool(svc.sync, db, s)
    return _source_out(s, True)
