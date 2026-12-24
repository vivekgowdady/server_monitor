"""Alert routing (machines / DB Monitor recipients), SQL terminal checks, AI review prompt, fleet apps access."""
import pytest
from sqlalchemy import text

from app.services import ai_review, sql_terminal
from tests.conftest import HDR
from tests.test_auth import login


# ── machine routing ──

def test_routing_is_admin_only(client):
    login(client, "viewer", "Viewer@123")
    assert client.get("/api/alerts/machines").status_code == 403
    assert client.put("/api/alerts/machines/machine_allowed_one", json={"rules": {}}, headers=HDR).status_code == 403
    assert client.get("/api/alerts/dbmon").status_code == 403


def test_machine_defaults_then_custom_then_reset(client, db_session):
    login(client, "admin", "Admin@123")
    d = client.get("/api/alerts/machines").json()
    assert [t["type"] for t in d["types"]] == ["offline", "online", "cpu", "ram", "disk", "temp"]
    m = d["machines"][0]
    assert m["custom"] == 0 and m["rules"]["online"]["enabled"] is False and m["rules"]["cpu"]["enabled"] is True

    rules = {t: {"enabled": r["enabled"], "emails": []} for t, r in m["rules"].items()}
    rules["cpu"] = {"enabled": False, "emails": []}                      # differs from default
    rules["disk"] = {"enabled": True, "emails": ["ops@x.com", "OPS@x.com", "it@x.com"]}
    r = client.put("/api/alerts/machines/machine_allowed_one", json={"rules": rules}, headers=HDR)
    assert r.status_code == 200 and r.json()["custom"] == 2
    with db_session() as s:
        rows = dict(s.execute(text("SELECT alert_type, notify_emails FROM machine_alert_overrides")).all())
    assert rows == {"cpu": "", "disk": "ops@x.com, it@x.com"}           # deduplicated, case-insensitive

    m = client.get("/api/alerts/machines").json()["machines"][0]
    assert m["custom"] == 2 and m["rules"]["cpu"]["enabled"] is False and m["rules"]["disk"]["emails"] == ["ops@x.com", "it@x.com"]

    # Saving the defaults again removes the overrides.
    rules["cpu"] = {"enabled": True, "emails": []}
    client.put("/api/alerts/machines/machine_allowed_one", json={"rules": rules}, headers=HDR)
    assert client.get("/api/alerts/machines").json()["machines"][0]["custom"] == 1
    assert client.delete("/api/alerts/machines/machine_allowed_one", headers=HDR).status_code == 200
    assert client.get("/api/alerts/machines").json()["machines"][0]["custom"] == 0


@pytest.mark.parametrize("table, body, code", [
    ("machine_nope", {"rules": {}}, 404),
    ("machine_allowed_one", {"rules": {"bogus": {"enabled": True}}}, 422),
    ("machine_allowed_one", {"rules": {"cpu": {"enabled": True, "emails": ["not-an-email"]}}}, 422),
])
def test_machine_validation(client, table, body, code):
    login(client, "admin", "Admin@123")
    assert client.put(f"/api/alerts/machines/{table}", json=body, headers=HDR).status_code == code


# ── DB Monitor routing ──

def test_dbmon_routing(client, db_session):
    login(client, "admin", "Admin@123")
    d = client.get("/api/alerts/dbmon").json()
    cams = next(w for w in d["watches"] if w["id"] == 10)
    assert cams["emails"] == ["ops@x.com"] and cams["connection"] == "prod"
    vatika = next(l for l in cams["locations"] if l["location_value"] == "Vatika")
    assert vatika["emails"] == ["loc@x.com"] and vatika["areas"][0]["area_value"] == "Reception"

    assert client.put("/api/alerts/dbmon/watches/10", json={"alerts_enabled": False, "emails": ["a@x.com"]},
                      headers=HDR).status_code == 200
    assert client.put(f"/api/alerts/dbmon/locations/{vatika['id']}", json={"alerts_enabled": True, "emails": []},
                      headers=HDR).status_code == 200
    assert client.put("/api/alerts/dbmon/areas/200", json={"alerts_enabled": False, "emails": ["b@x.com"]},
                      headers=HDR).status_code == 200
    assert client.put("/api/alerts/dbmon/areas/999", json={"alerts_enabled": False}, headers=HDR).status_code == 404
    with db_session() as s:
        assert s.execute(text("SELECT alerts_enabled, alert_emails FROM dbmon_watches WHERE id = 10")).one() == (0, "a@x.com")
        assert s.execute(text("SELECT alert_emails FROM dbmon_watch_locations WHERE id = 100")).scalar() == ""
        assert s.execute(text("SELECT alerts_enabled, alert_emails FROM dbmon_watch_areas WHERE id = 200")).one() == (0, "b@x.com")


# ── SQL terminal (the database role is checked against real Postgres; see the module docstring) ──

@pytest.mark.parametrize("q", [
    "SELECT * FROM machine_a ORDER BY ts DESC LIMIT 5",
    "  with x as (select 1) select * from x;  ",
    "SELECT 'a; DROP TABLE b' AS t FROM machine_a",
    "SELECT ts -- a comment; DELETE\nFROM machine_a",
])
def test_terminal_accepts(q):
    assert sql_terminal.check(q)


