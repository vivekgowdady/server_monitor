"""Ticketing: create, workflow, SLA, replies / emails, links, merge, attachments, bulk, views, report, CSAT."""
import base64
from datetime import datetime, timedelta, timezone

import pytest

from app.models.incident import Incident, IncidentEvent, TicketSla
from app.services import tickets as tk
from tests.conftest import HDR
from tests.test_auth import login

NOW = datetime.now(timezone.utc)


@pytest.fixture
def mail(monkeypatch):
    sent = []
    monkeypatch.setattr(tk, "send_later", lambda iid, to, subject, body, label: sent.append(
        {"id": iid, "to": to, "subject": subject, "body": body, "label": label}))
    return sent


@pytest.fixture
def sla(db_session):
    with db_session() as s:
        s.add_all([TicketSla(priority="critical", response_minutes=15, resolve_minutes=240),
                   TicketSla(priority="high", response_minutes=60, resolve_minutes=480),
                   TicketSla(priority="medium", response_minutes=240, resolve_minutes=1440)])
        s.commit()


def new(client, **kw):
    body = {"title": "Laptop for new nurse", "ticket_type": "service_request", "severity": "medium",
            "requester_name": "Asha", "requester_email": "asha@example.com", "detail": "Needs a laptop by Monday", **kw}
    r = client.post("/api/incidents", json=body, headers=HDR)
    assert r.status_code == 201, r.text
    return r.json()


def test_create_sets_type_sla_and_emails_requester(client, sla, mail):
    login(client, "admin", "Admin@123")
    t = new(client, tags=["Hardware", "laptop", "hardware"])
    assert (t["ticket_type"], t["ticket_status"], t["manual"], t["tags"]) == ("service_request", "new", True, ["hardware", "laptop"])
    assert t["sla"]["response"]["state"] == "running" and t["sla"]["resolve"]["minutes_left"] > 1400
    assert t["created_by"] == "admin" and t["rule_label"] == "Service request"
    assert mail and mail[0]["to"] == ["asha@example.com"] and "received" in mail[0]["subject"]
    # Viewers can see and work tickets people create.
    login(client, "viewer", "Viewer@123")
    assert client.get(f"/api/incidents/{t['id']}").status_code == 200


def test_validation(client):
    login(client, "admin", "Admin@123")
    for body, msg in [({"title": "x", "ticket_type": "bug"}, "Type"), ({"title": "x", "severity": "urgent"}, "Priority"),
                      ({"title": "x", "requester_email": "nope"}, "email"), ({"title": ""}, "title")]:
        r = client.post("/api/incidents", json=body, headers=HDR)
        assert r.status_code == 422 and msg.lower() in r.text.lower(), (body, r.text)


def test_workflow_and_sla_pause(client, sla, mail, db_session):
    login(client, "admin", "Admin@123")
    t = new(client)
    tid = t["id"]
    due0 = datetime.fromisoformat(t["sla"]["resolve"]["due"])

    def status(s, note=""):
        r = client.post(f"/api/incidents/{tid}/status", json={"status": s, "note": note}, headers=HDR)
        return r

    r = status("in_progress")
    assert r.status_code == 200 and r.json()["ticket_status"] == "in_progress" and r.json()["assignee"] == "admin"
    assert r.json()["sla"]["response"]["state"] == "met"
    assert status("in_progress").status_code == 400                     # already there
    r = status("pending", "Waiting for the supplier")
    assert r.json()["sla"]["resolve"]["state"] == "paused"
    with db_session() as s:                                               # pretend it was pending for 2 hours
        inc = s.get(Incident, tid)
        inc.sla_paused_at = datetime.now(timezone.utc) - timedelta(hours=2)
        s.commit()
    r = status("in_progress")
    moved = datetime.fromisoformat(r.json()["sla"]["resolve"]["due"]) - due0
    assert timedelta(hours=1, minutes=59) < moved < timedelta(hours=2, minutes=1)
    r = status("resolved", "Laptop handed over")
    assert r.json()["ticket_status"] == "resolved" and r.json()["sla"]["resolve"]["state"] == "met"
    assert any("resolved" in m["subject"] and "/csat/" in m["body"] for m in mail)
    r = status("open")                                                    # people's tickets can be reopened
    assert r.json()["ticket_status"] == "open" and r.json()["resolved_at"] is None
    r = status("closed")
    assert r.json()["ticket_status"] == "closed"
    assert status("open").status_code == 400                              # closed is final
    assert client.patch(f"/api/incidents/{tid}", json={"title": "x"}, headers=HDR).status_code == 400


