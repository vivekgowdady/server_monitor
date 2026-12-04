"""Database health for MongoDB / Redis (fake clients), graph metrics from counters, API options, RDS link, CloudWatch graphs."""
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from cryptography.fernet import Fernet
from moto import mock_aws

from app.models.cloud import CloudAccount, CloudResource
from app.models.dbhealth import DbSample, DbTarget
from app.services import cloud as cloud_svc
from app.services import dbhealth as svc
from app.services import notify
from tests.conftest import HDR
from tests.test_auth import login

NOW = datetime(2026, 12, 4, 10, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    for k in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(k, raising=False)


# ─────────────── MongoDB ───────────────

def server_status(ops=1000, cpu_us=5_000_000, req=1000, into=50):
    return {"version": "7.0.12", "uptime": 3600, "connections": {"current": 80, "available": 20, "active": 7},
            "opcounters": {"insert": ops, "query": ops * 2, "update": ops, "delete": 0, "getmore": 10, "command": 100},
            "network": {"bytesIn": 10_000, "bytesOut": 50_000}, "mem": {"resident": 512},
            "extra_info": {"user_time_us": cpu_us, "system_time_us": 0, "page_faults": 3},
            "wiredTiger": {"cache": {"pages requested from the cache": req, "pages read into cache": into,
                                     "bytes currently in the cache": 1000, "maximum bytes configured": 4000}},
            "opLatencies": {"reads": {"latency": 20_000, "ops": 10}, "writes": {"latency": 9000, "ops": 3}},
            "globalLock": {"currentQueue": {"readers": 1, "writers": 2}}}


class FakeAdmin:
    def __init__(self, ss, secondary=False):
        self.ss, self.secondary = ss, secondary

    def command(self, cmd, *a):
        name = cmd if isinstance(cmd, str) else next(iter(cmd))
        if name == "serverStatus":
            return self.ss
        if name == "currentOp":
            if "waitingForLock" in cmd:
                return {"inprog": [{"opid": 9, "secs_running": 4, "op": "update", "command": {"update": "orders", "u": {"paid": True}}}]}
            return {"inprog": [{"opid": 7, "secs_running": 95, "op": "query", "ns": "shop.orders", "client": "10.0.0.4:5000",
                                "command": {"find": "patients", "filter": {"name": "Asha Rao"}}}]}
        if name == "listDatabases":
            return {"databases": [{"name": "shop", "sizeOnDisk": 2048}, {"name": "admin", "sizeOnDisk": 100}], "totalSize": 2148}
        if name == "hello":
            return {"setName": "rs0", "isWritablePrimary": not self.secondary}
        if name == "replSetGetStatus":
            p, s = datetime(2026, 12, 4, 10, 0, 30, tzinfo=timezone.utc), datetime(2026, 12, 4, 10, tzinfo=timezone.utc)
            return {"members": [{"name": "a:27017", "stateStr": "PRIMARY", "health": 1, "optimeDate": p, "self": not self.secondary},
                                {"name": "b:27017", "stateStr": "SECONDARY", "health": 1, "optimeDate": s, "self": self.secondary}]}
        raise AssertionError(name)


class FakeMongo:
    def __init__(self, ss, secondary=False):
        self.admin = FakeAdmin(ss, secondary)

    def close(self):
        pass


def test_collect_mongo():
    s = svc.collect_mongo(FakeMongo(server_status()), collect_queries=False)
    assert s["connections"]["total"] == 80 and s["connections"]["max"] == 100 and s["connections"]["pct"] == 80.0
    assert s["counters"]["rows_read"] == 2010 and s["counters"]["rows_written"] == 2000 and s["counters"]["transactions"] == 4110
    assert s["cache_hit"] == 95.0 and s["size_bytes"] == 2148 and s["databases"][0]["name"] == "shop"
    assert s["long_running"][0]["seconds"] == 95 and s["long_running"][0]["query"] is None and len(s["blocked"]) == 1
    assert s["replication"]["role"] == "primary" and s["replication"]["replicas"][0]["lag_secs"] == 30.0
    assert s["gauges"]["mem_bytes"] == 512 * 1024 * 1024 and s["gauges"]["queue"] == 3
    on = svc.collect_mongo(FakeMongo(server_status()), collect_queries=True)
    assert "Asha" not in on["long_running"][0]["query"] and '"name":"?"' in on["long_running"][0]["query"]
    sec = svc.collect_mongo(FakeMongo(server_status(), secondary=True), collect_queries=False)
    assert sec["replication"]["role"] == "replica" and sec["replication"]["lag_secs"] == 30.0


# ─────────────── Redis ───────────────

class FakeRedis:
    def __init__(self, cmds=1000, hits=900, misses=100, cpu=1.0, sets=10, role="master"):
        self.i = {"redis_version": "7.2.4", "uptime_in_seconds": 500, "connected_clients": 12, "maxclients": 100, "blocked_clients": 1,
                  "total_commands_processed": cmds, "keyspace_hits": hits, "keyspace_misses": misses, "total_net_input_bytes": 100,
                  "total_net_output_bytes": 400, "evicted_keys": 0, "expired_keys": 5, "rejected_connections": 0,
                  "used_cpu_sys": cpu, "used_cpu_user": 0.0, "used_memory": 1_000_000, "maxmemory": 4_000_000,
                  "mem_fragmentation_ratio": 1.2, "role": role, "db0": {"keys": 40, "expires": 3}, "db1": {"keys": 2, "expires": 0},
                  "cmdstat_get": {"calls": 600, "usec": 600}, "cmdstat_set": {"calls": sets, "usec": 100},
                  "slave0": {"ip": "10.0.0.2", "port": 6379, "state": "online", "offset": 1, "lag": 1},
                  "rdb_last_bgsave_status": "ok", "aof_enabled": 0}
        if role == "slave":
            self.i.update(master_link_status="down", master_host="10.0.0.1", master_port=6379, master_last_io_seconds_ago=-1)

    def info(self, section=None):
        return self.i

    def slowlog_get(self, n):
        return [{"id": 1, "duration": 25_000, "command": b"SET session:abc123 secret-token"}]

    def close(self):
        pass


def test_collect_redis():
    s = svc.collect_redis(FakeRedis(), collect_queries=False)
    assert s["connections"] == {"total": 12, "max": 100, "active": None, "idle": None, "idle_in_tx": None, "pct": 12.0}
    assert s["cache_hit"] == 90.0 and s["counters"]["rows_written"] == 10 and s["counters"]["rows_read"] == 1000
    assert s["gauges"]["keys"] == 42 and s["gauges"]["mem_max"] == 4_000_000
    assert s["replication"]["role"] == "primary" and s["replication"]["replicas"][0]["lag_secs"] == 1.0
    assert s["slow_statements"][0]["query"] == "SET" and s["slow_statements"][0]["mean_ms"] == 25.0   # no key, no value
    assert svc.collect_redis(FakeRedis(), collect_queries=True)["slow_statements"][0]["query"] == "SET ? ?"
    rep = svc.collect_redis(FakeRedis(role="slave"), collect_queries=False)["replication"]
    assert rep["role"] == "replica" and rep["io_running"] == "No" and "down" in rep["error"]


def _target(s, engine, **kw):
    t = DbTarget(name=f"t-{engine}", engine=engine, host="db1", port=1, username="", secret="", created_at=NOW, snapshot={},
                 interval_secs=60, enabled=True, alerts_enabled=True, status="unknown", options={}, **kw)
    s.add(t)
    s.flush()
    return t


def test_metrics_from_counters(db_session):
    with db_session() as s:
        t = _target(s, "redis")
        svc.check_target(s, t, NOW, lambda *_: FakeRedis())
        assert "ops" not in t.snapshot["metrics"] and t.snapshot["metrics"]["connections"] == 12
        svc.check_target(s, t, NOW + timedelta(seconds=10),
                         lambda *_: FakeRedis(cmds=2000, hits=1700, misses=200, cpu=1.5, sets=60))
        m = t.snapshot["metrics"]
        assert m["ops"] == 100.0 and m["writes"] == 5.0 and m["reads"] == 90.0
        assert m["cache_hit"] == 88.89                        # this interval: 800 hits / 900 lookups
        assert m["cpu"] == 5.0                                # 0.5 CPU-seconds in 10 s
        s.commit()
        samples = s.query(DbSample).filter(DbSample.target_id == t.id).order_by(DbSample.ts).all()
        assert samples[-1].metrics["ops"] == 100.0 and samples[-1].tps == 100.0

        mg = _target(s, "mongodb")
        svc.check_target(s, mg, NOW, lambda *_: FakeMongo(server_status()))
        ss2 = server_status(ops=1500, cpu_us=7_000_000, req=2000, into=100)
        ss2["opLatencies"] = {"reads": {"latency": 50_000, "ops": 20}, "writes": {"latency": 9000, "ops": 3}}
        svc.check_target(s, mg, NOW + timedelta(seconds=20), lambda *_: FakeMongo(ss2))
        m = mg.snapshot["metrics"]
        assert m["writes"] == 50.0 and m["cpu"] == 10.0 and m["cache_hit"] == 95.0 and m["read_ms"] == 3.0
        assert "write_ms" not in m                            # no new write ops: no latency to show


def test_api_engines_options_and_rds_link(client, db_session):
    login(client, "admin", "Admin@123")
    base = {"host": "cache.internal", "port": 6379, "ssl": "disable"}
    r = client.post("/api/db-health", json={**base, "name": "cache", "engine": "redis", "redis_db": 2}, headers=HDR)
    assert r.status_code == 201, r.text                          # no user / password needed for Redis
    assert r.json()["options"] == {"db": 2}
    r = client.post("/api/db-health", json={**base, "name": "docs", "engine": "mongodb", "port": 27017, "username": "mon",
                                            "password": "pw", "auth_source": "admin", "srv": True}, headers=HDR)
    assert r.status_code == 201 and r.json()["options"] == {"auth_source": "admin", "srv": True}
    assert client.post("/api/db-health", json={**base, "name": "pg", "engine": "postgresql", "port": 5432, "password": "x"},
                       headers=HDR).status_code == 422          # SQL engines need a user
    ep = "orders.abc123.ap-south-1.rds.amazonaws.com"
    r = client.post("/api/db-health", json={"name": "orders", "engine": "mariadb", "host": ep, "port": 3306, "username": "mon",
                                            "password": "pw", "server_table": "srv_1"}, headers=HDR)
    tid = r.json()["id"]
    with db_session() as s:
        acc = CloudAccount(name="aws", config_enc=notify.encrypt_config({"access_key_id": "AKIA", "secret_access_key": "x"}), regions="ap-south-1")
        s.add(acc)
        s.flush()
        s.add(CloudResource(account_id=acc.id, kind="rds", region="ap-south-1", resource_id="orders", name="orders",
                            type="mariadb 10.11", details={"endpoint": ep}))
        s.commit()
    d = client.get(f"/api/db-health/{tid}").json()
    assert d["cloud"]["name"] == "orders" and d["server_table"] == "srv_1" and d["engine"] == "mariadb"


def test_cloudwatch_history():
    with mock_aws():
        sess = boto3.Session(aws_access_key_id="AKIAIOSFODNN7EXAMPLE", aws_secret_access_key="x", region_name="ap-south-1")
        cw = sess.client("cloudwatch")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        for i in range(5):
            dims = [{"Name": "DBInstanceIdentifier", "Value": "orders"}]
            cw.put_metric_data(Namespace="AWS/RDS", MetricData=[
                {"MetricName": "CPUUtilization", "Dimensions": dims, "Value": 10.0 + i, "Timestamp": now - timedelta(minutes=5 * i)},
                {"MetricName": "ReadLatency", "Dimensions": dims, "Value": 0.002, "Timestamp": now - timedelta(minutes=5 * i)}])
        cloud_svc._CACHE.clear()
        h = cloud_svc.metric_history({"access_key_id": "AKIAIOSFODNN7EXAMPLE"}, "rds", "ap-south-1", "orders", 6, sess=sess)
        charts = {c["key"]: c for c in h["charts"]}
        assert set(charts) == {"cpu", "latency"}                # only charts with data
        assert len(charts["cpu"]["series"][0]["data"]) >= 1
        assert charts["latency"]["series"][0]["data"][0][1] == 2.0   # seconds → ms
        assert cloud_svc.period_for("ec2", 1) == 300 and cloud_svc.period_for("rds", 1) == 60 and cloud_svc.period_for("s3", 6) == 86400
