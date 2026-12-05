"""Anomaly scoring and incident correlation."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app.models.incident import Incident, IncidentEvent
from app.services import incident_engine as eng

T0 = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


# ── anomaly score ──

def test_needs_enough_history():
    assert eng.anomaly_score([20.0] * 10, 90) == (None, None)
    assert eng.anomaly_score([20.0] * 100, None) == (None, None)


def test_spike_far_above_normal():
    history = [20 + (i % 5) for i in range(168)]      # 20–24 %, a week of hourly averages
    z, med = eng.anomaly_score(history, 85)
    assert med == 22 and z > 20
    z_normal, _ = eng.anomaly_score(history, 24)
    assert z_normal < 2


def test_past_spikes_dont_raise_the_baseline():
    history = [30.0] * 160 + [100.0] * 8               # a few busy hours last week
    z, med = eng.anomaly_score(history, 90)
    assert med == 30 and z >= 6


def test_flat_line_uses_a_floor():
    z, _ = eng.anomaly_score([10.0] * 100, 14)        # MAD 0 → spread floored at 1 point
    assert z == 4.0


# ── correlation ──

def cond(key, table=None, hospital=None, rule="server_offline", source="server"):
    return eng.Condition(key=key, rule=rule, source=source, title=f"Problem {key}", detail="d", active=True,
                         server_table=table, hospital_id=hospital)


@pytest.fixture
def db(db_session):
    with db_session() as s:
        s.execute(text("""INSERT INTO machine_registry (table_name, system_name, location, status) VALUES
            ('m_a', 'a', 'Vatika', 'online'), ('m_b', 'b', 'Vatika', 'online'), ('m_c', 'c', 'JP Nagar', 'online')"""))
        s.commit()
        yield s


def run(db, conds, now):
    eng.run_cycle(db, {c.key: c for c in conds}, {"server", "dvr"}, now, eng.EngineSettings())
    db.commit()
    return {i.key: i for i in db.scalars(select(Incident))}


def test_same_site_incidents_are_grouped(db):
    run(db, [cond("server:m_a:offline", "m_a")], T0)
    inc = run(db, [cond("server:m_a:offline", "m_a"), cond("server:m_b:offline", "m_b"),
                   cond("server:m_c:offline", "m_c")], T0 + timedelta(minutes=3))
    a, b, c = inc["server:m_a:offline"], inc["server:m_b:offline"], inc["server:m_c:offline"]
    assert a.group_id == a.id and b.group_id == a.id
    assert c.group_id is None                          # other site
    ev = db.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == b.id, IncidentEvent.kind == "related")).one()
    assert f"#{a.id}" in ev.message and "same site" in ev.message


def test_far_apart_in_time_is_not_grouped(db):
    run(db, [cond("server:m_a:offline", "m_a")], T0)
    inc = run(db, [cond("server:m_a:offline", "m_a"), cond("server:m_b:offline", "m_b")], T0 + timedelta(minutes=30))
    assert inc["server:m_b:offline"].group_id is None


def test_same_hospital_dvrs(db):
    run(db, [cond("dvr:1:offline", hospital=7, rule="dvr_offline", source="dvr")], T0)
    inc = run(db, [cond("dvr:1:offline", hospital=7, rule="dvr_offline", source="dvr"),
                   cond("dvr:2:offline", hospital=7, rule="dvr_offline", source="dvr")], T0 + timedelta(minutes=1))
    assert inc["dvr:2:offline"].group_id == inc["dvr:1:offline"].id
