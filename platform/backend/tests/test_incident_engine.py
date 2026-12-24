"""Incident engine decision logic (run_cycle / dispatch) on SQLite."""
import hashlib
import hmac
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.models.incident import (
    Incident, IncidentEvent, IncidentRule, MaintenanceWindow, NotificationChannel, NotificationLog,
)
from app.services import incident_engine as eng
from app.services import notify

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
KEY = "server:machine_a:offline"


def cond(active=True, key=KEY, rule="server_offline", muted=False, value=None):
    return eng.Condition(key=key, rule=rule, source="server", title=f"Problem {key}", detail="d",
                         active=active, muted=muted, value=value, server_table="machine_a")


def cycle(db, conds, now, s=None, ok=("server", "dvr", "dbmon")):
    out = eng.run_cycle(db, {c.key: c for c in conds}, set(ok), now, s or eng.EngineSettings())
    db.commit()
    return out


def incidents(db):
    return db.scalars(select(Incident).order_by(Incident.id)).all()


@pytest.fixture
def db(db_session):
    with db_session() as s:
        yield s


def test_opens_once_and_dedups(db):
    assert [o.kind for o in cycle(db, [cond()], T0)] == ["opened"]
    assert cycle(db, [cond()], T0 + timedelta(minutes=1)) == []
    assert len(incidents(db)) == 1 and incidents(db)[0].severity == "critical"


def test_must_hold_for_minutes(db):
    k = "server:machine_a:cpu"
    for m in (0, 2, 4):
        assert cycle(db, [cond(key=k, rule="server_cpu", value=95)], T0 + timedelta(minutes=m)) == []
    out = cycle(db, [cond(key=k, rule="server_cpu", value=97)], T0 + timedelta(minutes=5))
    assert [o.kind for o in out] == ["opened"] and incidents(db)[0].peak_value == 97


def test_dip_restarts_the_clock(db):
    k = "server:machine_a:cpu"
    cycle(db, [cond(key=k, rule="server_cpu")], T0)
    cycle(db, [cond(key=k, rule="server_cpu", active=False)], T0 + timedelta(minutes=3))
    assert cycle(db, [cond(key=k, rule="server_cpu")], T0 + timedelta(minutes=6)) == []
    assert incidents(db) == []


def test_auto_resolves_and_announces_recovery_only_if_opening_was_announced(db):
    cycle(db, [cond()], T0)
    incidents(db)[0].notified_at = T0
    db.commit()
    out = cycle(db, [cond(active=False)], T0 + timedelta(minutes=2))
    assert [o.kind for o in out] == ["resolved"]
    inc = incidents(db)[0]
    assert inc.status == "resolved" and inc.resolved_by is None and "Recovered" in inc.resolution


def test_manual_resolve_does_not_reopen_until_condition_clears(db):
    cycle(db, [cond()], T0)
    eng.resolve(db, incidents(db)[0], T0 + timedelta(minutes=1), "fixed by hand", user_id=1)
    db.commit()
    assert cycle(db, [cond()], T0 + timedelta(minutes=2)) == []
    cycle(db, [cond(active=False)], T0 + timedelta(minutes=3))
    out = cycle(db, [cond()], T0 + timedelta(minutes=4))
    assert [o.kind for o in out] == ["opened"] and len(incidents(db)) == 2


def test_unknown_changes_nothing(db):
    cycle(db, [cond()], T0)
    assert cycle(db, [cond(active=None)], T0 + timedelta(minutes=5)) == []
    assert incidents(db)[0].status == "open"


def test_removed_subject_closes_but_failed_source_does_not(db):
    cycle(db, [cond()], T0)
    cycle(db, [], T0 + timedelta(minutes=1), ok=("dvr",))     # server collector failed this cycle
    assert incidents(db)[0].status == "open"
    cycle(db, [], T0 + timedelta(minutes=2))                  # server deleted / rule turned off
    assert incidents(db)[0].status == "resolved" and "no longer monitored" in incidents(db)[0].resolution


def test_disabled_rule_opens_nothing(db):
    db.get(IncidentRule, "server_offline").enabled = False
    db.commit()
    assert cycle(db, [cond()], T0) == [] and incidents(db) == []


def test_muted_is_recorded_silently_then_announced_when_unmuted(db):
    assert cycle(db, [cond(muted=True)], T0) == []
    assert incidents(db)[0].suppressed == "muted"
    out = cycle(db, [cond(muted=False)], T0 + timedelta(minutes=1))
    assert [o.kind for o in out] == ["opened"] and incidents(db)[0].suppressed is None


