"""Backups (heartbeats), ping checks for devices / VPN, inventory findings, topology, analytics."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.models.backup import BackupJob
from app.models.check import EndpointCheck
from app.models.incident import Incident
from app.services import checks as runner
from app.services import incident_engine as eng
from app.services import inventory as inv
from tests.conftest import HDR
from tests.test_auth import login

NOW = datetime.now(timezone.utc)


# ── backups ──

def test_backup_lifecycle_and_ping(client, db_session):
    login(client, "admin", "Admin@123")
    j = client.post("/api/backups", json={"name": "Nightly DB", "group_name": "HQ", "every_hours": 24, "grace_minutes": 30},
                    headers=HDR).json()
    assert j["state"] == "new" and "/api/ping/" in j["ping_url"]
    token = j["ping_url"].rsplit("/", 1)[1]
    client.cookies.clear()                                         # the job itself has no session
    assert client.get(f"/api/ping/{token}?status=start").json()["status"] == "start"
    assert client.post(f"/api/ping/{token}?size=1048576&msg=done").status_code == 200   # no X-Requested-With needed
    assert client.get("/api/ping/" + "x" * 32).status_code == 404
    assert client.get(f"/api/ping/{token}?status=maybe").status_code == 400

    login(client, "admin", "Admin@123")
    d = client.get("/api/backups").json()
    job = d["jobs"][0]
    assert job["state"] == "ok" and job["last_size_bytes"] == 1048576 and job["last_duration_secs"] is not None
    runs = client.get(f"/api/backups/{job['id']}/runs").json()
    assert [r["status"] for r in runs] == ["ok", "start"]

    client.get(f"/api/ping/{token}?status=fail&msg=disk%20full")
    assert client.get("/api/backups").json()["jobs"][0]["state"] == "failed"
    new = client.post(f"/api/backups/{job['id']}/token", headers=HDR).json()["ping_url"]
    assert client.get(f"/api/ping/{token}").status_code == 404 and client.get(new.split("/api", 1)[1].join(["/api", ""])).status_code == 200


def test_backup_viewer_cannot_see_ping_url(client, db_session):
    login(client, "admin", "Admin@123")
    client.post("/api/backups", json={"name": "Job"}, headers=HDR)
    login(client, "viewer", "Viewer@123")
    jobs = client.get("/api/backups").json()["jobs"]
    assert "ping_url" not in jobs[0]
    assert client.post("/api/backups", json={"name": "x"}, headers=HDR).status_code == 403


class Cur:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, *a):
        pass

    def fetchall(self):
        return self.rows


def _job(**kw):
    return {"id": 1, "name": "Nightly", "group_name": "", "enabled": True, "alerts_enabled": True, "every_hours": 24,
            "grace_minutes": 60, "created_at": NOW - timedelta(days=3), "last_ok_at": None, "last_ping_at": None,
            "last_status": "", "last_message": "", **kw}


def test_backup_incidents():
    rules = {"backup_missed": SimpleNamespace(), "backup_failed": SimpleNamespace()}
    c = {x.key: x for x in eng._collect_backups(Cur([_job()]), rules, set())}
    assert c["backup:1:missed"].active is True and "never reported" in c["backup:1:missed"].detail
    c = {x.key: x for x in eng._collect_backups(Cur([_job(last_ok_at=NOW - timedelta(hours=2), last_status="ok")]), rules, set())}
    assert c["backup:1:missed"].active is False and c["backup:1:failed"].active is False
    c = {x.key: x for x in eng._collect_backups(Cur([_job(last_status="fail", last_message="disk full")]), rules, set())}
    assert c["backup:1:failed"].active is True and c["backup:1:missed"].active is False   # one incident, not two
    c = {x.key: x for x in eng._collect_backups(Cur([_job(enabled=False)]), rules, set())}
    assert not any(x.active for x in c.values())


# ── ping checks (devices / VPN) ──

def test_parse_ping_outputs():
    linux = "4 packets transmitted, 3 received, 25% packet loss, time 3004ms\nrtt min/avg/max/mdev = 1.1/2.5/3.0/0.4 ms"
    win = "    Packets: Sent = 4, Received = 4, Lost = 0 (0% loss),\n    Minimum = 1ms, Maximum = 3ms, Average = 2ms"
    assert runner.parse_ping(linux) == (4, 3, 2.5)
    assert runner.parse_ping(win) == (4, 4, 2.0)
    assert not runner.valid_ping_host("-f") and not runner.valid_ping_host("a b") and runner.valid_ping_host("10.0.0.1")


def test_ping_localhost():
    p = runner.probe_ping("127.0.0.1", 2)
    assert p.ok and p.packet_loss == 0.0


def test_device_checks_by_category(client):
    login(client, "admin", "Admin@123")
    body = {"name": "Core switch", "kind": "ping", "target": "10.0.0.2", "interval_secs": 60, "timeout_secs": 2,
            "category": "device", "device_type": "switch", "group_name": "HQ"}
    assert client.post("/api/checks", json=body, headers=HDR).status_code == 201
    assert client.post("/api/checks", json={**body, "name": "bad", "target": "10.0.0.2:22"}, headers=HDR).status_code == 422
    assert client.post("/api/checks", json={**body, "name": "bad2", "device_type": "toaster"}, headers=HDR).status_code == 422
    assert client.post("/api/checks", json={**body, "name": "Tunnel A", "category": "vpn", "device_type": ""}, headers=HDR).status_code == 201
    dev = client.get("/api/checks?category=device").json()["checks"]
    assert [c["name"] for c in dev] == ["Core switch"] and dev[0]["device_type"] == "switch"
    assert [c["name"] for c in client.get("/api/checks?category=vpn").json()["checks"]] == ["Tunnel A"]
    assert client.get("/api/checks?category=endpoint").json()["checks"] == []


# ── inventory / security ──

def test_security_findings_and_score():
    snap = {"security": {"listening": [{"address": "0.0.0.0", "port": 5432, "process": "postgres", "all_interfaces": True, "risky": "PostgreSQL"},
                                       {"address": "::", "port": 5432, "process": "postgres", "all_interfaces": True, "risky": "PostgreSQL"},
                                       {"address": "127.0.0.1", "port": 6379, "all_interfaces": False, "risky": None}],
                         "firewall": {"tool": "ufw", "enabled": False},
                         "ssh": {"permit_root_login": "yes", "password_authentication": "yes"},
                         "failed_ssh_24h": 350, "pending_updates": 3, "reboot_required": True}}
    fs = inv.findings(snap)
    titles = [f["title"] for f in fs]
    assert titles[0].startswith("PostgreSQL open to every network") and "Firewall is off" in titles
    assert sum(t.startswith("PostgreSQL") for t in titles) == 1          # IPv4 + IPv6 listener = one finding
    assert "350 failed SSH logins in 24 hours" in titles and "Reboot required" in titles
    assert [f["severity"] for f in fs] == sorted((f["severity"] for f in fs), key=lambda s: inv.SEVERITY_ORDER[s])
    assert inv.score(fs) == 0 and inv.score([]) == 100 and inv.findings(None) == []


def test_security_platform_findings_admin_only(client, db_session):
    login(client, "admin", "Admin@123")
    p = client.get("/api/security").json()["platform"]
    assert any("Admin 'admin' signs in without two-factor" == f["title"] for f in p)
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/security").json()["platform"] == []


# ── topology / analytics ──

def test_topology_groups_by_site(client, db_session):
    with db_session() as s:
        s.add_all([EndpointCheck(name="Router", kind="ping", target="10.0.0.1", category="device", device_type="router",
                                 group_name="site1", status="up", last_message="4/4 replies", consecutive_failures=0),
                   EndpointCheck(name="VPN to site1", kind="ping", target="10.9.0.1", category="vpn", group_name="site1",
                                 status="down", last_message="No replies", consecutive_failures=3)])
        s.commit()
    login(client, "admin", "Admin@123")
    sites = {x["name"]: x for x in client.get("/api/topology").json()["sites"]}
    s1 = sites["site1"]
    assert {n["type"] for n in s1["nodes"]} == {"server", "router"}
    assert s1["uplink"] == "down" and s1["health"] == "warning"
    assert {n["type"] for n in sites["City Hospital"]["nodes"]} == {"dvr"}


def test_topology_graph_links_databases_and_sites(client, db_session):
    from app.api.insights import _server_nets
    from app.models.dbhealth import DbTarget
    with db_session() as s:
        s.add_all([DbTarget(name="orders", engine="postgresql", host="10.1.1.5", port=5432, username="m", server_table="machine_allowed_one", created_at=NOW),
                   DbTarget(name="cache", engine="redis", host="redis.example.com", port=6379, username="", group_name="Shared", created_at=NOW)])
        s.commit()
    login(client, "admin", "Admin@123")
    d = client.get("/api/topology").json()
    ids = {n["id"]: n for n in d["graph"]["nodes"]}
    pairs = {(e["source"], e["target"]) for e in d["graph"]["edges"]}
    db_ids = {n["name"]: n["id"] for n in d["graph"]["nodes"] if n["type"] == "database"}
    assert ("srv:machine_allowed_one", db_ids["orders"]) in pairs          # attached to the server it runs on
    assert ("site:Shared", db_ids["cache"]) in pairs and ("hub", "site:Shared") in pairs
    assert ("site:site1", "srv:machine_allowed_one") in pairs and ids["hub"]["type"] == "hub"
    srv = next(x for x in d["servers"] if x["table_name"] == "machine_allowed_one")
    assert srv["databases"] == ["orders"] and srv["site"] == "site1"
    # interfaces: real LAN kept with its netmask, virtual / link-local / loopback dropped, old agents assume /24
    nets = _server_nets([{"name": "eth0", "up": True, "ipv4": ["192.168.4.20"], "ipv4_cidr": ["192.168.4.20/22"]},
                         {"name": "docker0", "up": True, "ipv4": ["172.17.0.1"]},
                         {"name": "Wi-Fi", "up": True, "ipv4": ["10.0.0.7", "169.254.1.1"]},
                         {"name": "eth9", "up": False, "ipv4": ["10.9.9.9"]}])
    assert [(x["iface"], x["net"]) for x in nets] == [("eth0", "192.168.4.0/22"), ("Wi-Fi", "10.0.0.0/24")]


def test_analytics_incident_stats(client, db_session):
    with db_session() as s:
        for k in range(3):
            s.add(Incident(key=f"k{k}", rule="server_cpu", source="server", severity="high", status="resolved", title=f"High CPU on a{k}",
                           opened_at=NOW - timedelta(hours=5), last_seen_at=NOW, acknowledged_at=NOW - timedelta(hours=4),
                           resolved_at=NOW - timedelta(hours=3), server_table="machine_allowed_one"))
        s.commit()
    login(client, "admin", "Admin@123")
    a = client.get("/api/analytics?days=7").json()
    inc = a["incidents"]
    assert inc["total"] == 3 and inc["by_rule"][0] == {"rule": "server_cpu", "label": "High CPU", "count": 3}
    assert inc["mtta_minutes"] == 60.0 and inc["mttr_minutes"] == 120.0 and inc["auto_resolved"] == 3
    assert len(inc["per_day"]) == 7 and sum(d["count"] for d in inc["per_day"]) == 3
    assert client.get("/api/analytics?days=400").status_code == 422


# ── topology metrics (workspace phase 2) ──

def test_topology_metric_readers():
    from app.api.insights import check_metrics, db_metrics, server_metrics, snmp_metrics
    t0 = NOW - timedelta(seconds=60)
    rows = [{"ts": NOW, "cpu_percent": 42.5, "ram_percent": 71.0, "uptime_seconds": 3600, "net_bytes_recv": 1024 * 600, "net_bytes_sent": 1024 * 60,
             "disk_partitions": [{"mountpoint": "/", "percent": 55.0}, {"mountpoint": "/data", "percent": 91.2}]},
            {"ts": t0, "net_bytes_recv": 0, "net_bytes_sent": 0}]
    assert server_metrics(rows) == {"cpu": 42.5, "ram": 71.0, "disk": 91.2, "rx_kbs": 10.0, "tx_kbs": 1.0, "uptime_secs": 3600, "at": NOW.isoformat()}
    assert server_metrics([]) == {}
    assert "rx_kbs" not in server_metrics(rows[:1])                       # one row: no rate, and no made-up zero
    c = EndpointCheck(name="r", kind="ping", target="10.0.0.1", last_latency_ms=12.345, packet_loss=25.0, last_checked_at=NOW)
    assert check_metrics(c) == {"latency_ms": 12.3, "loss_pct": 25.0, "at": NOW.isoformat()}
    assert check_metrics(EndpointCheck(name="x", kind="ping", target="h")) == {}
    snmp = SimpleNamespace(snapshot={"cpu_pct": 7.0, "uptime_secs": 99, "polled_at": "t", "interfaces": [
        {"oper": "up", "in_bps": 8 * 1024 * 100, "out_bps": 8 * 1024 * 50, "util_pct": 12.0},
        {"oper": "down", "in_bps": None, "out_bps": None, "util_pct": None}]})
    assert snmp_metrics(snmp) == {"cpu": 7.0, "uptime_secs": 99, "rx_kbs": 100.0, "tx_kbs": 50.0, "util_pct": 12.0, "ports_up": 1, "ports": 2, "at": "t"}
    assert snmp_metrics(SimpleNamespace(snapshot=None)) == {}
    dbt = SimpleNamespace(snapshot={"connections": {"total": 12, "max": 100}, "rate": 3.5, "checked_at": "t"})
    assert db_metrics(dbt) == {"connections": 12, "max_connections": 100, "tps": 3.5, "at": "t"}


def test_topology_nodes_carry_metrics(client, db_session):
    with db_session() as s:
        s.add(EndpointCheck(name="Core switch", kind="ping", target="10.0.0.2", category="device", device_type="switch", group_name="site1",
                            status="up", last_message="4/4 replies", consecutive_failures=0, last_latency_ms=3.0, packet_loss=0.0, last_checked_at=NOW))
        s.commit()
    login(client, "admin", "Admin@123")
    g = client.get("/api/topology").json()["graph"]
    sw = next(n for n in g["nodes"] if n["name"] == "Core switch")
    assert sw["metrics"]["latency_ms"] == 3.0 and sw["metrics"]["loss_pct"] == 0.0
    assert next(e for e in g["edges"] if e["target"] == sw["id"])["metrics"]["latency_ms"] == 3.0
    assert all(isinstance(n["metrics"], dict) for n in g["nodes"]) and all(isinstance(e["metrics"], dict) for e in g["edges"])


class _FakeCursor:
    """Just enough of a psycopg2 dict cursor for _server_facts: records every statement it is given."""

    def __init__(self, columns):
        self.columns, self.sql, self._rows = columns, [], []

    def execute(self, q, params=None):
        s = q if isinstance(q, str) else _compose(q)
        self.sql.append(s)
        if "information_schema" in s:
            self._rows = [{"column_name": c} for c in self.columns]
        elif s.startswith("SELECT") and "ORDER BY ts DESC LIMIT 2" in s:
            self._rows = [{"ts": datetime(2026, 12, 5, 10, 0, 1, tzinfo=timezone.utc), "cpu_percent": 12.5, "ram_percent": 40.0}]
        else:
            self._rows = []

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


def test_server_facts_reads_only_needed_columns_and_caches(monkeypatch):
    """The map's per-server query names its columns (no SELECT * of the big JSON ones), skips columns an older
    table lacks, and a second request within FACTS_TTL doesn't query again."""
    from app.api import insights
    from app.services import inventory as inv_svc
    monkeypatch.setattr(inv_svc, "latest", lambda cur, table: (None, None))
    monkeypatch.setattr(insights, "_facts_cache", {})
    monkeypatch.setattr(insights, "_columns_cache", {})
    cur = _FakeCursor(["id", "ts", "cpu_percent", "ram_percent", "services_info", "top_processes"])   # no system_info etc.
    facts = insights._server_facts(cur, "machine_a")
    assert facts["metrics"]["cpu"] == 12.5 and facts["metrics"]["ram"] == 40.0
    select = next(s for s in cur.sql if "LIMIT 2" in s)
    assert "*" not in select and '"cpu_percent"' in select
    assert "services_info" not in select and "top_processes" not in select and "system_info" not in select
    n = len(cur.sql)
    assert insights._server_facts(cur, "machine_a") == facts and len(cur.sql) == n          # cached
    monkeypatch.setattr(insights, "FACTS_TTL", 0.0)
    insights._server_facts(cur, "machine_a")
    assert len(cur.sql) > n and sum("information_schema" in s for s in cur.sql) == 1        # columns still cached


