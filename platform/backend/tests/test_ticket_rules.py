"""Ticketing part 2: teams & auto-assign, notification matrix, escalations / reminders, business hours,
templates & recurring tickets, custom fields, tasks and time."""
from datetime import datetime, timedelta, timezone

import pytest

from app.models.incident import Incident, IncidentEvent, TicketEscalation, TicketSla, TicketTemplate
from app.services import ticket_rules as rules
from app.services import tickets as tk
from tests.conftest import HDR
from tests.test_auth import login

UTC = timezone.utc


@pytest.fixture
def mail(monkeypatch):
    sent = []
    monkeypatch.setattr(tk, "send_later", lambda iid, to, subject, body, label: sent.append(
        {"id": iid, "to": sorted(to), "subject": subject, "body": body, "label": label}))
    return sent


def new(client, **kw):
    body = {"title": "Printer jammed in ward 3", "ticket_type": "incident", "severity": "medium",
            "requester_name": "Asha", "requester_email": "asha@example.com", **kw}
    r = client.post("/api/incidents", json=body, headers=HDR)
    assert r.status_code == 201, r.text
    return r.json()


def team(client, **kw):
    body = {"name": "Helpdesk", "members": [1, 2, 4], "assign_mode": "round_robin", "lead_id": 1, **kw}
    r = client.post("/api/tickets/teams", json=body, headers=HDR)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_team_round_robin_and_rule_routing(client, mail):
    login(client, "admin", "Admin@123")
    hd = team(client)
    net = team(client, name="Network", members=[4], assign_mode="none", email="net@example.com")
    r = client.post("/api/tickets/assign-rules", json={"name": "Printers", "match_keyword": "printer, toner", "team_id": hd},
                    headers=HDR)
    assert r.status_code == 201
    client.post("/api/tickets/assign-rules", json={"name": "Network", "match_category": "Network", "team_id": net,
                                                   "position": 0}, headers=HDR)
    a, b, c = (new(client) for _ in range(3))
    assert [x["team"] for x in (a, b, c)] == ["Helpdesk"] * 3
    assert [x["assigned_to"] for x in (a, b, c)] == [1, 2, 4]                      # round-robin over members
    d = new(client, title="Switch down", category="Network")
    assert d["team"] == "Network" and d["assigned_to"] is None                      # team without auto-pick
    created = [m for m in mail if m["id"] == d["id"] and m["label"].startswith("Team")]
    assert created and "net@example.com" in created[0]["to"]                        # team mailbox + members
    ev = client.get(f"/api/incidents/{a['id']}").json()["events"][0]["message"]
    assert "Helpdesk" in ev and "rule 'Printers'" in ev
    # least busy
    client.put(f"/api/tickets/teams/{hd}", json={"name": "Helpdesk", "members": [1, 2, 4], "assign_mode": "least_busy"},
               headers=HDR)
    client.post(f"/api/incidents/{a['id']}/resolve", json={"note": "done"}, headers=HDR)
    assert new(client)["assigned_to"] == 1                                         # admin now has the fewest open
    # moving to a team picks someone from it
    r = client.post(f"/api/incidents/{d['id']}/team", json={"team_id": hd}, headers=HDR).json()
    assert r["team"] == "Helpdesk" and r["assigned_to"] in (1, 2, 4)


def test_notification_matrix_roles_and_notes(client, mail):
    login(client, "admin", "Admin@123")
    r = client.put("/api/tickets/notify", json={"created": {"recipients": ["requester", "role:user", "email:boss@example.com"]},
                                                "note": {"recipients": ["requester", "assignee", "watchers", "role:user"]}},
                   headers=HDR)
    assert r.status_code == 200 and r.json()["created"]["recipients"][1] == "role:user"
    assert client.put("/api/tickets/notify", json={"created": {"recipients": ["role:king"]}}, headers=HDR).status_code == 400
    t = new(client)
    staff = [m for m in mail if m["id"] == t["id"] and m["label"].startswith("Team")]
    assert staff[0]["to"] == ["boss@example.com", "otp@example.com", "viewer@example.com"]   # role:user = active users with it
    assert any(m["to"] == ["asha@example.com"] for m in mail)
    mail.clear()
    client.post(f"/api/incidents/{t['id']}/note", json={"message": "internal only"}, headers=HDR)
    assert mail and all("asha@example.com" not in m["to"] for m in mail)             # notes never reach the requester
    client.put("/api/tickets/notify", json={"resolved": {"recipients": ["requester"], "enabled": False}}, headers=HDR)
    mail.clear()
    client.post(f"/api/incidents/{t['id']}/resolve", json={"note": "fixed"}, headers=HDR)
    assert mail == []                                                                # event switched off