def test_monitoring_incident_cannot_be_reopened_or_retitled(client, db_session):
    with db_session() as s:
        s.add(Incident(id=50, key="server:m:cpu", rule="server_cpu", source="server", severity="high", status="resolved",
                       title="CPU", detail="d", opened_at=NOW - timedelta(hours=1), last_seen_at=NOW, resolved_at=NOW))
        s.commit()
    login(client, "admin", "Admin@123")
    r = client.post("/api/incidents/50/status", json={"status": "open"}, headers=HDR)
    assert r.status_code == 400 and "reopen by themselves" in r.text
    assert client.patch("/api/incidents/50", json={"title": "x"}, headers=HDR).status_code == 400
    r = client.patch("/api/incidents/50", json={"category": "Network", "tags": "core"}, headers=HDR)
    assert r.status_code == 200 and r.json()["category"] == "Network" and r.json()["ticket_type"] == "incident"


def test_edit_priority_recomputes_sla(client, sla):
    login(client, "admin", "Admin@123")
    t = new(client)
    r = client.patch(f"/api/incidents/{t['id']}", json={"severity": "critical", "category": "Hardware"}, headers=HDR)
    j = r.json()
    assert j["severity"] == "critical" and j["sla"]["resolve"]["minutes_left"] < 241
    d = client.get(f"/api/incidents/{t['id']}").json()
    assert any(e["kind"] == "updated" and "priority" in e["message"] for e in d["events"])


def test_reply_needs_requester_and_counts_as_response(client, sla, mail):
    login(client, "admin", "Admin@123")
    t = new(client, requester_email="")
    assert client.post(f"/api/incidents/{t['id']}/reply", json={"message": "hi"}, headers=HDR).status_code == 400
    t = new(client)
    mail.clear()
    assert client.post(f"/api/incidents/{t['id']}/reply", json={"message": "On its way"}, headers=HDR).status_code == 200
    j = client.get(f"/api/incidents/{t['id']}").json()
    assert j["incident"]["sla"]["response"]["state"] == "met" and j["incident"]["ticket_status"] == "new"
    assert mail[0]["to"] == ["asha@example.com"] and "On its way" in mail[0]["body"]


def test_change_needs_approval(client, sla, mail):
    login(client, "admin", "Admin@123")
    c = new(client, ticket_type="change", title="Upgrade core switch firmware")
    assert c["approval"] == "pending"
    r = client.post(f"/api/incidents/{c['id']}/status", json={"status": "in_progress"}, headers=HDR)
    assert r.status_code == 400 and "approval" in r.text
    login(client, "viewer", "Viewer@123")
    assert client.post(f"/api/incidents/{c['id']}/approval", json={"decision": "approve"}, headers=HDR).status_code == 403
    login(client, "admin", "Admin@123")
    r = client.post(f"/api/incidents/{c['id']}/approval", json={"decision": "approve", "note": "Sunday 2am"}, headers=HDR)
    assert r.json()["approval"] == "approved" and r.json()["approved_by"] == "admin"
    assert client.post(f"/api/incidents/{c['id']}/status", json={"status": "in_progress"}, headers=HDR).status_code == 200