@pytest.mark.parametrize("q, msg", [
    ("", "Empty"),
    ("DELETE FROM machine_a", "Only SELECT"),
    ("SELECT 1; DROP TABLE machine_a", "one statement"),
    ("SELECT * INTO new_t FROM machine_a", "INTO"),
    ("SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
    ("SELECT set_config('role', 'admin', true)", "set_config"),
    ("SELECT pg_sleep(100)", "pg_sleep"),
    ("SELECT dblink_exec('x', 'y')", "dblink_exec"),
    # Ways around the role: switching it back by an escaped or quoted name, or running SQL hidden in a string.
    ("""SELECT U&"\0073et_config"('role','none',true)""", "Unicode-escaped"),
    ("""SELECT pg_catalog."set_config"('role','none',true)""", "set_config"),
    ("SELECT query_to_xml('select * from webapp_users', true, false, '')", "query_to_xml"),
])
def test_terminal_rejects(q, msg):
    with pytest.raises(sql_terminal.TerminalError) as e:
        sql_terminal.check(q)
    assert msg.lower() in str(e.value).lower()


def test_terminal_is_admin_only(client):
    login(client, "viewer", "Viewer@123")
    assert client.post("/api/terminal/query", json={"sql": "SELECT 1"}, headers=HDR).status_code == 403
    assert client.get("/api/terminal/tables").status_code == 403


# ── AI review ──

def test_review_prompt_and_missing_key(monkeypatch):
    d = {"generated_at": "now", "online": 1, "offline": 1, "alerts_24h": {"n": 3, "failed": 1},
         "machines": [{"name": "cam-1", "location": "Vatika", "status": "online", "cpu": 91.0, "ram": 40.0, "temp": None,
                       "disks": [{"mount": "/", "pct": 88.0}], "filling": [{"mount": "/", "days": 4.2, "gb_per_day": 3.1}]},
                      {"name": "nvr-2", "location": "JP", "status": "offline", "last_seen": "2026-12-01"}],
         "incidents": [{"severity": "critical", "status": "open", "title": "Server offline: nvr-2", "since": "x"}],
         "checks": [{"name": "API", "kind": "http", "status": "down", "last_message": "HTTP 502"}],
         "log_errors": [{"name": "cam-1", "errors": 40}], "watches": [{"name": "Cameras", "connection": "prod", "state": "dead"}]}
    p = ai_review.prompt(d)
    for needle in ("1 online / 1 offline", "CPU 91.0%", "predicted full in 4.2 days", "[OFFLINE] nvr-2",
                   "Server offline: nvr-2", "API (http): down", "cam-1: 40", "prod.Cameras: dead"):
        assert needle in p
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ai_review.ReviewError) as e:
        ai_review.review(p)
    assert e.value.status == 503


def test_review_is_admin_only(client):
    login(client, "viewer", "Viewer@123")
    assert client.post("/api/review/run", headers=HDR).status_code == 403


def test_fleet_apps_requires_servers_permission(client):
    assert client.get("/api/servers/apps").status_code == 401


class _Resp:
    def __init__(self, status, text=""):
        self.status_code, self.text = status, text

    def json(self):
        if self.status_code == 200:
            return {"candidates": [{"content": {"parts": [{"text": self.text}]}}]}
        return {"error": {"message": self.text}}


def _gemini(monkeypatch, replies, fallbacks="lite-a,lite-b"):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("GEMINI_MODEL", "main")
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", fallbacks)
    calls = []

    def fake(key, name, text):
        calls.append(name)
        return replies[name].pop(0)
    monkeypatch.setattr(ai_review, "_call", fake)
    return calls


def test_review_retries_busy_model_then_falls_back(monkeypatch):
    calls = _gemini(monkeypatch, {"main": [_Resp(503, "high demand"), _Resp(503, "high demand")],
                                  "lite-a": [_Resp(404, "no longer available")], "lite-b": [_Resp(200, "fine")]})
    assert ai_review.review_with_model("p", sleep=lambda s: None) == ("fine", "lite-b")
    assert calls == ["main", "main", "lite-a", "lite-b"]


def test_review_busy_once_then_ok(monkeypatch):
    calls = _gemini(monkeypatch, {"main": [_Resp(429, "rate"), _Resp(200, "ok")]})
    assert ai_review.review_with_model("p", sleep=lambda s: None) == ("ok", "main")
    assert calls == ["main", "main"]


def test_review_all_busy_is_503_and_bad_request_stops(monkeypatch):
    _gemini(monkeypatch, {"main": [_Resp(503, "x"), _Resp(503, "x")], "lite": [_Resp(503, "y"), _Resp(503, "busy")]}, "lite")
    with pytest.raises(ai_review.ReviewError) as e:
        ai_review.review_with_model("p", sleep=lambda s: None)
    assert e.value.status == 503 and "lite" in str(e.value) and "busy" in str(e.value)
    calls = _gemini(monkeypatch, {"main": [_Resp(400, "bad key")]}, "lite")
    with pytest.raises(ai_review.ReviewError) as e:
        ai_review.review_with_model("p", sleep=lambda s: None)
    assert calls == ["main"] and "bad key" in str(e.value)


def test_review_models_defaults(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_FALLBACK_MODELS", raising=False)
    assert ai_review.models() == ["gemini-flash-latest", "gemini-flash-lite-latest"]
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", "")
    assert ai_review.models() == ["gemini-flash-latest"]