def test_escalations_warn_reassign_raise_and_remind(client, db_session, mail):
    login(client, "admin", "Admin@123")
    net = team(client, name="Tier 2", members=[4], assign_mode="round_robin")
    with db_session() as s:
        s.add(TicketSla(priority="medium", response_minutes=60, resolve_minutes=240))
        s.commit()
    r = client.post("/api/tickets/escalations", json={"name": "Warn before", "trigger": "response", "offset_minutes": -15,
                                                      "recipients": ["team_lead", "user:2"], "reassign_team_id": net,
                                                      "raise_priority": True}, headers=HDR)
    assert r.status_code == 201 and "due in 15 min" in r.json()["describe"]
    rem = client.post("/api/tickets/escalations", json={"name": "Nudge", "trigger": "idle", "offset_minutes": 30,
                                                        "recipients": ["assignee"]}, headers=HDR).json()
    t = new(client, assigned_to=1)
    now = datetime.now(UTC)
    with db_session() as s:
        assert rules.escalation_cycle(s, now) == 0
        assert rules.escalation_cycle(s, now + timedelta(minutes=46)) == 2           # warning + idle reminder
        inc = s.get(Incident, t["id"])
        assert inc.severity == "high" and inc.team_id == net and inc.assigned_to == 4
        assert rules.escalation_cycle(s, now + timedelta(minutes=50)) == 0           # each fires once
        s.add(IncidentEvent(incident_id=inc.id, at=now + timedelta(minutes=55), kind="note", message="still on it"))
        s.flush()
        assert rules.escalation_cycle(s, now + timedelta(minutes=90)) == 1           # idle again after new activity
        s.commit()
    subjects = [m["subject"] for m in mail if m["label"] in ("Escalation", "Reminder")]
    assert any("Escalation: Warn before" in x for x in subjects) and any("Reminder: Nudge" in x for x in subjects)
    assert client.delete(f"/api/tickets/escalations/{rem['id']}", headers=HDR).status_code == 204


def test_business_hours_sla(client, db_session):
    cal = {"enabled": True, "tz": "UTC", "days": [0, 1, 2, 3, 4], "start": "09:00", "end": "17:00", "holidays": ["2026-12-25"]}
    fri = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)                                    # Friday 16:00
    assert tk.add_business(fri, 120, cal) == datetime(2026, 12, 7, 10, 0, tzinfo=UTC)  # → Monday 10:00
    assert tk.add_business(datetime(2026, 12, 24, 16, 30, tzinfo=UTC), 60, cal) == datetime(2026, 12, 28, 9, 30, tzinfo=UTC)
    assert tk.business_minutes(fri, datetime(2026, 12, 7, 10, 0, tzinfo=UTC), cal) == 120
    login(client, "admin", "Admin@123")
    assert client.put("/api/tickets/hours", json={**cal, "end": "08:00"}, headers=HDR).status_code == 400
    assert client.put("/api/tickets/hours", json={**cal, "tz": "Mars/Base"}, headers=HDR).status_code == 400
    assert client.put("/api/tickets/hours", json=cal, headers=HDR).status_code == 200
    client.put("/api/tickets/sla", json=[{"priority": "low", "response_minutes": 60, "resolve_minutes": 480,
                                          "business_hours": True}], headers=HDR)
    with db_session() as s:
        inc = Incident(key="k", rule="ticket", source="ticket", severity="low", status="open", title="t", detail="",
                       opened_at=fri, last_seen_at=fri, sla_breached="")
        tk.apply_sla(s, inc, fri)
        assert tk.aware(inc.sla_response_due) == datetime(2026, 12, 4, 17, 0, tzinfo=UTC)
        assert tk.aware(inc.sla_resolve_due) == datetime(2026, 12, 7, 16, 0, tzinfo=UTC)


