"""SMS / WhatsApp channels, on-call rotation and delivery, scheduled reports."""
from datetime import date, datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

from app.models.incident import Incident, NotificationChannel
from app.models.oncall import OnCallOverride, OnCallSchedule, ReportSchedule
from app.models.user import User
from app.services import notify, oncall
from app.services import scheduled_reports as sr
from tests.conftest import HDR
from tests.test_auth import login

SID = "AC" + "a" * 32
MSG = notify.Message(kind="opened", incident_id=5, severity="critical", title="db1 is down",
                     detail="No reply for 3 minutes.", status="open", opened_at="04 Dec 2026 10:00")


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())


# ── channels ──

def test_phone_channel_validation():
    assert notify.phones("+91 98765-43210; +1 (415) 555 0100") == ["+14155550100", "+919876543210"]
    with pytest.raises(notify.ChannelConfigError, match="country code"):
        notify.phones("9876543210")
    ok = notify.validate_config("sms", {"provider": "twilio", "account_sid": SID, "auth_token": "t",
                                        "from_number": "InfraPulse", "recipients": "+919876543210"})
    assert ok["from_number"] == "InfraPulse" and ok["recipients"] == ["+919876543210"]
    with pytest.raises(notify.ChannelConfigError, match="SID"):
        notify.validate_config("sms", {"account_sid": "x", "auth_token": "t", "from_number": "+1415", "recipients": "+919876543210"})
    w = notify.validate_config("whatsapp", {"provider": "meta", "phone_number_id": "1234567", "access_token": "EAAG",
                                            "template_name": "incident_alert", "recipients": ["+919876543210"]})
    assert w["template_lang"] == "en"
    with pytest.raises(notify.ChannelConfigError, match="at least one way"):
        notify.validate_config("oncall", {"schedule_id": 1, "email": False})
    assert notify.validate_config("oncall", {"schedule_id": "1", "who": "x", "sms_channel_id": "4"}) == {
        "schedule_id": 1, "who": "primary", "email": True, "sms_channel_id": 4, "whatsapp_channel_id": None}


def test_sms_and_whatsapp_requests(monkeypatch):
    calls = []

    class R:
        status_code = 201

        def json(self):
            return {}

    monkeypatch.setattr(notify.httpx, "post", lambda url, **kw: calls.append((url, kw)) or R())
    cfg = {"provider": "twilio", "account_sid": SID, "auth_token": "tok", "from_number": "+14155550100",
           "recipients": ["+919876543210", "+919876543211"]}
    assert notify.deliver("sms", cfg, MSG) is None
    assert len(calls) == 2 and calls[0][0].endswith(f"/Accounts/{SID}/Messages.json")
    assert calls[0][1]["data"]["To"] == "+919876543210" and "db1 is down" in calls[0][1]["data"]["Body"]
    assert len(calls[0][1]["data"]["Body"]) <= 320
    calls.clear()
    assert notify.deliver("whatsapp", {**cfg, "recipients": ["+919876543210"]}, MSG) is None
    assert calls[0][1]["data"]["To"] == "whatsapp:+919876543210"
    calls.clear()
    meta = {"provider": "meta", "phone_number_id": "123", "access_token": "EAAG", "template_name": "incident_alert",
            "template_lang": "en", "recipients": ["+919876543210"]}
    assert notify.deliver("whatsapp", meta, MSG) is None
    body = calls[0][1]["json"]
    assert body["to"] == "919876543210" and body["template"]["name"] == "incident_alert"
    assert "db1 is down" in body["template"]["components"][0]["parameters"][0]["text"]
    R.status_code = 400
    err = notify.deliver("sms", cfg, MSG, retries=0)
    assert err.startswith("2 of 2 failed") and "+919876543210" not in err      # numbers are shortened in errors


# ── rotation ──

