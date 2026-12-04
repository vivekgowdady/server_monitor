"""
SNMP polling of network devices (Network → SNMP & discovery).

Each device is polled every interval_secs: system info, interfaces with traffic
rates (from counter deltas) and CPU. A sample row per poll feeds the charts.
SnmpRunner holds a Postgres advisory lock so one poller runs per deployment.
"""
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.network import SnmpDevice, SnmpSample
from app.services import notify
from app.services.nettools import Snmp, SnmpError, poll, rates

log = logging.getLogger("snmp")
RUNNER_LOCK_ID = 74210473
TICK_SECS = 15


def _aware(dt):
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


def community(d: SnmpDevice) -> str:
    return notify.decrypt_config(d.secret).get("community", "")


def client_for(d: SnmpDevice) -> Snmp:
    return Snmp(d.host, community(d), d.port or 161)


def collect(d: SnmpDevice, factory=None) -> dict:
    """Poll one device; returns {"ok": True, "data": …} or {"ok": False, "error": …}. Never raises."""
    factory = factory or client_for
    try:
        return {"ok": True, "data": poll(factory(d))}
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
    prev = d.snapshot if isinstance(d.snapshot, dict) else None
    last = _aware(d.last_ok_at)
    rates(data, prev, (now - last).total_seconds() if last and prev else 0)
    data["polled_at"] = now.isoformat()
    d.snapshot, d.status, d.last_error, d.last_ok_at = data, "ok", "", now
    d.sys_name, d.sys_descr = data["sys_name"][:255], data["sys_descr"]
    db.add(SnmpSample(device_id=d.id, ts=now, up=True, cpu_pct=data["cpu_pct"],
                      ifaces={str(i["index"]): [i["in_bps"], i["out_bps"]] for i in data["interfaces"]
                              if i["in_bps"] is not None or i["out_bps"] is not None}))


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
        results = list(pool.map(lambda d: collect(d, factory), devices))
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
                    lock_conn = self.engine.raw_connection()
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