def test_custom_fields_templates_tasks_and_time(client, db_session, mail):
    login(client, "admin", "Admin@123")
    assert client.post("/api/tickets/fields", json={"key": "asset_tag", "label": "Asset tag", "required": True,
                                                    "ticket_type": "incident"}, headers=HDR).status_code == 201
    assert client.post("/api/tickets/fields", json={"key": "ward", "label": "Ward", "kind": "select",
                                                    "options": "ICU, OPD, Ward 3"}, headers=HDR).status_code == 201
    assert client.post("/api/tickets/fields", json={"key": "bad", "label": "x", "kind": "select", "options": "one"},
                       headers=HDR).status_code == 400
    r = client.post("/api/incidents", json={"title": "x", "ticket_type": "incident"}, headers=HDR)
    assert r.status_code == 400 and "Asset tag" in r.text                            # required
    r = client.post("/api/incidents", json={"title": "x", "ticket_type": "incident", "custom": {"asset_tag": "A1", "ward": "Roof"}},
                    headers=HDR)
    assert r.status_code == 400 and "Ward" in r.text
    tpl = client.post("/api/tickets/templates", json={"name": "New joiner", "ticket_type": "service_request",
                                                      "title": "Onboard {date}", "tasks": ["Laptop", "Email account"],
                                                      "custom": {"ward": "ICU"}}, headers=HDR).json()
    t = new(client, ticket_type="service_request", template_id=tpl["id"], custom={"ward": "ICU"})
    d = client.get(f"/api/incidents/{t['id']}").json()
    assert [x["title"] for x in d["tasks"]] == ["Laptop", "Email account"] and d["incident"]["custom"] == {"ward": "ICU"}
    task = d["tasks"][0]["id"]
    assert client.patch(f"/api/incidents/tasks/{task}", json={"done": True}, headers=HDR).status_code == 200
    assert client.post(f"/api/incidents/{t['id']}/time", json={"minutes": 45, "note": "imaging"}, headers=HDR).json() == {"time_spent": 45}
    d = client.get(f"/api/incidents/{t['id']}").json()
    assert d["tasks"][0]["done"] and d["tasks"][0]["done_by"] == "admin" and d["incident"]["time_spent"] == 45
    assert client.delete(f"/api/incidents/time/{d['time_logs'][0]['id']}", headers=HDR).status_code == 204
    assert client.patch(f"/api/incidents/{t['id']}", json={"custom": {"ward": "OPD"}}, headers=HDR).json()["custom"] == {"ward": "OPD"}
    # recurring
    first = datetime.now(UTC) - timedelta(minutes=1)
    rec = client.post("/api/tickets/templates", json={"name": "Weekly backup check", "ticket_type": "task", "title": "Check backups {date}",
                                                      "repeat": "weekly", "next_run_at": first.isoformat(), "tasks": ["NAS"]},
                      headers=HDR).json()
    with db_session() as s:
        ids = rules.template_cycle(s, datetime.now(UTC))
        assert len(ids) == 1
        inc = s.get(Incident, ids[0])
        assert inc.ticket_type == "task" and inc.title.startswith("Check backups ") and inc.created_by == 1
        assert tk.aware(s.get(TicketTemplate, rec["id"]).next_run_at) > datetime.now(UTC) + timedelta(days=6)
        assert rules.template_cycle(s, datetime.now(UTC)) == []
        s.commit()
    assert client.post(f"/api/tickets/templates/{tpl['id']}/run", headers=HDR).status_code == 200


def test_monitoring_incidents_follow_rules(client, db_session):
    from app.services.incident_engine import _auto_assign
    login(client, "admin", "Admin@123")
    hd = team(client, name="NOC", members=[2], assign_mode="round_robin")
    client.post("/api/tickets/assign-rules", json={"name": "Servers", "match_source": "monitoring", "team_id": hd}, headers=HDR)
    with db_session() as s:
        now = datetime.now(UTC)
        inc = Incident(key="server:x:cpu", rule="server_cpu", source="server", severity="high", status="open", title="CPU",
                       detail="", opened_at=now, last_seen_at=now, sla_breached="")
        s.add(inc)
        s.flush()
        _auto_assign(s, inc, now)
        assert inc.team_id == hd and inc.assigned_to == 2
    assert client.get("/api/tickets/meta").json()["teams"][0]["members"] == [{"id": 2, "username": "viewer"}]


def test_settings_are_admin_only(client):
    login(client, "viewer", "Viewer@123")
    for path, body in [("/api/tickets/teams", {"name": "x"}), ("/api/tickets/escalations", {"name": "x", "trigger": "idle"}),
                       ("/api/tickets/templates", {"name": "x"}), ("/api/tickets/fields", {"key": "x", "label": "x"})]:
        assert client.post(path, json=body, headers=HDR).status_code == 403
    assert client.put("/api/tickets/notify", json={}, headers=HDR).status_code == 403


def test_stats_for_charts(client, db_session):
    login(client, "admin", "Admin@123")
    a, b = new(client), new(client, ticket_type="service_request", severity="high")
    client.post(f"/api/incidents/{a['id']}/resolve", json={"note": "ok"}, headers=HDR)
    st = client.get("/api/tickets/stats?days=7").json()
    assert len(st["days"]) == 7 and st["days"][-1] == datetime.now(UTC).date().isoformat()
    assert st["opened_by_type"]["incident"][-1] == 1 and st["opened_by_type"]["service_request"][-1] == 1
    assert st["resolved"][-1] == 1 and st["backlog"][-1] == 1
    assert st["active"]["total"] == 1 and st["active"]["by_priority"] == {"high": 1} and st["active"]["by_status"] == {"new": 1}
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/tickets/stats").status_code == 200
