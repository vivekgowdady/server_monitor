from app.models.user import User
from tests.conftest import HDR
from tests.test_auth import login


def grant_dbmon(db_session):
    with db_session() as s:
        s.get(User, 2).can_view_dbmon = True
        s.commit()


def test_requires_dbmon_permission(client):
    login(client, "viewer", "Viewer@123")  # can_view_dbmon defaults to False
    assert client.get("/api/dbmon").status_code == 403


def test_overview_admin(client):
    login(client, "admin", "Admin@123")
    d = client.get("/api/dbmon").json()
    assert "s3cret-pw" not in str(d)                       # password never returned
    assert d["connections"][0]["host"] == "db.internal"
    w = {x["id"]: x for x in d["watches"]}
    assert w[10]["check"]["rows_last_1min"] == 9 and w[10]["group_name"] == "City Hospital"
    assert w[11]["display_name"] == "public.billing"
    assert "10.0.0.5" in w[11]["check"]["error"]           # admin sees driver error
    assert w[10]["alert_emails"] == "ops@x.com"


def test_overview_non_admin_hides_internals(client, db_session):
    grant_dbmon(db_session)
    login(client, "viewer", "Viewer@123")
    d = client.get("/api/dbmon").json()
    txt = str(d)
    assert "db.internal" not in txt and "10.0.0.5" not in txt and "ops@x.com" not in txt
    assert d["connections"] == [{"id": 1, "name": "prod"}]
    assert d["can_manage"] is False


def test_status_with_locations_and_areas(client, db_session):
    grant_dbmon(db_session)
    login(client, "viewer", "Viewer@123")
    s = client.get("/api/dbmon/watches/10/status").json()
    locs = {l["location"]: l for l in s["locations"]}
    assert locs["JP Nagar"]["is_dead"] is True and locs["Vatika"]["is_dead"] is False
    assert locs["Vatika"]["areas"][0]["area"] == "Reception"
    assert locs["Vatika"]["alert_emails"] == ""            # hidden from non-admins
    assert client.get("/api/dbmon/watches/999/status").status_code == 404


def test_non_admin_cannot_change_anything(client, db_session):
    grant_dbmon(db_session)
    login(client, "viewer", "Viewer@123")
    assert client.patch("/api/dbmon/watches/10", json={"monitoring": False}, headers=HDR).status_code == 403
    assert client.post("/api/dbmon/connections/1/test", headers=HDR).status_code == 403
    assert client.delete("/api/dbmon/watches/10", headers=HDR).status_code == 403


def test_watch_crud_and_toggles(client):
    login(client, "admin", "Admin@123")
    r = client.post("/api/dbmon/watches", json={"conn_id": 1, "schema_name": "public", "table_name": "sensors"}, headers=HDR)
    assert r.status_code == 201
    wid = r.json()["id"]
    dup = client.post("/api/dbmon/watches", json={"conn_id": 1, "schema_name": "public", "table_name": "sensors"}, headers=HDR)
    assert dup.status_code == 409
    assert client.post("/api/dbmon/watches", json={"conn_id": 99, "schema_name": "a", "table_name": "b"}, headers=HDR).status_code == 404

    assert client.patch("/api/dbmon/watches/10", json={"monitoring": False}, headers=HDR).status_code == 200
    assert client.get("/api/dbmon/watches/10/status").json() == {"monitoring": False}
    assert client.patch("/api/dbmon/watches/10", json={"monitoring": True}, headers=HDR).status_code == 200
    assert client.get("/api/dbmon/watches/10/status").json() == {"monitoring": True, "pending": True}  # stale check cleared

    assert client.delete(f"/api/dbmon/watches/{wid}", headers=HDR).status_code == 204


def test_location_and_area_toggles_scoped_to_watch(client):
    login(client, "admin", "Admin@123")
    assert client.patch("/api/dbmon/watches/10/locations/101", json={"alerts_enabled": False}, headers=HDR).status_code == 200
    assert client.patch("/api/dbmon/watches/11/locations/101", json={"alerts_enabled": False}, headers=HDR).status_code == 404
    assert client.patch("/api/dbmon/watches/10/areas/200", json={"monitoring": False}, headers=HDR).status_code == 200
    locs = {l["location"]: l for l in client.get("/api/dbmon/watches/10/status").json()["locations"]}
    assert locs["JP Nagar"]["alerts_enabled"] is False
    assert locs["Vatika"]["areas"][0]["is_dead"] is None   # paused area: no verdict


def test_group_membership_is_exact(client):
    login(client, "admin", "Admin@123")
    assert client.put("/api/dbmon/groups", json={"name": "City Hospital", "watch_ids": [11]}, headers=HDR).status_code == 200
    w = {x["id"]: x for x in client.get("/api/dbmon").json()["watches"]}
    assert w[11]["group_name"] == "City Hospital" and w[10]["group_name"] is None


def test_connection_add_duplicate_and_unreachable_test(client):
    login(client, "admin", "Admin@123")
    body = {"name": "lab", "host": "127.0.0.1", "port": 1, "dbname": "x", "username": "u", "password": "p"}
    r = client.post("/api/dbmon/connections", json=body, headers=HDR)
    assert r.status_code == 201
    assert client.post("/api/dbmon/connections", json=body, headers=HDR).status_code == 409
    t = client.post(f"/api/dbmon/connections/{r.json()['id']}/test", headers=HDR).json()
    assert t["ok"] is False and t["error"]                 # port 1: refused, reported not raised
    assert client.delete(f"/api/dbmon/connections/{r.json()['id']}", headers=HDR).status_code == 204
