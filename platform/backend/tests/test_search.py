"""Universal search: grouped results, limited to what the signed-in person may open."""
from datetime import datetime, timezone

from sqlalchemy import text

from app.models.check import EndpointCheck
from app.models.incident import Incident
from tests.conftest import HDR
from tests.test_auth import login

NOW = datetime(2026, 12, 4, 10, tzinfo=timezone.utc)


def _seed(db_session):
    with db_session() as s:
        s.execute(text("INSERT INTO machine_registry (table_name, system_name, location, status, hostname) "
                       "VALUES ('machine_hidden', 'srv-secret', 'site9', 'online', 'hidden.local')"))
        s.add_all([Incident(key="k1", rule="server_cpu", source="server", severity="high", status="open", title="High CPU on srv1",
                            server_table="machine_allowed_one", opened_at=NOW, last_seen_at=NOW),
                   Incident(key="k2", rule="server_cpu", source="server", severity="high", status="open", title="High CPU on srv-secret",
                            server_table="machine_hidden", opened_at=NOW, last_seen_at=NOW),
                   EndpointCheck(name="srv portal", kind="http", target="https://srv.example.com", group_name="", created_at=NOW,
                                 status="up", consecutive_failures=0, last_message="", category="endpoint")])
        s.commit()


def test_search_scopes_results(client, db_session):
    _seed(db_session)
    login(client, "admin", "Admin@123")
    assert client.get("/api/search?q=s").json()["results"] == []                 # too short
    r = client.get("/api/search?q=SRV").json()["results"]
    kinds = {x["kind"] for x in r}
    assert {"server", "incident", "check"} <= kinds
    assert {x["title"] for x in r if x["kind"] == "server"} == {"srv1", "srv-secret"}
    assert next(x for x in r if x["title"] == "srv1")["path"] == "/servers/machine_allowed_one"
    assert client.get("/api/search?q=viewer").json()["results"][0] == {
        "kind": "user", "title": "viewer", "sub": "viewer@example.com · Custom", "path": "/users", "status": ""}
    assert client.get("/api/search?q=%25%25").json()["results"] == []                # LIKE wildcards are literal
    client.post("/api/auth/logout", headers=HDR)

    login(client, "viewer", "Viewer@123")
    r = client.get("/api/search?q=srv").json()["results"]
    assert {x["title"] for x in r if x["kind"] == "server"} == {"srv1"}            # only servers granted to them
    assert [x["title"] for x in r if x["kind"] == "incident"] == ["High CPU on srv1"]
    assert not [x for x in r if x["kind"] == "user"]
    assert client.get("/api/search?q=srv").status_code == 200
    client.post("/api/auth/logout", headers=HDR)
    assert client.get("/api/search?q=srv").status_code == 401