def test_links_merge_and_watchers(client, sla, mail):
    login(client, "admin", "Admin@123")
    a, b = new(client, title="Printer jam ward 3"), new(client, title="Ward 3 printer not printing", requester_email="ravi@example.com")
    p = new(client, ticket_type="problem", title="Ward 3 printer driver")
    assert client.post(f"/api/incidents/{a['id']}/links", json={"other_id": b["id"], "kind": "caused_by"}, headers=HDR).status_code == 400
    assert client.post(f"/api/incidents/{a['id']}/links", json={"other_id": p["id"], "kind": "caused_by"}, headers=HDR).status_code == 201
    assert client.post(f"/api/incidents/{p['id']}/links", json={"other_id": a["id"], "kind": "related"}, headers=HDR).status_code == 409
    links = client.get(f"/api/incidents/{p['id']}").json()["links"]
    assert links[0]["label"] == "Causes" and links[0]["ticket"]["id"] == a["id"]
    client.post(f"/api/incidents/{b['id']}/watch", json={"user_id": 2, "watching": True}, headers=HDR)
    r = client.post(f"/api/incidents/{b['id']}/merge", json={"into_id": a["id"]}, headers=HDR)
    assert r.json()["ticket_status"] == "resolved" and r.json()["merged_into"] == a["id"]
    target = client.get(f"/api/incidents/{a['id']}").json()
    assert [w["username"] for w in target["watchers"]] == ["viewer"]
    assert any(e["kind"] == "merged" for e in target["events"])


def test_attachments(client, sla):
    login(client, "admin", "Admin@123")
    t = new(client)
    data = base64.b64encode(b"<html><script>alert(1)</script></html>").decode()
    r = client.post(f"/api/incidents/{t['id']}/attachments", json={"filename": "../evil.html", "content_type": "text/html", "data": data}, headers=HDR)
    assert r.status_code == 201 and r.json()["filename"] == ".._evil.html"
    aid = r.json()["id"]
    d = client.get(f"/api/attachments/{aid}")      # wrong path
    assert d.status_code == 404
    d = client.get(f"/api/incidents/attachments/{aid}")
    assert d.status_code == 200 and d.headers["content-type"] == "application/octet-stream"
    assert d.headers["content-disposition"].startswith("attachment;") and d.content.startswith(b"<html>")
    assert client.post(f"/api/incidents/{t['id']}/attachments", json={"filename": "x", "data": "!!notbase64"}, headers=HDR).status_code == 400
    login(client, "viewer", "Viewer@123")
    assert client.delete(f"/api/incidents/attachments/{aid}", headers=HDR).status_code == 403
    login(client, "admin", "Admin@123")
    assert client.delete(f"/api/incidents/attachments/{aid}", headers=HDR).status_code == 204


def test_list_filters_and_bulk(client, sla, mail):
    login(client, "admin", "Admin@123")
    a = new(client, title="VPN for doctor", tags="vpn", category="Access")
    b = new(client, ticket_type="task", title="Replace UPS battery", severity="high")
    new(client, ticket_type="problem", title="Recurring Wi-Fi drops")

    def ids(qs):
        return sorted(i["id"] for i in client.get(f"/api/incidents?{qs}").json()["items"])

    assert ids("type=task") == [b["id"]]
    assert ids("tag=vpn") == [a["id"]] and ids("category=Access") == [a["id"]]
    assert ids(f"q=%23{b['id']}") == [b["id"]] and ids("q=asha") != []
    r = client.post("/api/incidents/bulk", json={"ids": [a["id"], b["id"]], "action": "assign", "value": 2}, headers=HDR)
    assert r.json()["done"] == 2
    assert ids("assignee=2") == sorted([a["id"], b["id"]])
    r = client.post("/api/incidents/bulk", json={"ids": [a["id"], b["id"]], "action": "status", "value": "on_hold"}, headers=HDR)
    assert r.json()["done"] == 2 and ids("status=on_hold") == sorted([a["id"], b["id"]])
    s = client.get("/api/incidents/summary").json()
    assert s["by_type"]["task"] == 1 and s["by_status"]["on_hold"] == 2
    assert client.post("/api/incidents/bulk", json={"ids": [a["id"]], "action": "explode"}, headers=HDR).status_code == 400


