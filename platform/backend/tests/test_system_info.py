"""system_info (load, CPU wait, memory breakdown, interfaces, failed units) reaches the live endpoint."""
import json
from datetime import datetime, timezone

from app.services import metrics as m


def test_live_snapshot_passes_system_info():
    sysinfo = {"kernel": "6.8.0", "load_avg": [1.5, 1.2, 0.9], "cpu_iowait": 3.2, "failed_units": ["nginx.service"],
               "net_interfaces": [{"name": "eth0", "ipv4": ["10.0.0.5"], "up": True}]}
    now = datetime.now(timezone.utc)
    row = {"ts": now, "cpu_percent": 10.0, "system_info": json.dumps(sysinfo)}
    assert m.live_snapshot([row])["system"] == sysinfo
    row["system_info"] = sysinfo                                  # psycopg2 may already return a dict
    assert m.live_snapshot([row])["system"] == sysinfo


def test_old_agents_without_system_info():
    snap = m.live_snapshot([{"ts": datetime.now(timezone.utc), "cpu_percent": 10.0}])
    assert snap["system"] is None