def _sched(s, **kw):
    sch = OnCallSchedule(name=kw.pop("name", "Ops"), timezone=kw.pop("timezone", "Asia/Kolkata"), rotation=kw.pop("rotation", "weekly"),
                         handoff_hour=9, handoff_weekday=0, start_date=kw.pop("start_date", date(2026, 11, 30)),
                         members=kw.pop("members", [1, 2, 4]), created_at=datetime.now(timezone.utc), **kw)
    s.add(sch)
    s.flush()
    return sch


def ist(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=oncall.zone("Asia/Kolkata")).astimezone(timezone.utc)


def test_weekly_rotation_overrides_and_dst(db_session):
    with db_session() as s:
        sch = _sched(s)                                                   # Mon 30 Nov 2026, 09:00 IST
        assert oncall.on_call(s, sch, ist(2026, 12, 4, 10))["primary"] == 1
        assert oncall.on_call(s, sch, ist(2026, 12, 7, 8, 59))["primary"] == 1
        now = oncall.on_call(s, sch, ist(2026, 12, 7, 9))
        assert (now["primary"], now["secondary"]) == (2, 4) and now["shift_end"] == ist(2026, 12, 14, 9)
        assert oncall.on_call(s, sch, ist(2026, 12, 21, 9))["primary"] == 1   # wraps around
        assert oncall.on_call(s, sch, ist(2026, 11, 29, 9))["primary"] == 4   # before the start: counts back
        assert [x["user_id"] for x in oncall.upcoming(sch, ist(2026, 12, 4, 10), 4)] == [1, 2, 4, 1]
        s.add(OnCallOverride(schedule_id=sch.id, user_id=2, starts_at=ist(2026, 12, 4, 0), ends_at=ist(2026, 12, 5, 0), note="swap"))
        s.flush()
        cur = oncall.on_call(s, sch, ist(2026, 12, 4, 10))
        assert (cur["primary"], cur["secondary"]) == (2, 1) and cur["override"].note == "swap"
        assert oncall.on_call(s, sch, ist(2026, 12, 5, 1))["primary"] == 1
        # wall-clock hand-over survives a daylight-saving change (London, clocks go back 25 Oct 2026)
        lon = _sched(s, name="EU", timezone="Europe/London", rotation="daily", start_date=date(2026, 10, 24), members=[1, 2])
        at = lambda d, h: datetime(2026, 10, d, h, tzinfo=oncall.zone("Europe/London"))  # noqa: E731
        assert oncall.on_call(s, lon, at(26, 8))["primary"] == 2 and oncall.on_call(s, lon, at(26, 9))["primary"] == 1
        empty = _sched(s, name="Empty", members=[])
        assert oncall.on_call(s, empty)["primary"] is None and oncall.upcoming(empty) == []


def test_oncall_delivery(db_session, key):
    sent = []
    sender = lambda t, c, m, smtp: sent.append((t, c.get("recipients"), c.get("auth_token"))) or None  # noqa: E731
    with db_session() as s:
        sch = _sched(s, start_date=date(2020, 1, 6), members=[1], rotation="daily")
        s.get(User, 1).phone = "+919876543210"
        sms = NotificationChannel(name="Twilio SMS", type="sms", enabled=False, purpose="primary", min_severity="critical",
                                  notify_resolved=False, created_at=datetime.now(timezone.utc),
                                  config_enc=notify.encrypt_config({"provider": "twilio", "account_sid": SID, "auth_token": "tok",
                                                                    "from_number": "+14155550100", "recipients": []}))
        s.add(sms)
        s.flush()
        cfg = {"schedule_id": sch.id, "who": "primary", "email": True, "sms_channel_id": sms.id, "whatsapp_channel_id": None}
        assert oncall.deliver_via(s, "oncall", cfg, MSG, {"host": "x"}, sender) is None
        assert sent == [("email", ["admin@example.com"], None), ("sms", ["+919876543210"], "tok")]   # disabled provider still usable
        assert "no secondary" in oncall.deliver_via(s, "oncall", {**cfg, "who": "secondary"}, MSG, {}, sender)
        s.get(User, 1).phone = None
        sent.clear()
        assert oncall.deliver_via(s, "oncall", {**cfg, "email": False}, MSG, {}, sender) == "admin: admin has no phone number (Profile → Phone)."
        assert oncall.deliver_via(s, "oncall", {**cfg, "schedule_id": 999}, MSG, {}, sender).startswith("The on-call schedule")
        assert oncall.deliver_via(s, "slack", {"webhook_url": "u"}, MSG, None, sender) is None and sent[-1][0] == "slack"