def test_maintenance_window_suppresses_until_it_ends(db):
    w = MaintenanceWindow(title="Patch", starts_at=T0 - timedelta(minutes=5), ends_at=T0 + timedelta(minutes=30),
                          scope="server", server_table="machine_a", created_at=T0)
    db.add(w)
    db.commit()
    assert cycle(db, [cond()], T0, eng.load_settings(db, T0)) == []
    assert incidents(db)[0].suppressed == "maintenance"
    assert not eng.in_maintenance([w], server_table="machine_b")
    later = T0 + timedelta(hours=1)
    assert [o.kind for o in cycle(db, [cond()], later, eng.load_settings(db, later))] == ["opened"]


def test_master_switch_off_suppresses(db):
    assert cycle(db, [cond()], T0, eng.EngineSettings(master_enabled=False)) == []
    assert incidents(db)[0].suppressed == "master_off"


def test_reminders_and_escalation_stop_when_acknowledged(db):
    s = eng.EngineSettings(renotify_minutes=30, escalate_minutes=15)
    cycle(db, [cond()], T0, s)
    incidents(db)[0].notified_at = T0
    db.commit()
    assert [o.kind for o in cycle(db, [cond()], T0 + timedelta(minutes=16), s)] == ["escalation"]
    assert [o.kind for o in cycle(db, [cond()], T0 + timedelta(minutes=31), s)] == ["reminder"]
    assert cycle(db, [cond()], T0 + timedelta(minutes=40), s) == []
    incidents(db)[0].status = "acknowledged"
    db.commit()
    assert cycle(db, [cond()], T0 + timedelta(minutes=90), s) == []


def test_hysteresis():
    r = IncidentRule(rule="server_cpu", threshold=90.0)
    assert eng._metric(r, "k", set(), 89.0) is False       # not open yet: needs 90
    assert eng._metric(r, "k", {"k"}, 86.0) is True        # open: stays until below 85
    assert eng._metric(r, "k", {"k"}, 84.9) is False
    assert eng._metric(r, "k", set(), None) is None


# ── dispatch ──

@pytest.fixture
def key_env(monkeypatch):
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())


def add_channel(db, name, min_sev="high", purpose="primary", notify_resolved=True):
    ch = NotificationChannel(name=name, type="webhook", enabled=True, purpose=purpose, min_severity=min_sev,
                             notify_resolved=notify_resolved, created_at=T0,
                             config_enc=notify.encrypt_config({"url": "https://x/" + name}))
    db.add(ch)
    db.commit()
    return ch


def test_dispatch_routes_by_severity_and_purpose(db, key_env):
    add_channel(db, "ops")
    add_channel(db, "only-critical", min_sev="critical")
    add_channel(db, "boss", purpose="escalation", min_sev="medium")
    k = "server:machine_a:cpu"
    cycle(db, [cond(key=k, rule="server_cpu")], T0)
    out = cycle(db, [cond(key=k, rule="server_cpu")], T0 + timedelta(minutes=10))
    sent = []
    eng.dispatch(db, out, sender=lambda t, cfg, m, smtp: sent.append((cfg["url"], m.kind)))
    assert sent == [("https://x/ops", "opened")]   # high: not the critical-only channel, not escalation
    inc = incidents(db)[0]
    assert inc.notified_at is not None
    sent.clear()
    eng.dispatch(db, [eng.Outbox(inc.id, "escalation")], sender=lambda t, cfg, m, smtp: sent.append(cfg["url"]))
    assert sent == ["https://x/boss"]


def test_dispatch_logs_failures(db, key_env):
    add_channel(db, "broken", min_sev="info")
    eng.dispatch(db, cycle(db, [cond()], T0), sender=lambda *a: "HTTP 500: boom")
    log = db.scalars(select(NotificationLog)).all()
    assert len(log) == 1 and not log[0].success and "boom" in log[0].error
    assert "notify_failed" in [e.kind for e in db.scalars(select(IncidentEvent))]
    assert incidents(db)[0].notified_at is None


def test_resolved_notice_respects_channel_setting(db, key_env):
    add_channel(db, "quiet", min_sev="info", notify_resolved=False)
    eng.dispatch(db, cycle(db, [cond()], T0), sender=lambda *a: None)
    out = cycle(db, [cond(active=False)], T0 + timedelta(minutes=1))
    assert [o.kind for o in out] == ["resolved"]
    assert eng.channels_for(db, incidents(db)[0], "resolved") == []


# ── notify helpers ──

