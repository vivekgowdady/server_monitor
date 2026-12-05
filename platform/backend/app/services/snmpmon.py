"""
SNMP polling of network devices (Network → SNMP & discovery).

Each device is polled every interval_secs (SNMP v2c or v3): system info, interfaces with
traffic rates (from counter deltas) and CPU. A sample row per poll feeds the charts.
The LLDP neighbour table is walked every few polls (LLDP_EVERY) and kept on the device;
lldp_links() matches neighbours to other known devices for the Topology map.
SnmpRunner holds a Postgres advisory lock so one poller runs per deployment.
"""
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import lock_connection
from app.models.network import SnmpDevice, SnmpSample
from app.services import notify
from app.services.nettools import Snmp, SnmpError, lldp, poll, rates
from app.services.snmpv3 import V3User

log = logging.getLogger("snmp")
RUNNER_LOCK_ID = 74210473
TICK_SECS = 15
LLDP_EVERY = 3                                   # walk LLDP every 3rd poll (and at most every 5 minutes)


def _aware(dt):
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


def community(d: SnmpDevice) -> str:
    return notify.decrypt_config(d.secret).get("community", "")


def v3_user(settings: dict | None, secret: dict) -> V3User:
    s = settings or {}
    return V3User(username=str(s.get("username") or ""), auth_proto=s.get("auth_proto") or "none", auth_pass=secret.get("auth_pass", ""),
                  priv_proto=s.get("priv_proto") or "none", priv_pass=secret.get("priv_pass", ""), context=str(s.get("context") or ""))


def client_for(d: SnmpDevice) -> Snmp:
    if d.snmp_version == "3":
        return Snmp(d.host, "", d.port or 161, v3=v3_user(d.snmp_v3, notify.decrypt_config(d.secret)))
    return Snmp(d.host, community(d), d.port or 161)


def lldp_due(d: SnmpDevice, now: datetime) -> bool:
    last = _aware(d.lldp_at)
    return last is None or now - last >= timedelta(seconds=max(LLDP_EVERY * (d.interval_secs or 300), 300) - 30)


def collect(d: SnmpDevice, factory=None, now: datetime | None = None) -> dict:
    """Poll one device; returns {"ok": True, "data": …} or {"ok": False, "error": …}. Never raises.
    When the LLDP table is due, data["lldp"] holds the neighbours (None if the walk failed)."""
    factory = factory or client_for
    try:
        client = factory(d)
        data = poll(client)
        if lldp_due(d, now or datetime.now(timezone.utc)):
            try:
                data["lldp"] = lldp(client)
            except SnmpError:
                data["lldp"] = None
        return {"ok": True, "data": data}
    except (SnmpError, notify.ChannelConfigError) as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # a bad reply must not stop the poller
        log.exception("SNMP poll of %s failed", d.name)
        return {"ok": False, "error": f"Poll error: {e.__class__.__name__}"}


def apply(db: Session, d: SnmpDevice, res: dict, now: datetime) -> None:
    d.last_poll_at = now
    if not res["ok"]:
        d.status, d.last_error = "down", res["error"][:500]
        db.add(SnmpSample(device_id=d.id, ts=now, up=False, cpu_pct=None, ifaces=None))
        return
    data = res["data"]
    if "lldp" in data:
        nb = data.pop("lldp")
        if nb is not None:
            d.lldp_neighbors, d.lldp_at = nb, now
    prev = d.snapshot if isinstance(d.snapshot, dict) else None
    last = _aware(d.last_ok_at)
    rates(data, prev, (now - last).total_seconds() if last and prev else 0)
    data["polled_at"] = now.isoformat()
    d.snapshot, d.status, d.last_error, d.last_ok_at = data, "ok", "", now
    d.sys_name, d.sys_descr = data["sys_name"][:255], data["sys_descr"]
    db.add(SnmpSample(device_id=d.id, ts=now, up=True, cpu_pct=data["cpu_pct"],
                      ifaces={str(i["index"]): [i["in_bps"], i["out_bps"]] for i in data["interfaces"]
                              if i["in_bps"] is not None or i["out_bps"] is not None}))