def _compose(c) -> str:
    """Render a psycopg2 sql.Composed without a connection (identifiers double-quoted)."""
    from psycopg2 import sql as psql
    if isinstance(c, psql.Composed):
        return "".join(_compose(x) for x in c.seq)
    if isinstance(c, psql.Identifier):
        return ".".join(f'"{s}"' for s in c.strings)
    if isinstance(c, psql.SQL):
        return c.string
    return str(c)


def test_traffic_peer_view_labels_fleet_and_services():
    from app.api.insights import peer_view
    a = {"table_name": "machine_a", "name": "A"}
    b = {"table_name": "machine_b", "name": "B"}
    c = {"table_name": "machine_c", "name": "C"}
    idx = {"10.0.0.8": [b], "203.0.113.50": [b, c], "10.0.0.5": [a]}
    flows = {"collected_at": "now", "interval_s": 60, "metered": True, "connections": 4, "peers": [
        {"ip": "10.0.0.8", "dir": "out", "kind": "private", "ports": [5432], "procs": ["node"], "conns": 2, "tx_bytes": 61440, "rx_bytes": 122880},
        {"ip": "8.8.4.4", "dir": "in", "kind": "public", "ports": [22], "procs": ["sshd"], "conns": 1, "tx_bytes": None, "rx_bytes": None},
        {"ip": "203.0.113.50", "dir": "out", "kind": "public", "ports": [443], "conns": 1},
        {"ip": "10.0.0.5", "dir": "out", "kind": "private", "ports": [80], "conns": 1}]}
    v = peer_view(flows, idx, "machine_a")
    p = {x["ip"]: x for x in v["peers"]}
    assert p["10.0.0.8"]["server"] == {"table_name": "machine_b", "name": "B"} and p["10.0.0.8"]["services"] == ["PostgreSQL"]
    assert p["10.0.0.8"]["tx_kbs"] == 1.0 and p["10.0.0.8"]["rx_kbs"] == 2.0
    assert p["8.8.4.4"]["dir"] == "in" and p["8.8.4.4"]["services"] == ["SSH"] and p["8.8.4.4"]["tx_kbs"] is None
    assert p["203.0.113.50"]["server"] is None and p["203.0.113.50"]["servers"] == ["B", "C"]
    assert p["10.0.0.5"]["server"] is None                         # its own address is not "another server"


def test_traffic_endpoint(client, db_session):
    login(client, "admin", "Admin@123")
    fleet = client.get("/api/topology/traffic").json()
    assert fleet["servers"] and fleet["links"] == [] and fleet["outside"] == []
    t = fleet["servers"][0]["table_name"]
    one = client.get(f"/api/topology/traffic?server=srv:{t}").json()
    assert one["server"]["table_name"] == t and one["flows"] is None
    assert client.get("/api/topology/traffic?server=machine_nope").status_code == 404
