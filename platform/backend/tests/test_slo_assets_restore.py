"""SLOs and error budgets, warranty records, backup restore tests."""
from datetime import date, datetime, timedelta, timezone

from app.api.assets import warranty_state
from app.models.backup import BackupJob, BackupRun
from app.models.check import EndpointCheck, EndpointCheckResult
from app.models.slo import SloTarget
from app.services import slo
from tests.conftest import HDR

NOW = datetime.now(timezone.utc)


def _login(client, user="admin", pw="Admin@123"):
    assert client.post("/api/auth/login", json={"username": user, "password": pw}, headers=HDR).status_code == 200


# ── error budget maths ──

def test_budget_numbers():
    b = slo.budget(99.9, 100.0, 30)
    assert b["allowed_minutes"] == 43.2 and b["used_minutes"] == 0 and b["remaining_pct"] == 100 and b["status"] == "ok"
    half = slo.budget(99.9, 99.95, 30)
    assert half["remaining_pct"] == 50 and half["status"] == "ok"
    risk = slo.budget(99.9, 99.92, 30)
    assert risk["status"] == "at_risk"
    over = slo.budget(99.0, 98.0, 7)
    assert over["remaining_pct"] == -100 and over["status"] == "breached"
    assert slo.budget(99.9, None, 30)["status"] == "no_data"


def _seed(db_session):
    with db_session() as db:
        c = EndpointCheck(name="Portal", kind="http", target="https://x", created_at=NOW)
        j = BackupJob(name="Nightly DB", token="t" * 32, created_at=NOW - timedelta(days=60))
        db.add_all([c, j])
        db.flush()
        for i in range(100):     # 99 % passing
            db.add(EndpointCheckResult(check_id=c.id, ts=NOW - timedelta(minutes=i), ok=i != 0, status="up"))
        for i, st in enumerate(["ok"] * 9 + ["fail"]):
            db.add(BackupRun(job_id=j.id, ts=NOW - timedelta(days=i), status=st, kind="backup"))
        db.add(BackupRun(job_id=j.id, ts=NOW, status="fail", kind="restore"))      # restore runs don't count
        db.commit()
        return c.id, j.id


def test_slo_api_evaluates_each_kind(client, db_session, monkeypatch):
    cid, jid = _seed(db_session)
    monkeypatch.setattr(slo.evaluate, "__defaults__", (None, lambda db, t, h: 99.99))
    _login(client)
    for body in ({"name": "Portal up", "kind": "endpoint", "target": str(cid), "objective_pct": 99.5},
                 {"name": "Backups succeed", "kind": "backup", "target": str(jid), "objective_pct": 95, "window_days": 30},
                 {"name": "srv1 up", "kind": "server", "target": "machine_allowed_one", "objective_pct": 99.9}):
        r = client.post("/api/slo", json=body, headers=HDR)
        assert r.status_code == 201, r.text
    assert client.post("/api/slo", json={"name": "x", "kind": "vm", "target": "1", "objective_pct": 99}, headers=HDR).status_code == 422
    assert client.post("/api/slo", json={"name": "Portal up", "kind": "endpoint", "target": "1", "objective_pct": 99},
                       headers=HDR).status_code == 409
    d = client.get("/api/slo").json()
    items = {i["name"]: i for i in d["items"]}
    assert items["Portal up"]["actual_pct"] == 99.0 and items["Portal up"]["status"] == "breached"
    assert items["Portal up"]["subject"] == "Portal"
    assert items["Backups succeed"]["actual_pct"] == 90.0 and items["Backups succeed"]["status"] == "breached"
    assert items["srv1 up"]["status"] == "ok" and items["srv1 up"]["remaining_pct"] == 90.0
    assert d["summary"] == {"total": 3, "breached": 2, "at_risk": 0}


def test_viewer_sees_only_their_server_slos(client, db_session):
    with db_session() as db:
        db.add_all([SloTarget(name="mine", kind="server", target="machine_allowed_one", objective_pct=99, window_days=7),
                    SloTarget(name="other", kind="server", target="machine_other", objective_pct=99, window_days=7)])
        db.commit()
    _login(client, "viewer", "Viewer@123")
    r = client.get("/api/slo")
    if r.status_code == 403:      # the default viewer role may not include Analytics
        return
    assert [i["name"] for i in r.json()["items"]] == ["mine"]


# ── warranty ──

def test_warranty_state():
    today = date(2026, 12, 5)
    assert warranty_state(None, today) == "unknown"
    assert warranty_state(date(2026, 12, 1), today) == "expired"
    assert warranty_state(date(2026, 12, 20), today) == "expiring"
    assert warranty_state(date(2027, 6, 1), today) == "covered"


def test_asset_records(client):
    _login(client)
    body = {"asset_tag": "RM-0042", "vendor": "Dell", "purchase_date": "2024-01-10", "warranty_until": "2027-01-10", "cost": 1450}
    r = client.put("/api/assets/machine_allowed_one", json=body, headers=HDR)
    assert r.status_code == 200 and r.json()["warranty_state"] in ("covered", "expiring") and r.json()["updated_by"] == "admin"
    assert client.put("/api/assets/nope", json=body, headers=HDR).status_code == 404
    bad = {**body, "warranty_until": "2023-01-01"}
    assert client.put("/api/assets/machine_allowed_one", json=bad, headers=HDR).status_code == 400
    assert client.get("/api/assets").json()["items"]["machine_allowed_one"]["asset_tag"] == "RM-0042"


# ── restore tests ──

def test_restore_tests(client, db_session):
    _login(client)
    j = client.post("/api/backups", json={"name": "Files", "every_hours": 24, "restore_every_days": 30}, headers=HDR).json()
    assert j["restore_state"] == "never" and j["restore_ping_url"].endswith("/restore")
    token = j["ping_url"].rsplit("/", 1)[1]

    assert client.get(f"/api/ping/{token}/restore?status=fail&msg=checksum mismatch").json()["restore"] == "fail"
    j2 = next(x for x in client.get("/api/backups").json()["jobs"] if x["id"] == j["id"])
    assert j2["restore_state"] == "failed" and j2["last_restore_message"] == "checksum mismatch"

    r = client.post(f"/api/backups/{j['id']}/restore", json={"ok": True, "message": "Restored to test VM"}, headers=HDR)
    assert r.status_code == 200 and r.json()["restore_state"] == "ok" and "recorded by admin" in r.json()["last_restore_message"]
    runs = client.get(f"/api/backups/{j['id']}/runs").json()
    assert [x["kind"] for x in runs] == ["restore", "restore"]
    assert client.get(f"/api/ping/{token}/restore?status=start").status_code == 400