# ── API ──

def test_oncall_api_channels_and_phones(client, db_session, key, monkeypatch):
    login(client, "admin", "Admin@123")
    body = {"name": "Primary ops", "timezone": "Asia/Kolkata", "rotation": "weekly", "handoff_hour": 9, "handoff_weekday": 0,
            "start_date": "2026-11-30", "members": [1, 2]}
    assert client.post("/api/oncall/schedules", json={**body, "timezone": "Mars/Base"}, headers=HDR).status_code == 422
    assert client.post("/api/oncall/schedules", json={**body, "members": [99]}, headers=HDR).status_code == 422
    sch = client.post("/api/oncall/schedules", json=body, headers=HDR).json()
    assert sch["primary"] in (1, 2) and len(sch["upcoming"]) == 6
    assert client.post("/api/oncall/schedules", json=body, headers=HDR).status_code == 409
    assert client.put("/api/oncall/users/2/phone", json={"phone": "98765"}, headers=HDR).status_code == 422
    assert client.put("/api/oncall/users/2/phone", json={"phone": "+91 98765 43210"}, headers=HDR).json()["phone"] == "+919876543210"

    ch = {"name": "On call", "type": "oncall", "min_severity": "critical", "config": {"schedule_id": 999, "email": True}}
    assert client.post("/api/alerts/channels", json=ch, headers=HDR).status_code == 422          # no such schedule
    assert client.post("/api/alerts/channels", json={**ch, "config": {"schedule_id": sch["id"], "sms_channel_id": 77}},
                       headers=HDR).status_code == 422                                            # no such SMS channel
    cid = client.post("/api/alerts/channels", json={**ch, "config": {"schedule_id": sch["id"], "email": True}}, headers=HDR).json()["id"]
    seen = []
    monkeypatch.setattr(notify, "deliver", lambda t, c, m, s=None, retries=1: seen.append((t, c["recipients"], retries)) or None)
    assert client.post(f"/api/alerts/channels/{cid}/test", headers=HDR).json() == {"ok": True, "error": None}
    assert seen[0][0] == "email" and seen[0][2] == 0 and seen[0][1][0].endswith("@example.com")
    r = client.delete(f"/api/oncall/schedules/{sch['id']}", headers=HDR)
    assert r.status_code == 409 and "On call" in r.json()["detail"]

    ov = {"user_id": 2, "starts_at": "2026-12-04T00:00:00Z", "ends_at": "2026-12-03T00:00:00Z"}
    assert client.post(f"/api/oncall/schedules/{sch['id']}/overrides", json=ov, headers=HDR).status_code == 422
    out = client.post(f"/api/oncall/schedules/{sch['id']}/overrides",
                      json={**ov, "starts_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
                            "ends_at": (datetime.now(timezone.utc) + timedelta(days=10)).isoformat(), "note": "covering"}, headers=HDR).json()
    assert out["primary"] == 2 and out["overrides"][0]["note"] == "covering"
    client.post("/api/auth/logout", headers=HDR)

    login(client, "viewer", "Viewer@123")
    d = client.get("/api/oncall").json()
    assert d["can_edit"] is False and d["schedules"][0]["name"] == "Primary ops"
    viewer = next(p for p in d["people"] if p["id"] == 2)
    assert viewer["phone"] == "+91•••••••210" and viewer["email"] == "" and viewer["has_phone"]
    assert client.post("/api/oncall/schedules", json={**body, "name": "x"}, headers=HDR).status_code == 403
    assert client.put("/api/profile/phone", json={"phone": "+14155550100"}, headers=HDR).json()["phone"] == "+14155550100"
    assert client.put("/api/profile/phone", json={"phone": ""}, headers=HDR).json()["phone"] == ""
    with db_session() as s:
        from app.models.audit import AuditEvent
        ev = [e for e in s.query(AuditEvent) if e.action == "user.phone"]
        assert len(ev) == 3 and "+14155550100" not in str([e.detail for e in ev])


