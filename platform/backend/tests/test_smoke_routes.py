"""Smoke test: every GET route answers an admin without a server error.

Path parameters get a value that exists in the test database where one is known
(a seeded server, hospital or DVR) and 1 otherwise; a 404 is fine, a crash is not.
"""
import re
import time

import pytest
from cryptography.fernet import Fernet
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import HDR

PARAMS = {"table": "machine_allowed_one", "table_name": "machine_allowed_one", "hid": "7", "hospital_id": "7",
          "device_id": "700", "tab": "general", "name": "agent.py", "kind": "pm2", "token": "x" * 32}
# SQLite can't run these (PostgreSQL-only SQL through the legacy psycopg2 connection); the real-database
# smoke run covers them.
PG_ONLY = ("cursor_factory", "to_regclass")
# Routes that only make sense for a browser redirect or stream forever.
SKIP = re.compile(r"^/api/events$|/(stream|sse)(/|$)|/auth/google")


@pytest.fixture(autouse=True)
def _encryption_key(monkeypatch):
    # Without a key, routes that store secrets answer 503 on purpose; don't depend on the machine's .env.
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())


def _url(path: str) -> str:
    return re.sub(r"\{(\w+)(?::\w+)?\}", lambda m: PARAMS.get(m.group(1), "1"), path)


def _get_routes():
    out = []
    for r in app.routes:
        if isinstance(r, APIRoute) and "GET" in r.methods and r.path.startswith("/api") and not SKIP.search(r.path):
            out.append(r.path)
    return sorted(set(out))


def test_every_get_route_answers_admin(client, db_session):
    client.post("/api/auth/login", json={"username": "admin", "password": "Admin@123"}, headers=HDR)
    safe = TestClient(app, raise_server_exceptions=True)
    safe.cookies = client.cookies
    failures = []
    for path in _get_routes():
        url = _url(path)
        t0 = time.monotonic()
        try:
            r = safe.get(url, headers=HDR)
            if r.status_code >= 500:
                failures.append(f"{path} -> {r.status_code} {r.text[:200]}")
        except Exception as e:  # noqa: BLE001
            if not any(m in str(e) for m in PG_ONLY):
                failures.append(f"{path} -> {type(e).__name__}: {str(e)[:300]}")
        if time.monotonic() - t0 > 3:
            failures.append(f"{path} -> slow: {time.monotonic() - t0:.1f}s")
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("who", [("viewer", "Viewer@123")])
def test_every_get_route_answers_viewer(client, db_session, who):
    client.post("/api/auth/login", json={"username": who[0], "password": who[1]}, headers=HDR)
    failures = []
    for path in _get_routes():
        try:
            r = client.get(_url(path), headers=HDR)
            if r.status_code >= 500:
                failures.append(f"{path} -> {r.status_code}")
        except Exception as e:  # noqa: BLE001
            if not any(m in str(e) for m in PG_ONLY):
                failures.append(f"{path} -> {type(e).__name__}: {str(e)[:300]}")
    assert not failures, "\n".join(failures)


def _write_routes():
    out = []
    for r in app.routes:
        if isinstance(r, APIRoute) and r.path.startswith("/api") and not SKIP.search(r.path):
            for m in sorted(r.methods & {"POST", "PUT", "PATCH", "DELETE"}):
                out.append((m, r.path))
    return sorted(set(out))


# Writes that act on the outside world even with an empty body (send mail, restart, log out): leave them out.
WRITE_SKIP = re.compile(r"/auth/logout|/sessions|/test(-send)?$|/send$|/run$|/restart")


def test_every_write_route_rejects_an_empty_body_cleanly(client, db_session):
    """An empty or bad body must get a 4xx, never a crash."""
    client.post("/api/auth/login", json={"username": "admin", "password": "Admin@123"}, headers=HDR)
    safe = TestClient(app, raise_server_exceptions=True)
    safe.cookies = client.cookies
    failures = []
    for method, path in _write_routes():
        if WRITE_SKIP.search(path):
            continue
        for body in ({}, {"x": None}):
            try:
                r = safe.request(method, _url(path), json=body, headers=HDR)
                if r.status_code >= 500:
                    failures.append(f"{method} {path} {body} -> {r.status_code} {r.text[:200]}")
            except Exception as e:  # noqa: BLE001
                if not any(m in str(e) for m in PG_ONLY):
                    failures.append(f"{method} {path} {body} -> {type(e).__name__}: {str(e)[:300]}")
    assert not failures, "\n".join(failures)