def test_sla_cycle_breaches_once_and_autocloses(db_session):
    with db_session() as s:
        s.add_all([
            Incident(id=60, key="ticket:a", rule="ticket", source="ticket", severity="high", status="open", title="late",
                     detail="", opened_at=NOW - timedelta(hours=2), last_seen_at=NOW, ticket_type="task",
                     sla_response_due=NOW - timedelta(hours=1), sla_resolve_due=NOW + timedelta(hours=5), sla_breached=""),
            Incident(id=61, key="ticket:b", rule="ticket", source="ticket", severity="high", status="acknowledged",
                     stage="pending", title="paused", detail="", opened_at=NOW - timedelta(days=2), last_seen_at=NOW,
                     acknowledged_at=NOW - timedelta(days=2), sla_resolve_due=NOW - timedelta(hours=1),
                     sla_paused_at=NOW - timedelta(hours=3), sla_breached=""),
            Incident(id=62, key="ticket:c", rule="ticket", source="ticket", severity="low", status="resolved", title="old",
                     detail="", opened_at=NOW - timedelta(days=9), last_seen_at=NOW, resolved_at=NOW - timedelta(days=4),
                     sla_breached=""),
        ])
        s.commit()
        out = tk.sla_cycle(s, NOW)
        assert [(b.incident_id, b.kind) for b in out] == [(60, "response")]        # paused ticket isn't breached
        assert tk.sla_cycle(s, NOW) == []                                          # only once
        assert s.get(Incident, 62).closed_at is not None
        s.commit()
        assert s.query(IncidentEvent).filter_by(incident_id=60, kind="sla_breached").count() == 1


def test_settings_views_report_and_csat(client, sla, mail, db_session):
    login(client, "viewer", "Viewer@123")
    assert client.post("/api/tickets/categories", json={"name": "Hardware"}, headers=HDR).status_code == 403
    login(client, "admin", "Admin@123")
    assert client.post("/api/tickets/categories", json={"name": "Hardware", "default_assignee": 2}, headers=HDR).status_code == 201
    assert client.post("/api/tickets/categories", json={"name": "Hardware"}, headers=HDR).status_code == 409
    assert client.post("/api/tickets/canned", json={"title": "Thanks", "body": "Thanks, we're on it."}, headers=HDR).status_code == 201
    r = client.put("/api/tickets/sla", json=[{"priority": "low", "response_minutes": 600, "resolve_minutes": 5000}], headers=HDR)
    assert r.status_code == 200
    assert client.put("/api/tickets/settings", json={"autoclose_days": 7}, headers=HDR).status_code == 200
    assert client.post("/api/tickets/views", json={"name": "My open", "filters": {"assignee": "me", "evil": "x"}}, headers=HDR).status_code == 201
    m = client.get("/api/tickets/meta").json()
    assert m["autoclose_days"] == 7 and m["categories"][0]["name"] == "Hardware" and m["canned"][0]["title"] == "Thanks"
    assert m["views"][0]["filters"] == {"assignee": "me"}
    assert [x for x in m["sla"] if x["priority"] == "low"][0]["resolve_minutes"] == 5000

    t = new(client, category="Hardware")
    assert t["assigned_to"] == 2                                                  # category's default assignee
    client.post(f"/api/incidents/{t['id']}/resolve", json={"note": "done"}, headers=HDR)
    with db_session() as s:
        token = s.get(Incident, t["id"]).csat_token
    assert token
    client.post("/api/auth/logout", headers=HDR)
    pub = client.get(f"/api/tickets/csat/{token}")
    assert pub.status_code == 200 and pub.json()["title"] == t["title"] and "requester_email" not in pub.json()
    assert client.post(f"/api/tickets/csat/{token}", json={"score": 6}, headers=HDR).status_code == 422
    assert client.post(f"/api/tickets/csat/{token}", json={"score": 5, "comment": "Fast!"}, headers=HDR).status_code == 200
    assert client.get("/api/tickets/csat/not-a-token").status_code == 404

    login(client, "admin", "Admin@123")
    rep = client.get("/api/tickets/report?days=7").json()
    assert rep["total"] == 1 and rep["csat"]["avg"] == 5.0 and rep["sla"]["resolve_pct"] == 100.0
    assert [x for x in rep["by_type"] if x["type"] == "service_request"][0]["resolved"] == 1
    assert len(rep["series"]) == 8
