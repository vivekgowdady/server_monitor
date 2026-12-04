"""Cloud resources: AWS collection (mocked with moto), sync bookkeeping, API, incidents."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import boto3
import pytest
from cryptography.fernet import Fernet
from moto import mock_aws
from sqlalchemy import select

from app.models.cloud import CloudAccount, CloudResource
from app.services import cloud as svc
from app.services import incident_engine as eng
from app.services import notify
from tests.conftest import HDR
from tests.test_auth import login

KEY = {"access_key_id": "AKIAIOSFODNN7EXAMPLE", "secret_access_key": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"}
BODY = {"name": "Prod AWS", **KEY, "regions": ["ap-south-1"], "sync_secs": 300}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    for k in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def aws():
    with mock_aws():
        s = boto3.Session(aws_access_key_id=KEY["access_key_id"], aws_secret_access_key=KEY["secret_access_key"],
                          region_name="ap-south-1")
        ec2 = s.client("ec2")
        ami = ec2.describe_images()["Images"][0]["ImageId"]
        r = ec2.run_instances(ImageId=ami, MinCount=2, MaxCount=2, InstanceType="t3.small",
                              TagSpecifications=[{"ResourceType": "instance", "Tags": [{"Key": "Name", "Value": "cam-proc"}]}])
        ids = [i["InstanceId"] for i in r["Instances"]]
        ec2.stop_instances(InstanceIds=[ids[1]])
        s.client("rds").create_db_instance(DBInstanceIdentifier="reports-db", DBInstanceClass="db.t4g.small",
                                           Engine="postgres", AllocatedStorage=20, MasterUsername="u", MasterUserPassword="password123")
        s3 = s.client("s3", region_name="ap-south-1")
        s3.create_bucket(Bucket="infrapulse-backups", CreateBucketConfiguration={"LocationConstraint": "ap-south-1"})
        yield SimpleNamespace(session=s, ids=ids)


def test_collect_reads_ec2_rds_s3(aws):
    out = svc.collect(KEY, ["ap-south-1"])
    assert out["errors"] == [] and out["account_id"]
    assert out["scopes"] == {("ec2", "ap-south-1"), ("rds", "ap-south-1"), ("s3", "*")}
    by = {(r["kind"], r["resource_id"]): r for r in out["resources"]}
    run, stop = by[("ec2", aws.ids[0])], by[("ec2", aws.ids[1])]
    assert run["name"] == "cam-proc" and run["state"] == "running" and run["type"] == "t3.small"
    assert run["health"] == "ok" and run["details"]["private_ip"]
    assert stop["health"] == "stopped"
    db = by[("rds", "reports-db")]
    assert db["state"] == "available" and db["health"] == "ok" and db["type"].startswith("postgres")
    assert db["details"]["allocated_gb"] == 20
    b = by[("s3", "infrapulse-backups")]
    assert b["region"] == "ap-south-1" and b["health"] == "ok"


def test_bad_keys():
    with mock_aws():
        out = svc.identity(svc.session(KEY))       # moto accepts any keys
        assert out
    with pytest.raises(svc.CloudError):
        def boom(*a, **k):
            raise RuntimeError("InvalidClientTokenId")
        svc.identity(SimpleNamespace(client=boom))


def _account(db_session, **kw) -> int:
    with db_session() as s:
        a = CloudAccount(name="Prod", config_enc=notify.encrypt_config(KEY), regions="ap-south-1", sync_secs=300,
                         enabled=True, alerts_enabled=True, last_error="", **kw)
        s.add(a)
        s.commit()
        return a.id


def _res(kind, rid, region="ap-south-1", **kw):
    return {"kind": kind, "region": region, "resource_id": rid, "name": rid, "state": "running", "health": "ok",
            "health_detail": "", "type": "t3.micro", "cpu_percent": 5.0, "details": {}, **kw}


def test_sync_only_removes_from_scopes_it_read(db_session):
    aid = _account(db_session)
    first = {"account_id": "123", "errors": [], "scopes": {("ec2", "ap-south-1"), ("rds", "ap-south-1"), ("s3", "*")},
             "resources": [_res("ec2", "i-1"), _res("ec2", "i-2"), _res("rds", "db1"), _res("s3", "b1", region="us-east-1")]}
    # Second sync: EC2 read fine (i-2 gone); RDS failed (permission) so db1 must stay; S3 read, b1 gone.
    second = {"account_id": "123", "errors": ["RDS ap-south-1: AccessDenied"],
              "scopes": {("ec2", "ap-south-1"), ("s3", "*")}, "resources": [_res("ec2", "i-1", cpu_percent=50.0)]}
    for result in (first, second):
        with db_session() as s:
            svc.sync(s, s.get(CloudAccount, aid), collector=lambda cfg, regions, services, r=result: r)
            s.commit()
    with db_session() as s:
        left = {(r.kind, r.resource_id): r for r in s.scalars(select(CloudResource))}
        acc = s.get(CloudAccount, aid)
    assert set(left) == {("ec2", "i-1"), ("rds", "db1")}
    assert left[("ec2", "i-1")].cpu_percent == 50.0
    assert "AccessDenied" in acc.last_error and acc.aws_account_id == "123" and acc.last_sync_at


def test_due(db_session):
    now = datetime.now(timezone.utc)
    never = _account(db_session)
    with db_session() as s:
        s.add_all([CloudAccount(name="fresh", config_enc="x", regions="", sync_secs=300, enabled=True, last_error="",
                                last_sync_at=now - timedelta(seconds=60)),
                   CloudAccount(name="old", config_enc="x", regions="", sync_secs=300, enabled=True, last_error="",
                                last_sync_at=now - timedelta(seconds=400)),
                   CloudAccount(name="off", config_enc="x", regions="", sync_secs=300, enabled=False, last_error="")])
        s.commit()
        assert {a.name for a in svc.due(s, now)} == {"Prod", "old"}
    assert never


# ── API ──

def test_viewer_sees_inventory_not_keys(client, db_session):
    _account(db_session)
    login(client, "viewer", "Viewer@123")
    r = client.get("/api/cloud").json()
    assert r["can_manage"] is False and "access_key_id" not in r["accounts"][0]
    assert client.post("/api/cloud/accounts", json=BODY, headers=HDR).status_code == 403


def test_admin_crud_and_sync(client, db_session, aws):
    login(client, "admin", "Admin@123")
    assert client.post("/api/cloud/test", json=BODY, headers=HDR).json()["ok"] is True
    r = client.post("/api/cloud/accounts", json=BODY, headers=HDR)
    assert r.status_code == 201, r.text
    acc = r.json()
    assert acc["access_key_id"] == KEY["access_key_id"] and "secret_access_key" not in acc
    assert client.post("/api/cloud/accounts", json=BODY, headers=HDR).status_code == 409

    s = client.post(f"/api/cloud/accounts/{acc['id']}/sync", headers=HDR).json()
    assert s["last_error"] == "" and s["last_sync_at"]
    ov = client.get("/api/cloud").json()
    assert ov["summary"]["ec2_total"] == 2 and ov["summary"]["ec2_running"] == 1
    assert ov["summary"]["rds_total"] == 1 and ov["summary"]["s3_total"] == 1 and ov["summary"]["stopped"] == 1
    assert ov["accounts"][0]["resources"] == 4

    # Blank secret on edit keeps the saved one.
    upd = client.put(f"/api/cloud/accounts/{acc['id']}", json={**BODY, "secret_access_key": "", "regions": ["ap-south-1", "us-east-1"]},
                     headers=HDR)
    assert upd.status_code == 200 and upd.json()["regions"] == ["ap-south-1", "us-east-1"]
    with db_session() as dbs:
        assert notify.decrypt_config(dbs.get(CloudAccount, acc["id"]).config_enc)["secret_access_key"] == KEY["secret_access_key"]
    # A new key ID needs its own secret.
    assert client.put(f"/api/cloud/accounts/{acc['id']}", json={**BODY, "access_key_id": "AKIAZZZZZZZZZZZZZZZZ", "secret_access_key": ""},
                      headers=HDR).status_code == 422

    assert client.delete(f"/api/cloud/accounts/{acc['id']}", headers=HDR).status_code == 204
    assert client.get("/api/cloud").json()["resources"] == []


def test_services_option(client, db_session, aws):
    """An S3-only key: EC2 / RDS aren't called, and switching a service off drops its resources."""
    login(client, "admin", "Admin@123")
    acc = client.post("/api/cloud/accounts", json={**BODY, "services": ["s3"], "regions": []}, headers=HDR).json()
    assert acc["services"] == ["s3"]
    calls = []
    orig_ec2, orig_rds = svc.collect_ec2, svc.collect_rds
    svc.collect_ec2 = lambda *a: calls.append("ec2") or orig_ec2(*a)
    svc.collect_rds = lambda *a: calls.append("rds") or orig_rds(*a)
    try:
        assert client.post(f"/api/cloud/accounts/{acc['id']}/sync", headers=HDR).json()["last_error"] == ""
        assert calls == []
        assert {r["kind"] for r in client.get("/api/cloud").json()["resources"]} == {"s3"}
        # All three, then back to EC2 only: RDS and S3 rows disappear.
        client.put(f"/api/cloud/accounts/{acc['id']}", json={**BODY, "secret_access_key": "", "services": ["ec2", "rds", "s3"]}, headers=HDR)
        client.post(f"/api/cloud/accounts/{acc['id']}/sync", headers=HDR)
        assert {r["kind"] for r in client.get("/api/cloud").json()["resources"]} == {"ec2", "rds", "s3"}
        client.put(f"/api/cloud/accounts/{acc['id']}", json={**BODY, "secret_access_key": "", "services": ["ec2"]}, headers=HDR)
        client.post(f"/api/cloud/accounts/{acc['id']}/sync", headers=HDR)
        assert {r["kind"] for r in client.get("/api/cloud").json()["resources"]} == {"ec2"}
    finally:
        svc.collect_ec2, svc.collect_rds = orig_ec2, orig_rds


