"""
Network → SNMP & discovery. Viewing needs the Network page; changes are admin-only.

  GET    /api/network/snmp                   devices with interface summary
  GET    /api/network/snmp/{id}?hours=24     one device: interfaces, CPU and traffic history
  POST   /api/network/snmp                   PUT / DELETE /api/network/snmp/{id}      (admin)
  POST   /api/network/snmp/test              try settings without saving              (admin)
  POST   /api/network/snmp/{id}/poll         poll now                                 (admin)
  GET    /api/network/lldp                   LLDP links between known SNMP devices
  GET    /api/network/netflow                NetFlow collector state and exporters seen in the last 24 h
  GET    /api/network/netflow/top?exporter=&minutes=15|60|1440   top talkers of one exporter
  POST   /api/network/traceroute             {host}: hops from the platform server    (not read-only roles)
  POST   /api/network/discover               {cidr, community?}: sweep a private /24  (admin)
  POST   /api/network/discover/add           add found hosts as ping-monitored devices (admin)
"""
import threading
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.access import require_actor, require_page
from app.core.db import get_db
from app.models.check import DEVICE_TYPES, EndpointCheck
from app.models.network import SNMP_INTERVALS, NetflowTalker, SnmpDevice, SnmpSample
from app.models.user import User
from app.services import netflow, nettools, notify, snmpmon, snmpv3
from app.services.checks import valid_ping_host

router = APIRouter(prefix="/network", tags=["network"], dependencies=[Depends(require_page("network"))])
_busy = threading.BoundedSemaphore(4)            # traceroutes / sweeps at once, across users


