"""Browser push, phone-call channels, and acknowledging incidents by text reply."""
from datetime import datetime, timezone
from urllib.parse import urlencode

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.api.hooks import twilio_signature
from app.models.incident import Incident, IncidentEvent, NotificationChannel, PushSubscription
from app.models.user import User
from app.services import notify, oncall, push
from tests.conftest import HDR

SID = "AC" + "0" * 32


@pytest.fixture(autouse=True)
def encryption_key(monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())


def _login(client, user="admin", pw="Admin@123"):
    assert client.post("/api/auth/login", json={"username": user, "password": pw}, headers=HDR).status_code == 200


# ── push ──

def test_vapid_keys_are_made_once(db_session):
    with db_session() as db:
        pub1, priv1 = push.vapid_keys(db)
        pub2, priv2 = push.vapid_keys(db)
    assert pub1 == pub2 and priv1 == priv2 and priv1.startswith("-----BEGIN PRIVATE KEY")
    assert len(pub1) == 87          # 65-byte uncompressed P-256 point, base64url without padding


def test_subscribe_test_and_unsubscribe(client, db_session, monkeypatch):
    _login(client)
    key = client.get("/api/push/key").json()["public_key"]
    assert key
    sub = {"endpoint": "https://push.example.com/abc", "keys": {"p256dh": "BPk", "auth": "xyz"}}
    assert client.post("/api/push/subscribe", json=sub, headers=HDR).status_code == 201
    assert client.post("/api/push/subscribe", json=sub, headers=HDR).status_code == 201   # same device: updated, not duplicated
    assert len(client.get("/api/push/devices").json()) == 1
    assert client.post("/api/push/subscribe", json={"endpoint": "http://x", "keys": {}}, headers=HDR).status_code == 400

    sent = []
    monkeypatch.setattr(push, "_webpush", lambda s, payload, priv, contact: sent.append((s.endpoint, payload)))
    monkeypatch.setattr(push.send_to_users, "__defaults__", ("/", "", push._webpush))
    assert client.post("/api/push/test", headers=HDR).json() == {"sent": 1}
    assert sent[0][0] == "https://push.example.com/abc" and "InfraPulse test" in sent[0][1]

    assert client.post("/api/push/unsubscribe", json={"endpoint": sub["endpoint"]}, headers=HDR).json() == {"removed": True}
    assert client.get("/api/push/devices").json() == []


def test_gone_subscriptions_are_removed(db_session):
    class Gone(Exception):
        response = type("R", (), {"status_code": 410})()

    def sender(*_a):
        raise Gone("gone")
    with db_session() as db:
        db.add(PushSubscription(user_id=1, endpoint="https://p/1", p256dh="k", auth="a",
                                created_at=datetime.now(timezone.utc)))
        db.flush()
        assert push.send_to_users(db, [1], "t", "b", sender=sender) == (0, [])
        assert db.scalars(select(PushSubscription)).all() == []


def test_push_channel_reports_when_nobody_subscribed(db_session):
    m = notify.Message(kind="opened", incident_id=5, severity="high", title="Disk full", detail="d", status="open",
                       opened_at="now")
    with db_session() as db:
        err = oncall.deliver_via(db, "push", {"user_ids": "all"}, m, None)
    assert "turned on notifications" in err


def test_push_channel_config():
    assert notify.validate_config("push", {}) == {"user_ids": "all"}
    assert notify.validate_config("push", {"user_ids": ["2", 1, "2"]}) == {"user_ids": [1, 2]}
    with pytest.raises(notify.ChannelConfigError):
        notify.validate_config("push", {"user_ids": ["x"]})


# ── voice ──

def test_voice_channel_validates_and_calls(monkeypatch):
    with pytest.raises(notify.ChannelConfigError):
        notify.validate_config("voice", {"recipients": "+919876543210", "account_sid": "bad", "auth_token": "t",
                                         "from_number": "+14155550100"})
    cfg = notify.validate_config("voice", {"recipients": "+91 98765 43210", "account_sid": SID, "auth_token": "t",
                                           "from_number": "+14155550100", "repeat": 9})
    assert cfg["recipients"] == ["+919876543210"] and cfg["repeat"] == 3

    calls = []

    class R:
        status_code = 201

    monkeypatch.setattr(notify.httpx, "post", lambda url, **kw: calls.append((url, kw["data"])) or R())
    m = notify.Message(kind="opened", incident_id=42, severity="critical", title="Server <db1> offline",
                       detail="", status="open", opened_at="now")
    assert notify.deliver("voice", cfg, m) is None
    url, data = calls[0]
    assert url.endswith(f"/Accounts/{SID}/Calls.json") and data["To"] == "+919876543210"
    assert "number 42" in data["Twiml"] and "<db1>" not in data["Twiml"] and data["Twiml"].count("<Say") == 3


# ── acknowledge by text reply ──

def _channel_and_incident(db_session, phone="+919876543210", user_id=1):
    with db_session() as db:
        ch = NotificationChannel(name="SMS", type="sms", enabled=True, created_at=datetime.now(timezone.utc),
                                 config_enc=notify.encrypt_config({"provider": "twilio", "recipients": [phone],
                                                                   "account_sid": SID, "auth_token": "tok",
                                                                   "from_number": "+14155550100"}))
        inc = Incident(key="k1", rule="server_offline", source="server", severity="high", status="open",
                       title="srv1 offline", detail="", opened_at=datetime.now(timezone.utc),
                       last_seen_at=datetime.now(timezone.utc))
        db.add_all([ch, inc])
        db.get(User, user_id).phone = phone
        db.commit()
        return ch.id, inc.id


def _post_reply(client, ch_id, body, phone="+919876543210", token="tok"):
    params = {"From": phone, "Body": body, "To": "+14155550100"}
    url = f"http://testserver/api/hooks/twilio/{ch_id}"
    return client.post(f"/api/hooks/twilio/{ch_id}", content=urlencode(params),
                       headers={"Content-Type": "application/x-www-form-urlencoded",
                                "X-Twilio-Signature": twilio_signature(token, url, params)})


def test_reply_acknowledges_then_resolves(client, db_session):
    ch, iid = _channel_and_incident(db_session)
    r = _post_reply(client, ch, f"ack {iid}")
    assert r.status_code == 200 and f"Incident {iid} acknowledged" in r.text
    r = _post_reply(client, ch, f"RESOLVE #{iid} restarted the service")
    assert f"Incident {iid} resolved" in r.text
    with db_session() as db:
        inc = db.get(Incident, iid)
        kinds = [e.kind for e in db.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == iid))]
    assert inc.status == "resolved" and inc.acknowledged_by == 1 and inc.resolution == "restarted the service"
    assert "acknowledged" in kinds


def test_reply_needs_valid_signature(client, db_session):
    ch, iid = _channel_and_incident(db_session)
    assert _post_reply(client, ch, f"ACK {iid}", token="wrong").status_code == 403
    with db_session() as db:
        assert db.get(Incident, iid).status == "open"


def test_reply_from_unknown_number_or_without_command(client, db_session):
    ch, iid = _channel_and_incident(db_session)
    assert "isn't linked" in _post_reply(client, ch, f"ACK {iid}", phone="+15550000000").text
    assert "Reply ACK" in _post_reply(client, ch, "hello").text
    assert "wasn't found" in _post_reply(client, ch, "ACK 99999").text