def test_channel_config_validation_and_masking():
    with pytest.raises(notify.ChannelConfigError):
        notify.validate_config("telegram", {"bot_token": "123:abc", "chat_id": "not a chat"})
    with pytest.raises(notify.ChannelConfigError):
        notify.validate_config("slack", {"webhook_url": "ftp://x"})
    assert notify.validate_config("email", {"recipients": "A@x.com, b@y.com,a@x.com"}) == {"recipients": ["a@x.com", "b@y.com"]}
    assert notify.public_config({"bot_token": "123456:SECRETSECRET", "chat_id": "-100123"}) == \
        {"bot_token": "••••CRET", "chat_id": "-100123"}


class _Resp:
    status_code, text = 200, ""


def test_webhook_is_signed(monkeypatch):
    seen = {}
    monkeypatch.setattr(notify.httpx, "post", lambda url, **kw: seen.update(url=url, **kw) or _Resp())
    m = notify.Message(kind="opened", incident_id=7, severity="high", title="t", detail="d", status="open", opened_at="now")
    assert notify.deliver("webhook", {"url": "https://hook", "secret": "s3"}, m) is None
    expected = "sha256=" + hmac.new(b"s3", seen["content"], hashlib.sha256).hexdigest()
    assert seen["headers"]["X-InfraPulse-Signature"] == expected
    assert b'"event":"incident.opened"' in seen["content"]


def test_deliver_retries_once_then_reports(monkeypatch):
    calls = []
    monkeypatch.setattr(notify.time, "sleep", lambda s: None)

    def boom(url, **kw):
        calls.append(url)
        raise ConnectionError("unreachable")

    monkeypatch.setattr(notify.httpx, "post", boom)
    m = notify.Message(kind="test", incident_id=None, severity="info", title="t", detail="", status="test", opened_at="")
    assert "unreachable" in notify.deliver("slack", {"webhook_url": "https://s"}, m)
    assert len(calls) == 2


def test_failed_first_notice_is_retried_and_escalation_still_happens(db, key_env):
    add_channel(db, "ops")
    s = eng.EngineSettings(escalate_minutes=15)
    assert [o.kind for o in cycle(db, [cond()], T0, s)] == ["opened"]
    # The send failed: notified_at stays empty. Too soon to retry…
    assert cycle(db, [cond()], T0 + timedelta(minutes=2), s) == []
    # …then retried every few minutes, and escalated by age even though nobody was told yet.
    assert [o.kind for o in cycle(db, [cond()], T0 + timedelta(minutes=6), s)] == ["opened"]
    assert cycle(db, [cond()], T0 + timedelta(minutes=8), s) == []
    assert sorted(o.kind for o in cycle(db, [cond()], T0 + timedelta(minutes=16), s)) == ["escalation", "opened"]
    # No retries a day later.
    late = T0 + timedelta(hours=25)
    assert cycle(db, [cond()], late, s) == []


def test_no_retry_when_no_channel_would_take_it(db):
    cycle(db, [cond()], T0)
    assert cycle(db, [cond()], T0 + timedelta(minutes=10)) == []


def test_reminders_stop_when_maintenance_starts_after_opening(db):
    s = eng.EngineSettings(renotify_minutes=30, escalate_minutes=15)
    cycle(db, [cond()], T0, s)
    incidents(db)[0].notified_at = T0
    db.commit()
    w = MaintenanceWindow(title="Patch", starts_at=T0 + timedelta(minutes=5), ends_at=T0 + timedelta(hours=2),
                          scope="server", server_table="machine_a", created_at=T0)
    during = eng.EngineSettings(renotify_minutes=30, escalate_minutes=15, windows=[w])
    for m in (16, 31, 61):
        assert cycle(db, [cond()], T0 + timedelta(minutes=m), during) == []
    off = eng.EngineSettings(master_enabled=False, renotify_minutes=30, escalate_minutes=15)
    assert cycle(db, [cond()], T0 + timedelta(minutes=90), off) == []          # alerts switched off: quiet too
    after = T0 + timedelta(hours=3)
    assert sorted(o.kind for o in cycle(db, [cond()], after, s)) == ["escalation", "reminder"]


def test_failed_log_collector_does_not_close_log_incidents(db):
    k = "server:machine_a:logerrors"
    c = eng.Condition(key=k, rule="log_errors", source="server", title="Errors", detail="d", active=True,
                      server_table="machine_a")
    cycle(db, [c], T0, ok=("server", "logs"))
    assert incidents(db)[0].status == "open"
    cycle(db, [], T0 + timedelta(minutes=1), ok=("server",))      # the log query failed this time
    assert incidents(db)[0].status == "open"
    cycle(db, [], T0 + timedelta(minutes=2), ok=("server", "logs"))
    assert incidents(db)[0].status == "resolved"
