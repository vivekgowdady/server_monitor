"""Endpoint checks: API, failure confirmation, incidents, real TCP probe."""
import socket
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models.check import EndpointCheck, EndpointCheckResult
from app.services import checks as runner
from app.services import incident_engine as eng
from tests.conftest import HDR
from tests.test_auth import login

HTTP = {"name": "Website", "kind": "http", "target": "https://example.com", "interval_secs": 60}


# ── API ──

def test_viewer_can_list_but_not_manage(client):
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/checks").status_code in (200, 403)      # depends on the viewer's servers permission
    assert client.post("/api/checks", json=HTTP, headers=HDR).status_code == 403


@pytest.mark.parametrize("body, msg", [
    ({**HTTP, "target": "example.com"}, "http://"),
    ({**HTTP, "kind": "tcp", "target": "10.0.0.5"}, "port"),
    ({**HTTP, "kind": "ftp"}, "Type"),
    ({**HTTP, "interval_secs": 45}, "Interval"),
    ({**HTTP, "timeout_secs": 60, "interval_secs": 60}, "timeout"),
    ({**HTTP, "expected_status": "ok"}, "Expected status"),
])
def test_validation(client, body, msg):
    login(client, "admin", "Admin@123")
    r = client.post("/api/checks", json=body, headers=HDR)
    assert r.status_code == 422 and msg.lower() in r.text.lower()


def test_crud(client):
    login(client, "admin", "Admin@123")
    r = client.post("/api/checks", json={**HTTP, "group_name": "Web"}, headers=HDR)
    assert r.status_code == 201 and r.json()["status"] == "pending"
    cid = r.json()["id"]
    assert client.post("/api/checks", json=HTTP, headers=HDR).status_code == 409           # unique name
    nvr = {"name": "NVR Kangaroo", "kind": "rtsp", "target": "192.168.1.20", "interval_secs": 120}
    assert client.post("/api/checks", json=nvr, headers=HDR).status_code == 201             # RTSP: port 554 default
    paused = client.put(f"/api/checks/{cid}", json={**HTTP, "enabled": False}, headers=HDR).json()
    assert paused["status"] == "paused"
    assert client.post(f"/api/checks/{cid}/run", headers=HDR).status_code == 400            # paused
    d = client.get("/api/checks").json()
    assert d["summary"]["total"] == 2 and d["summary"]["paused"] == 1 and d["can_manage"]
    assert client.delete(f"/api/checks/{cid}", headers=HDR).status_code == 204
    assert client.get("/api/checks").json()["summary"]["total"] == 1


# ── failure confirmation ──

def test_down_only_after_threshold(db_session):
    with db_session() as db:
        c = EndpointCheck(name="api", kind="tcp", target="h:1", fail_threshold=2, status="pending", consecutive_failures=0,
                          interval_secs=60, timeout_secs=5, expected_status="", keyword="", verify_tls=True, cert_warn_days=14,
                          enabled=True, alerts_enabled=True, group_name="", last_message="")
        db.add(c)
        db.flush()
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        runner.apply(db, c, runner.Probe(False, None, "Connection refused"), now)
        assert c.status == "warning" and "confirming" in c.last_message
        runner.apply(db, c, runner.Probe(False, None, "Connection refused"), now + timedelta(minutes=1))
        assert c.status == "down" and c.last_message == "Connection refused"
        runner.apply(db, c, runner.Probe(True, 3.2, "Port 1 open"), now + timedelta(minutes=2))
        assert (c.status, c.consecutive_failures, c.last_latency_ms) == ("up", 0, 3.2)
        assert c.last_change_at == now + timedelta(minutes=2)
        runner.apply(db, c, runner.Probe(True, 3.0, "OK", cert_warning="Certificate expires in 5 days"), now + timedelta(minutes=3))
        assert c.status == "warning" and "expires in 5 days" in c.last_message
        db.flush()
        assert len(db.scalars(select(EndpointCheckResult)).all()) == 4


def test_status_codes():
    m = runner.status_matches
    assert m(200, "200-399") and m(302, "200-399") and not m(404, "200-399")
    assert m(204, "200,204") and m(201, "2xx") and not m(500, "2xx,301")
    assert runner.validate_expected("200-299, 301") and not runner.validate_expected("abc")
    assert runner.split_host_port("[::1]:8080", None) == ("::1", 8080)
    assert runner.split_host_port("cam.local", 554) == ("cam.local", 554)
    assert runner.split_host_port("https://x.org/health", None) == ("x.org", 443)


def test_real_tcp_probe():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    spec = {"kind": "tcp", "target": f"127.0.0.1:{port}", "timeout_secs": 3, "name": "t"}
    p = runner.probe(spec)
    assert p.ok and p.latency_ms is not None
    srv.close()
    p = runner.probe(spec)
    assert not p.ok and "refused" in p.message.lower()


# ── incidents ──

class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, *a):
        pass

    def fetchall(self):
        return self.rows


def test_engine_conditions():
    now = datetime.now(timezone.utc)
    rows = [
        {"id": 1, "name": "API", "kind": "http", "target": "https://api", "enabled": True, "alerts_enabled": True,
         "status": "down", "last_message": "HTTP 502", "cert_expires_at": now + timedelta(days=5)},
        {"id": 2, "name": "NVR", "kind": "rtsp", "target": "10.0.0.9", "enabled": True, "alerts_enabled": False,
         "status": "pending", "last_message": "", "cert_expires_at": None},
        {"id": 3, "name": "Old", "kind": "tcp", "target": "h:1", "enabled": False, "alerts_enabled": True,
         "status": "paused", "last_message": "", "cert_expires_at": None},
    ]
    rules = {"check_down": SimpleNamespace(threshold=None), "cert_expiring": SimpleNamespace(threshold=14.0)}
    c = {x.key: x for x in eng._collect_checks(FakeCursor(rows), rules, set())}
    assert c["check:1:down"].active is True and "HTTP 502" in c["check:1:down"].detail
    assert c["check:1:cert"].active is True and "expires in" in c["check:1:cert"].detail
    assert c["check:2:down"].active is None and c["check:2:down"].muted          # not checked yet; alerts off
    assert c["check:3:down"].active is False                                      # paused: resolves anything open