# ── scheduled reports ──

def _report(**kw):
    return ReportSchedule(name=kw.pop("name", "Weekly ops"), enabled=True, frequency=kw.pop("frequency", "weekly"), hour=8,
                          weekday=kw.pop("weekday", 0), monthday=kw.pop("monthday", 1), timezone="Asia/Kolkata",
                          recipients=["ops@example.com"], table_names=[], sections=kw.pop("sections", list(sr.SECTION_IDS)),
                          attach_csv=True, last_status="", last_error="", created_at=datetime.now(timezone.utc), **kw)


def test_next_run_and_period():
    after = ist(2026, 12, 4, 10)                                         # a Friday
    assert sr.next_run(_report(frequency="daily"), after) == ist(2026, 12, 5, 8)
    assert sr.next_run(_report(frequency="daily"), ist(2026, 12, 4, 7)) == ist(2026, 12, 4, 8)
    assert sr.next_run(_report(), after) == ist(2026, 12, 7, 8)          # next Monday
    assert sr.next_run(_report(frequency="monthly", monthday=4), after) == ist(2027, 1, 4, 8)
    assert sr.next_run(_report(frequency="monthly", monthday=4), ist(2026, 12, 4, 8)) == ist(2027, 1, 4, 8)   # strictly after
    start, end = sr.period(_report(frequency="monthly", monthday=1), ist(2027, 1, 1, 8))
    assert (start, end) == (datetime(2026, 12, 1, 8), datetime(2027, 1, 1, 8))
    assert sr.period(_report(frequency="weekly"), ist(2026, 12, 7, 8))[0] == datetime(2026, 11, 30, 8)


DOC = {"totals": {"servers": 1, "coverage_avg": 97.5, "cpu_avg": 20.0, "cpu_peak": 91.0, "ram_avg": 40.0, "ram_peak": 60.0},
       "servers": [{"name": "<b>db1</b>", "location": "Pune", "status": "online", "samples": 100, "coverage_pct": 85.0,
                    "stats": {"cpu": {"avg": 20.0, "max": 91.0}, "ram": {"avg": 40.0, "max": 60.0}, "swap": {"avg": 1.0},
                              "temp": {"max": 55.0}}, "alert_count": 2}],
       "alerts": [{"time": "2026-12-03T10:00:00", "server": "db1", "label": "High CPU", "success": True}]}