def _norm(v) -> str:
    return str(v or "").strip().lower().rstrip(".")


def neighbour_index(devices: list[SnmpDevice], known: dict[str, str] | None = None) -> dict[str, str]:
    """{host, system name (with and without the domain), device name: "snmp:<id>"}, then the `known` {name or ip: id}."""
    index: dict[str, str] = {}
    for d in devices:
        for k in (d.host, d.sys_name, d.name, (d.sys_name or "").split(".")[0]):
            if _norm(k):
                index.setdefault(_norm(k), f"snmp:{d.id}")
    for k, v in (known or {}).items():
        if _norm(k):
            index.setdefault(_norm(k), v)
    return index


def match_neighbour(n: dict, index: dict[str, str]) -> str | None:
    """The id of the device an LLDP neighbour is: by system name, management IP or chassis ID."""
    name = _norm(n.get("sys_name"))
    return next((index[k] for k in (name, name.split(".")[0], _norm(n.get("mgmt_ip")), _norm(n.get("chassis_id")))
                 if k and k in index), None)


def lldp_links(devices: list[SnmpDevice], known: dict[str, str] | None = None) -> list[dict]:
    """Device-to-device links from the stored LLDP tables (see neighbour_index / match_neighbour).
    → [{a, a_port, b, b_port, b_name}] with a = "snmp:<id>", b = "snmp:<id>" or a known id; each pair once."""
    index = neighbour_index(devices, known)
    out, seen = [], set()
    for d in devices:
        me = f"snmp:{d.id}"
        for n in d.lldp_neighbors or []:
            if not isinstance(n, dict):
                continue
            peer = match_neighbour(n, index)
            if peer is None or peer == me:
                continue
            pair = (min(me, peer), max(me, peer))                 # both ends usually see each other: one link per pair
            if pair in seen:
                continue
            seen.add(pair)
            out.append({"a": me, "a_port": str(n.get("local_port") or ""), "b": peer,
                        "b_port": str(n.get("port_desc") or n.get("port_id") or ""), "b_name": n.get("sys_name") or ""})
    return out


def due(db: Session, now: datetime) -> list[SnmpDevice]:
    out = []
    for d in db.scalars(select(SnmpDevice).where(SnmpDevice.enabled.is_(True))):
        last = _aware(d.last_poll_at)
        if last is None or now - last >= timedelta(seconds=d.interval_secs or 300):
            out.append(d)
    return out


def tick(session_factory, pool: ThreadPoolExecutor, factory=None) -> int:
    with session_factory() as db:
        now = datetime.now(timezone.utc)
        devices = due(db, now)
        if not devices:
            return 0
        db.commit()        # release the connection while devices are polled (objects stay loaded)
        results = list(pool.map(lambda d: collect(d, factory, now), devices))
        now = datetime.now(timezone.utc)
        for d, res in zip(devices, results):
            apply(db, d, res, now)
        db.commit()
        return len(devices)


class SnmpRunner(threading.Thread):
    """Background loop; holds a Postgres advisory lock so only one runs."""

    def __init__(self, engine, session_factory):
        super().__init__(name="snmp", daemon=True)
        self.engine, self.session_factory = engine, session_factory
        self.stop_event = threading.Event()

    def run(self):
        lock_conn = None
        pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="snmp")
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
                    log.info("SNMP polling started")
                tick(self.session_factory, pool)
            except Exception:
                log.exception("SNMP cycle failed")
                if lock_conn is not None:
                    try:
                        lock_conn.close()
                    except Exception:
                        pass
                    lock_conn = None
            self.stop_event.wait(TICK_SECS)
        pool.shutdown(wait=False)
        if lock_conn is not None:
            lock_conn.close()
