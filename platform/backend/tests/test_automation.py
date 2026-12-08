"""Automation: opt-in, request → approve → audit, two-person rule, cancel / reject, recovery rules, notifications."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text

from app.models.automation import AutomationAction, AutomationEvent, AutomationRule
from app.models.incident import NotificationChannel, NotificationLog
from app.models.user import User
from app.services import automation as svc
from tests.conftest import HDR
from tests.test_auth import login

T = "machine_allowed_one"
REQ = {"table_name": T, "action": "pm2_restart", "target": {"name": "cam-proc", "user": "ubuntu"}, "reason": "stuck"}


def _opt_in(db_session, actions="pm2_restart,service_restart"):
    with db_session() as s:
        s.execute(text("UPDATE machine_registry SET actions_allowed = :a WHERE table_name = :t"), {"a": actions, "t": T})
        s.commit()


def _kinds(db_session, aid):
    with db_session() as s:
        return [e.kind for e in s.scalars(select(AutomationEvent).where(AutomationEvent.action_id == aid).order_by(AutomationEvent.id))]


def test_refused_unless_the_machine_opted_in(client, db_session):
    login(client, "admin", "Admin@123")
    r = client.post("/api/automation/actions", json=REQ, headers=HDR)
    assert r.status_code == 409 and "opted in" in r.text
    _opt_in(db_session, "service_restart")
    assert client.post("/api/automation/actions", json=REQ, headers=HDR).status_code == 409   # pm2 not allowed


def test_viewer_requests_admin_approves(client, db_session):
    _opt_in(db_session)
    login(client, "viewer", "Viewer@123")                    # has access to machine_allowed_one
    a = client.post("/api/automation/actions", json=REQ, headers=HDR).json()
    assert a["status"] == "pending" and a["can_approve"] is False and a["can_cancel"] is True
    assert client.post(f"/api/automation/actions/{a['id']}/approve", headers=HDR).status_code == 403
    assert client.post("/api/automation/actions", json=REQ, headers=HDR).status_code == 409   # duplicate while open

    login(client, "admin", "Admin@123")
    ov = client.get("/api/automation").json()
    assert ov["summary"]["pending"] == 1 and ov["actions"][0]["can_approve"] is True
    ok = client.post(f"/api/automation/actions/{a['id']}/approve", headers=HDR).json()
    assert ok["status"] == "approved" and ok["approved_by"] == "admin"
    assert client.post(f"/api/automation/actions/{a['id']}/approve", headers=HDR).status_code == 409
    d = client.get(f"/api/automation/actions/{a['id']}").json()
    assert [e["kind"] for e in d["events"]] == ["requested", "approved"] and d["events"][0]["user"] == "viewer"


def test_viewer_cannot_touch_other_servers(client, db_session):
    login(client, "viewer", "Viewer@123")
    assert client.post("/api/automation/actions", json={**REQ, "table_name": "machine_other_one"}, headers=HDR).status_code == 404


def test_two_person_rule(client, db_session):
    _opt_in(db_session)
    login(client, "admin", "Admin@123")
    assert client.put("/api/automation/settings", json={"two_person": True}, headers=HDR).json()["two_person"] is True
    a = client.post("/api/automation/actions", json=REQ, headers=HDR).json()
    assert a["can_approve"] is False
    r = client.post(f"/api/automation/actions/{a['id']}/approve", headers=HDR)
    assert r.status_code == 403 and "another admin" in r.text


def test_reject_and_cancel(client, db_session):
    _opt_in(db_session)
    login(client, "admin", "Admin@123")
    a = client.post("/api/automation/actions", json=REQ, headers=HDR).json()
    assert client.post(f"/api/automation/actions/{a['id']}/reject", json={"note": "not now"}, headers=HDR).json()["status"] == "rejected"
    assert _kinds(db_session, a["id"]) == ["requested", "rejected"]
    b = client.post("/api/automation/actions", json={**REQ, "action": "service_restart", "target": {"unit": "nginx"}}, headers=HDR).json()
    client.post(f"/api/automation/actions/{b['id']}/approve", headers=HDR)
    assert client.post(f"/api/automation/actions/{b['id']}/cancel", json={}, headers=HDR).json()["status"] == "cancelled"
    assert client.post(f"/api/automation/actions/{b['id']}/cancel", json={}, headers=HDR).status_code == 409


def test_target_validation(client, db_session):
    _opt_in(db_session)
    login(client, "admin", "Admin@123")
    for bad in ({**REQ, "target": {"name": "rm -rf /; x"}}, {**REQ, "target": {"name": "$(reboot)"}},
                {**REQ, "action": "run_shell", "target": {"cmd": "id"}}, {**REQ, "target": {}}):
        assert client.post("/api/automation/actions", json=bad, headers=HDR).status_code in (400, 409, 422), bad


def _rule(db_session, **kw):
    with db_session() as s:
        r = AutomationRule(name="Restart cam-proc", table_name=T, action="pm2_restart", target={"name": "cam-proc"},
                           for_minutes=5, cooldown_minutes=60, enabled=True, last_state="", **kw)
        s.add(r)
        s.commit()
        return r.id


def test_recovery_rule_proposes_after_for_minutes(db_session):
    _opt_in(db_session)
    _rule(db_session)
    now = datetime.now(timezone.utc)
    down = {"fresh": True, "pm2": [{"name": "cam-proc", "user": "ubuntu", "status": "stopped"}], "services": [], "containers": []}
    up = {**down, "pm2": [{"name": "cam-proc", "user": "ubuntu", "status": "online"}]}
    snap = lambda s: lambda t: s  # noqa: E731
    with db_session() as s:
        assert svc.evaluate_rules(s, now, snap(down)) == []                          # just went down
        assert svc.evaluate_rules(s, now + timedelta(minutes=3), snap(down)) == []   # not long enough
        ids = svc.evaluate_rules(s, now + timedelta(minutes=6), snap(down))
        assert len(ids) == 1
        act = s.get(AutomationAction, ids[0])
        assert act.status == "pending" and act.source == "rule" and act.requested_by is None and "Restart cam-proc" in act.reason
        assert svc.evaluate_rules(s, now + timedelta(minutes=20), snap(down)) == []  # open action / cooldown
        assert svc.evaluate_rules(s, now + timedelta(minutes=21), snap(up)) == []
        rule = s.scalars(select(AutomationRule)).one()
        assert rule.down_since is None and rule.last_state == "online"
        stale = {**down, "fresh": False}
        rule.down_since = now - timedelta(hours=1)
        assert svc.evaluate_rules(s, now + timedelta(hours=3), snap(stale)) == []   # offline server: no proposal
        s.commit()


def test_approval_notification(db_session, monkeypatch):
    _opt_in(db_session)
    from cryptography.fernet import Fernet
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    from app.services import notify
    with db_session() as s:
        s.add(NotificationChannel(name="ops", type="webhook", enabled=True, purpose="primary", min_severity="high",
                                  notify_resolved=True, config_enc=notify.encrypt_config({"url": "https://example.com/h"}),
                                  created_at=datetime.now(timezone.utc)))
        act = svc.request(s, T, "pm2_restart", {"name": "cam-proc"}, "", s.get(User, 1).id)
        sent = []
        n = svc.notify_approval(s, act, "srv1", "https://ip.example", sender=lambda t, c, m, smtp: sent.append(m) or None)
        s.commit()
        assert n == 1 and sent[0].title == "Approval needed: Restart PM2 app 'cam-proc' on srv1"
        assert sent[0].link == "https://ip.example/automation" and "[APPROVAL NEEDED]" in sent[0].subject
        assert s.scalars(select(NotificationLog)).one().kind == "approval"


def test_rules_admin_only_and_validated(client, db_session):
    login(client, "viewer", "Viewer@123")
    body = {"name": "r", "table_name": T, "action": "docker_restart", "target": {"container": "web"}}
    assert client.post("/api/automation/rules", json=body, headers=HDR).status_code == 403
    login(client, "admin", "Admin@123")
    r = client.post("/api/automation/rules", json=body, headers=HDR)
    assert r.status_code == 201 and r.json()["server_allows"] is False
    assert client.post("/api/automation/rules", json={**body, "target": {"container": "a;b"}}, headers=HDR).status_code == 422
    assert client.post("/api/automation/rules", json={**body, "name": "x", "table_name": "machine_nope"}, headers=HDR).status_code == 404


def test_auto_run_rule_approves_by_itself(db_session):
    _opt_in(db_session)
    _rule(db_session, auto_run=True)
    now = datetime.now(timezone.utc)
    down = {"fresh": True, "pm2": [{"name": "cam-proc", "user": "ubuntu", "status": "errored"}], "services": [], "containers": []}
    with db_session() as s:
        svc.evaluate_rules(s, now, lambda t: down)
        ids = svc.evaluate_rules(s, now + timedelta(minutes=6), lambda t: down)
        act = s.get(AutomationAction, ids[0])
        assert act.status == "approved" and act.approved_at is not None
        s.commit()
    assert _kinds(db_session, ids[0]) == ["requested", "approved"]


def test_schedule_next_run_and_due_run(client, db_session):
    from app.models.automation import AutomationSchedule
    _opt_in(db_session)
    login(client, "admin", "Admin@123")
    base = {"name": "Nightly", "table_name": T, "action": "pm2_restart", "target": {"name": "cam-proc"}}
    past = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    assert client.post("/api/automation/schedules", json={**base, "run_at": past}, headers=HDR).status_code == 422  # once, in the past
    sc = client.post("/api/automation/schedules", json={**base, "run_at": past, "repeat": "daily"}, headers=HDR).json()
    nxt = datetime.fromisoformat(sc["next_run_at"])
    assert datetime.now(timezone.utc) - timedelta(minutes=1) < nxt <= datetime.now(timezone.utc) + timedelta(days=1)
    with db_session() as s:
        waiting = svc.run_schedules(s, nxt + timedelta(seconds=5))
        x = s.get(AutomationSchedule, sc["id"])
        act = s.get(AutomationAction, x.last_action_id)
        assert waiting == [] and act.status == "approved" and act.source == "schedule" and act.schedule_id == x.id
        assert svc._aware(x.next_run_at) == nxt + timedelta(days=1) and x.enabled
        assert svc.run_schedules(s, nxt + timedelta(seconds=10)) == []                 # not due again yet
        s.commit()
    # one-off: runs once then switches off; "run now" while one is open says why
    soon = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    one = client.post("/api/automation/schedules", json={**base, "name": "Once", "run_at": soon,
                                                         "target": {"name": "other"}, "auto_run": False}, headers=HDR).json()
    with db_session() as s:
        assert len(svc.run_schedules(s, datetime.now(timezone.utc) + timedelta(minutes=6))) == 1   # waits for approval
        x = s.get(AutomationSchedule, one["id"])
        assert x.enabled is False and x.next_run_at is None
        s.commit()
    r = client.post(f"/api/automation/schedules/{sc['id']}/run", headers=HDR)
    assert r.status_code == 409 and "already" in r.text
    assert client.delete(f"/api/automation/schedules/{one['id']}", headers=HDR).status_code == 204


def test_monthly_next_run_clamps_day():
    from app.models.automation import AutomationSchedule
    sc = AutomationSchedule(run_at=datetime(2026, 1, 31, 2, 0, tzinfo=timezone.utc), repeat="monthly")
    assert svc.next_run(sc, datetime(2026, 2, 1, tzinfo=timezone.utc)) == datetime(2026, 2, 28, 2, 0, tzinfo=timezone.utc)
    sc.repeat = "weekly"
    assert svc.next_run(sc, datetime(2026, 1, 31, 2, 0, tzinfo=timezone.utc)) == datetime(2026, 2, 7, 2, 0, tzinfo=timezone.utc)


def test_delete_finished_actions_only(client, db_session):
    _opt_in(db_session)
    login(client, "admin", "Admin@123")
    a = client.post("/api/automation/actions", json=REQ, headers=HDR).json()
    assert a["can_delete"] is False
    assert client.delete(f"/api/automation/actions/{a['id']}", headers=HDR).status_code == 409
    client.post(f"/api/automation/actions/{a['id']}/reject", json={"note": ""}, headers=HDR)
    b = client.post("/api/automation/actions", json=REQ, headers=HDR).json()            # still open: kept
    assert client.delete("/api/automation/actions?scope=finished", headers=HDR).json() == {"deleted": 1}
    ids = [x["id"] for x in client.get("/api/automation").json()["actions"]]
    assert ids == [b["id"]] and _kinds(db_session, a["id"]) == []
    login(client, "viewer", "Viewer@123")
    assert client.delete(f"/api/automation/actions/{b['id']}", headers=HDR).status_code == 403