def _iso(v):
    return None if v is None else (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()


class DeviceIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(161, ge=1, le=65535)
    community: str = Field("", max_length=120)
    version: str = "2c"                                   # 2c | 3
    username: str = Field("", max_length=32)
    auth_proto: str = "none"
    auth_pass: str = Field("", max_length=128)
    priv_proto: str = "none"
    priv_pass: str = Field("", max_length=128)
    context: str = Field("", max_length=64)
    group_name: str = Field("", max_length=120)
    device_type: str = "other"
    interval_secs: int = 300
    enabled: bool = True
    alerts_enabled: bool = True
    watch_ifaces: list[int] = Field(default_factory=list, max_length=128)

    @field_validator("name", "host", "group_name", "username", "context")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("version")
    @classmethod
    def _version(cls, v: str) -> str:
        if v not in ("2c", "3"):
            raise ValueError("Version must be 2c or 3")
        return v

    @field_validator("auth_proto")
    @classmethod
    def _auth(cls, v: str) -> str:
        if v not in snmpv3.AUTH_PROTOCOLS:
            raise ValueError(f"Auth must be one of {', '.join(snmpv3.AUTH_PROTOCOLS)}")
        return v

    @field_validator("priv_proto")
    @classmethod
    def _priv(cls, v: str) -> str:
        if v not in snmpv3.PRIV_PROTOCOLS:
            raise ValueError(f"Privacy must be one of {', '.join(snmpv3.PRIV_PROTOCOLS)}")
        return v

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        if not valid_ping_host(v):
            raise ValueError("Enter a host name or IP address")
        return v

    @field_validator("device_type")
    @classmethod
    def _type(cls, v: str) -> str:
        if v not in DEVICE_TYPES:
            raise ValueError(f"Type must be one of {', '.join(DEVICE_TYPES)}")
        return v

    @field_validator("interval_secs")
    @classmethod
    def _interval(cls, v: int) -> int:
        if v not in SNMP_INTERVALS:
            raise ValueError(f"Interval must be one of {SNMP_INTERVALS}")
        return v


def _summary(d: SnmpDevice) -> dict:
    snap = d.snapshot if isinstance(d.snapshot, dict) else {}
    ifs = snap.get("interfaces") or []
    watched = set(d.watch_ifaces or [])
    busiest = max((i.get("util_pct") or 0 for i in ifs), default=None) if ifs else None
    v3 = d.snmp_v3 if isinstance(d.snmp_v3, dict) else {}
    return {"id": d.id, "name": d.name, "host": d.host, "port": d.port, "group_name": d.group_name, "device_type": d.device_type,
            "version": d.snmp_version or "2c", "username": v3.get("username", ""), "auth_proto": v3.get("auth_proto", "none"),
            "priv_proto": v3.get("priv_proto", "none"), "context": v3.get("context", ""),
            "lldp_neighbors": len(d.lldp_neighbors or []), "lldp_at": _iso(d.lldp_at),
            "interval_secs": d.interval_secs, "enabled": d.enabled, "alerts_enabled": d.alerts_enabled,
            "status": "paused" if not d.enabled else d.status, "sys_name": d.sys_name, "sys_descr": d.sys_descr,
            "last_poll_at": _iso(d.last_poll_at), "last_ok_at": _iso(d.last_ok_at), "last_error": d.last_error,
            "uptime_secs": snap.get("uptime_secs"), "cpu_pct": snap.get("cpu_pct"), "location": snap.get("location") or "",
            "interfaces": len(ifs), "if_up": sum(1 for i in ifs if i.get("oper") == "up"),
            "watched": sorted(watched), "watched_down": sum(1 for i in ifs if i.get("index") in watched and i.get("oper") != "up"),
            "busiest_pct": busiest}


@router.get("/snmp")
def list_devices(db: Session = Depends(get_db)):
    return [_summary(d) for d in db.scalars(select(SnmpDevice).order_by(SnmpDevice.group_name, SnmpDevice.name))]


def _device(db: Session, did: int) -> SnmpDevice:
    d = db.get(SnmpDevice, did)
    if d is None:
        raise HTTPException(404, "Device not found")
    return d


@router.get("/snmp/{did}")
def device_detail(did: int, hours: int = Query(24, ge=1, le=168), db: Session = Depends(get_db)):
    d = _device(db, did)
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = db.scalars(select(SnmpSample).where(SnmpSample.device_id == d.id, SnmpSample.ts >= since).order_by(SnmpSample.ts))
    snap = d.snapshot if isinstance(d.snapshot, dict) else {}
    ifaces = [{k: v for k, v in i.items() if k not in ("in_oct", "out_oct", "bits64")} for i in snap.get("interfaces") or []]
    others = [x for x in db.scalars(select(SnmpDevice)) if x.id != d.id]
    index, names = snmpmon.neighbour_index(others), {f"snmp:{x.id}": x.name for x in others}
    lldp = [{**n, "known": names.get(snmpmon.match_neighbour(n, index) or "")} for n in (d.lldp_neighbors or []) if isinstance(n, dict)]
    return {**_summary(d), "ifaces": ifaces, "lldp": lldp,
            "samples": [{"ts": _iso(s.ts), "up": s.up, "cpu_pct": s.cpu_pct, "ifaces": s.ifaces or {}} for s in rows]}


def _v3_settings(body: DeviceIn) -> dict:
    return {"username": body.username, "auth_proto": body.auth_proto, "priv_proto": body.priv_proto, "context": body.context}


def _v3_secret(body: DeviceIn, old: SnmpDevice | None) -> dict:
    """v3 passphrases: a blank one keeps the saved one (same device, still v3, same protocol)."""
    prev = notify.decrypt_config(old.secret) if old is not None and old.snmp_version == "3" else {}
    pv3 = (old.snmp_v3 or {}) if old is not None and old.snmp_version == "3" else {}
    sec = {}
    if body.auth_proto != "none":
        sec["auth_pass"] = body.auth_pass or (prev.get("auth_pass", "") if pv3.get("auth_proto") == body.auth_proto else "")
    if body.priv_proto != "none":
        sec["priv_pass"] = body.priv_pass or (prev.get("priv_pass", "") if pv3.get("priv_proto") == body.priv_proto
                                              and pv3.get("auth_proto") == body.auth_proto else "")
    try:
        snmpmon.v3_user(_v3_settings(body), sec)
    except nettools.SnmpError as e:
        raise HTTPException(422, str(e))
    return sec


def _secret(body: DeviceIn, old: SnmpDevice | None) -> str:
    if body.version == "3":
        return notify.encrypt_config(_v3_secret(body, old))
    if body.community.strip():
        return notify.encrypt_config({"community": body.community.strip()})
    if old is None or (old.snmp_version or "2c") != "2c":
        raise HTTPException(422, "Enter the SNMP community string (read-only).")
    return old.secret


def _apply(d: SnmpDevice, body: DeviceIn) -> None:
    d.name, d.host, d.port, d.group_name, d.device_type = body.name, body.host, body.port, body.group_name, body.device_type
    d.interval_secs, d.enabled, d.alerts_enabled = body.interval_secs, body.enabled, body.alerts_enabled
    d.watch_ifaces = sorted(set(body.watch_ifaces))
    d.snmp_version = body.version
    d.snmp_v3 = _v3_settings(body) if body.version == "3" else None
    if not d.enabled:
        d.status = "paused"
    elif d.status == "paused":
        d.status = "unknown"


@router.post("/snmp", status_code=201)
def create_device(body: DeviceIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    d = SnmpDevice(secret=_secret(body, None), status="unknown", sys_name="", sys_descr="", last_error="",
                   created_at=datetime.now(timezone.utc))
    _apply(d, body)
    try:
        with db.begin_nested():
            db.add(d)
    except IntegrityError:
        raise HTTPException(409, "A device with that name already exists.")
    return _summary(d)


@router.put("/snmp/{did}")
def update_device(did: int, body: DeviceIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    d = _device(db, did)
    d.secret = _secret(body, d)
    _apply(d, body)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A device with that name already exists.")
    return _summary(d)


@router.delete("/snmp/{did}", status_code=204)
def delete_device(did: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    d = _device(db, did)
    db.query(SnmpSample).filter(SnmpSample.device_id == d.id).delete()
    db.delete(d)


@router.post("/snmp/test")
def test_device(body: DeviceIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """Try the settings; blank secrets fall back to the saved ones of an existing device of the same name."""
    old = db.scalar(select(SnmpDevice).where(SnmpDevice.name == body.name))
    try:
        if body.version == "3":
            client = nettools.Snmp(body.host, "", body.port, v3=snmpmon.v3_user(_v3_settings(body), _v3_secret(body, old)))
        elif body.community.strip():
            client = nettools.Snmp(body.host, body.community.strip(), body.port)
        elif old is None or (old.snmp_version or "2c") != "2c":
            return {"ok": False, "error": "Enter the community string."}
        else:
            client = nettools.Snmp(body.host, snmpmon.community(old), body.port)
        data = nettools.poll(client)
    except HTTPException as e:
        return {"ok": False, "error": e.detail}
    except nettools.SnmpError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "sys_name": data["sys_name"], "sys_descr": data["sys_descr"], "interfaces": len(data["interfaces"]),
            "cpu_pct": data["cpu_pct"]}


@router.post("/snmp/{did}/poll")
def poll_now(did: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    d = _device(db, did)
    snmpmon.apply(db, d, snmpmon.collect(d), datetime.now(timezone.utc))
    db.flush()
    return _summary(d)


# ── LLDP and NetFlow ──

@router.get("/lldp")
def lldp_links(db: Session = Depends(get_db)):
    """Links between SNMP devices learned from their LLDP neighbour tables."""
    devices = list(db.scalars(select(SnmpDevice)))
    by_id = {f"snmp:{d.id}": d for d in devices}
    out = []
    for lk in snmpmon.lldp_links(devices):
        a, b = by_id[lk["a"]], by_id.get(lk["b"])
        out.append({"a_id": a.id, "a_name": a.name, "a_port": lk["a_port"], "b_id": b.id if b else None,
                    "b_name": b.name if b else lk["b_name"], "b_port": lk["b_port"]})
    return out


@router.get("/netflow")
def netflow_state(db: Session = Depends(get_db)):
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    rows = db.execute(select(NetflowTalker.exporter, func.max(NetflowTalker.ts), func.sum(NetflowTalker.bytes))
                      .where(NetflowTalker.ts >= since).group_by(NetflowTalker.exporter)).all()
    names = {d.host: d.name for d in db.scalars(select(SnmpDevice))}
    return {"enabled": netflow.enabled(), "port": netflow.port(),
            "exporters": sorted(({"exporter": e, "name": names.get(e, ""), "last_at": _iso(ts), "bytes_24h": int(b or 0)} for e, ts, b in rows),
                                key=lambda x: -x["bytes_24h"])}


@router.get("/netflow/top")
def netflow_top(exporter: str = Query(..., max_length=45), minutes: int = Query(60), db: Session = Depends(get_db)):
    if minutes not in (15, 60, 1440):
        raise HTTPException(422, "Period must be 15, 60 or 1440 minutes")
    return netflow.top_talkers(db, exporter, minutes)


# ── traceroute and discovery ──

class TraceIn(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    max_hops: int = Field(30, ge=1, le=40)


def _tools_on():
    if not nettools.enabled():
        raise HTTPException(403, "Traceroute and discovery are turned off on this server (PLATFORM_NETTOOLS=0).")
    if not _busy.acquire(blocking=False):
        raise HTTPException(429, "Other traceroutes or scans are running. Try again in a minute.")


@router.post("/traceroute")
def traceroute(body: TraceIn, _: User = Depends(require_actor)):
    _tools_on()
    try:
        return nettools.traceroute(body.host.strip(), body.max_hops)
    except ValueError as e:
        raise HTTPException(422, str(e))
    finally:
        _busy.release()


class DiscoverIn(BaseModel):
    cidr: str = Field(min_length=7, max_length=43)
    community: str = Field("", max_length=120)


@router.post("/discover")
def discover(body: DiscoverIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    _tools_on()
    try:
        found = nettools.discover(body.cidr, body.community.strip())
    except ValueError as e:
        raise HTTPException(422, str(e))
    finally:
        _busy.release()
    known_checks = {c.target.strip() for c in db.scalars(select(EndpointCheck).where(EndpointCheck.kind == "ping"))}
    known_snmp = {d.host for d in db.scalars(select(SnmpDevice))}
    for f in found:
        f["monitored"] = f["ip"] in known_checks or (f["hostname"] and f["hostname"] in known_checks)
        f["snmp"] = f["ip"] in known_snmp
    return {"cidr": body.cidr, "found": found}


class AddItem(BaseModel):
    ip: str
    name: str = Field(min_length=1, max_length=120)
    device_type: str = "other"
    group_name: str = Field("", max_length=120)


class AddIn(BaseModel):
    devices: list[AddItem] = Field(max_length=256)


@router.post("/discover/add")
def add_found(body: AddIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """Add found hosts as ping-monitored devices (Network → Network devices)."""
    names = {n for (n,) in db.execute(select(EndpointCheck.name))}
    added, skipped = [], []
    for it in body.devices:
        name = it.name.strip()
        if not valid_ping_host(it.ip) or it.device_type not in DEVICE_TYPES or name in names:
            skipped.append(name)
            continue
        db.add(EndpointCheck(name=name, kind="ping", target=it.ip, group_name=it.group_name.strip(), interval_secs=60,
                             timeout_secs=2, fail_threshold=3, expected_status="", keyword="", verify_tls=True, cert_warn_days=14,
                             enabled=True, alerts_enabled=True, category="device", device_type=it.device_type, status="pending",
                             last_message="", consecutive_failures=0, created_at=datetime.now(timezone.utc)))
        names.add(name)
        added.append(name)
    return {"added": added, "skipped": skipped}