def test_report_build_render_send_and_tick(db_session):
    mails = []
    mailer = lambda smtp, to, subject, text, body, files: mails.append((to, subject, text, body, files)) or None  # noqa: E731
    with db_session() as s:
        s.add_all([Incident(key="k1", rule="server_cpu", source="server", severity="critical", status="resolved", title="CPU on db1",
                            opened_at=ist(2026, 12, 3, 10), last_seen_at=ist(2026, 12, 3, 10), resolved_at=ist(2026, 12, 3, 10, 30)),
                   Incident(key="k2", rule="server_disk", source="server", severity="high", status="open", title="Disk <full>",
                            opened_at=ist(2026, 12, 6, 10), last_seen_at=ist(2026, 12, 6, 10)),
                   Incident(key="k3", rule="server_disk", source="server", severity="high", status="resolved", title="Old",
                            opened_at=ist(2026, 11, 1, 10), last_seen_at=ist(2026, 11, 1, 10), resolved_at=ist(2026, 11, 1, 11))])
        rep = _report()
        s.add(rep)
        s.commit()
        assert sr.run_one(s, rep, ist(2026, 12, 7, 8), doc_fn=lambda *a: DOC, mailer=mailer) is None
        to, subject, text, body, files = mails[0]
        assert to == ["ops@example.com"] and subject.startswith("Weekly ops: last 7 days")
        assert "&lt;b&gt;db1&lt;/b&gt;" in body and "Disk &lt;full&gt;" in body and "<b>db1</b>" not in body.replace("<b>&lt;", "")
        assert "2 opened (critical 1, high 1), 1 resolved, 1 open now" in text and "30 min" in text
        name, data, sub = files[0]
        assert name == "weekly-ops-20261207.csv" and sub == "csv"
        lines = data.decode("utf-8-sig").splitlines()
        assert lines[0].startswith("Server,Location") and lines[1].startswith("<b>db1</b>,Pune,online,100,85.0")
        assert rep.last_status == "ok"
        # incidents only: no server document is built, no CSV
        only = _report(name="Incidents", sections=["incidents"])
        only.attach_csv = False
        s.add(only)
        s.commit()
        called = []
        sr.run_one(s, only, ist(2026, 12, 7, 8), doc_fn=lambda *a: called.append(1), mailer=mailer)
        assert called == [] and mails[-1][4] == [] and "Servers" not in mails[-1][3]
        # a failure is recorded, not raised
        assert sr.run_one(s, rep, ist(2026, 12, 7, 8), doc_fn=lambda *a: 1 / 0, mailer=mailer) == "division by zero"
        assert rep.last_status == "error"
        s.delete(only)
        s.commit()

    import app.services.scheduled_reports as mod
    orig = mod.run_one
    ran = []
    mod.run_one = lambda db, s, now, **kw: ran.append(s.name)
    try:
        assert sr.tick(db_session, ist(2026, 12, 7, 9)) == 0                       # first sight: schedules the next run
        with db_session() as s:
            assert s.get(ReportSchedule, rep.id).next_run_at.replace(tzinfo=timezone.utc) == ist(2026, 12, 14, 8)
        assert sr.tick(db_session, ist(2026, 12, 14, 8, 1)) == 1 and ran == ["Weekly ops"]
        with db_session() as s:
            assert s.get(ReportSchedule, rep.id).next_run_at.replace(tzinfo=timezone.utc) == ist(2026, 12, 21, 8)
    finally:
        mod.run_one = orig


def test_report_schedule_api(client, db_session, monkeypatch):
    sentmail = []
    monkeypatch.setattr(sr, "server_document", lambda *a: DOC)
    monkeypatch.setattr(sr, "send_email", lambda *a: sentmail.append(a) or None)
    login(client, "admin", "Admin@123")
    body = {"name": "Daily", "frequency": "daily", "hour": 7, "recipients": ["Ops@Example.com", "ops@example.com"],
            "sections": ["summary", "nope"]}
    assert client.post("/api/report-schedules", json={**body, "recipients": ["bad"]}, headers=HDR).status_code == 422
    assert client.post("/api/report-schedules", json={**body, "sections": ["nope"]}, headers=HDR).status_code == 422
    r = client.post("/api/report-schedules", json=body, headers=HDR).json()
    assert r["recipients"] == ["ops@example.com"] and r["sections"] == ["summary"] and r["next_run_at"]
    assert client.post("/api/report-schedules", json=body, headers=HDR).status_code == 409
    out = client.post(f"/api/report-schedules/{r['id']}/send", headers=HDR).json()
    assert out["ok"] and out["schedule"]["last_status"] == "ok" and len(sentmail) == 1
    prev = client.get(f"/api/report-schedules/{r['id']}/preview")
    assert prev.status_code == 200 and "Daily" in prev.text and "default-src 'none'" in prev.headers["content-security-policy"]
    upd = client.put(f"/api/report-schedules/{r['id']}", json={**body, "enabled": False}, headers=HDR).json()
    assert upd["next_run_at"] is None
    client.post("/api/auth/logout", headers=HDR)
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/report-schedules").status_code == 403