@pytest.mark.parametrize("patch, msg", [
    ({"access_key_id": "nope-not-a-key-id"}, "Access key"),
    ({"regions": ["mars-1"]}, "region"),
    ({"regions": []}, "region"),
    ({"services": []}, "services"),
    ({"services": ["lambda"]}, "Unknown service"),
    ({"sync_secs": 61}, "Sync interval"),
])
def test_validation(client, patch, msg):
    login(client, "admin", "Admin@123")
    r = client.post("/api/cloud/accounts", json={**BODY, **patch}, headers=HDR)
    assert r.status_code == 422 and msg.lower() in r.text.lower()


# ── incidents (collector reads plain SQL; checked here with a fake cursor) ──

class Cur:
    def __init__(self, accounts, resources):
        self.q, self.data = None, {"cloud_accounts": accounts, "cloud_resources": resources}

    def execute(self, q, *a):
        self.q = q

    def fetchall(self):
        return self.data["cloud_accounts" if "FROM cloud_accounts" in self.q else "cloud_resources"]


def test_engine_conditions():
    now = datetime.now(timezone.utc)
    acc = {"id": 1, "name": "Prod", "enabled": True, "alerts_enabled": True, "sync_secs": 300, "last_sync_at": now}
    res = [{"id": 7, "account_id": 1, "kind": "ec2", "region": "ap-south-1", "resource_id": "i-1", "name": "cam-proc",
            "state": "running", "health": "impaired", "health_detail": "System status check failed.", "cpu_percent": 97.0},
           {"id": 8, "account_id": 1, "kind": "s3", "region": "ap-south-1", "resource_id": "b", "name": "b",
            "state": "available", "health": "ok", "health_detail": "", "cpu_percent": None}]
    rules = {"cloud_unhealthy": SimpleNamespace(threshold=None), "cloud_cpu": SimpleNamespace(threshold=90.0)}
    c = {x.key: x for x in eng._collect_cloud(Cur([acc], res), rules, set())}
    assert c["cloud:7:health"].active is True and "System status check failed" in c["cloud:7:health"].detail
    assert c["cloud:7:cpu"].active is True and c["cloud:7:cpu"].source == "cloud"
    assert c["cloud:8:health"].active is False and "cloud:8:cpu" not in c
    stale = {**acc, "last_sync_at": now - timedelta(hours=2)}
    c = {x.key: x for x in eng._collect_cloud(Cur([stale], res), rules, set())}
    assert c["cloud:7:health"].active is None                      # unknown, not "recovered"
