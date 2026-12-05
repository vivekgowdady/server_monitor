"""Application tracing (APM): OTLP/HTTP JSON ingest, stats, waterfall, retention."""
import base64
import gzip
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

from app.models import trace as _trace_models  # noqa: F401  (create_all picks up trace_spans)
from app.models.trace import TraceSpan
from app.services import app_settings
from app.services import traces as svc
from tests.conftest import HDR

NOW_NS = time.time_ns()
TRACE = "5b8efff798038103d269b633813fc60c"
TRACE2 = "0af7651916cd43dd8448eb211c80319c"


def _kv(key, value):
    if isinstance(value, bool):
        v = {"boolValue": value}
    elif isinstance(value, int):
        v = {"intValue": str(value)}
    elif isinstance(value, float):
        v = {"doubleValue": value}
    else:
        v = {"stringValue": value}
    return {"key": key, "value": v}


def _span(trace, span, name, start_ms_ago, dur_ms, parent="", kind=2, code=0, attrs=None):
    start = NOW_NS - int(start_ms_ago * 1e6)
    return {"traceId": trace, "spanId": span, "parentSpanId": parent, "name": name, "kind": kind,
            "startTimeUnixNano": str(start), "endTimeUnixNano": str(start + int(dur_ms * 1e6)),
            "attributes": [_kv(k, v) for k, v in (attrs or {}).items()],
            "status": {"code": code, "message": "boom" if code == 2 else ""}}


def _payload(spans, service="checkout"):
    return {"resourceSpans": [{
        "resource": {"attributes": [_kv("service.name", service), _kv("host.name", "web-1")]},
        "scopeSpans": [{"scope": {"name": "io.opentelemetry.flask", "version": "1.0"}, "spans": spans}],
    }]}


def _sample():
    return _payload([
        _span(TRACE, "eee19b7ec3c1b174", "GET /orders/{id}", 5000, 120, kind=2,
              attrs={"http.request.method": "GET", "http.route": "/orders/{id}", "http.response.status_code": 200}),
        _span(TRACE, "eee19b7ec3c1b175", "SELECT orders", 4990, 80, parent="eee19b7ec3c1b174", kind=3,
              attrs={"db.system": "postgresql", "db.statement": "SELECT * FROM orders WHERE id = $1"}),
        _span(TRACE2, "aaa19b7ec3c1b001", "POST /pay", 3000, 900, kind="SPAN_KIND_SERVER", code=2,
              attrs={"http.method": "POST", "http.target": "/pay?x=1", "http.status_code": 500}),
    ])


def _login(client, user="admin", pw="Admin@123"):
    assert client.post("/api/auth/login", json={"username": user, "password": pw}, headers=HDR).status_code == 200


def _token(client) -> str:
    _login(client)
    r = client.post("/api/traces/setup/token", headers=HDR)
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _send(client, body, token, **headers):
    data = body if isinstance(body, (bytes, str)) else json.dumps(body)
    h = {**HDR, "Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}), **headers}
    return client.post("/api/otlp/v1/traces", content=data, headers=h)


# ── parsing ──

def test_parse_otlp_json_fields():
    rows, rejected, _ = svc.parse_otlp_json(_sample())
    assert rejected == 0 and len(rows) == 3
    root, child, failed = rows
    assert root["service_name"] == "checkout" and root["kind"] == 2 and root["parent_span_id"] == ""
    assert root["http_method"] == "GET" and root["http_route"] == "/orders/{id}" and root["http_status"] == 200
    assert root["duration_ms"] == pytest.approx(120) and not root["is_error"]
    assert root["attributes"]["resource.host.name"] == "web-1"
    assert child["db_system"] == "postgresql" and child["parent_span_id"] == "eee19b7ec3c1b174" and child["kind"] == 3
    assert failed["is_error"] and failed["status_code"] == 2 and failed["status_message"] == "boom"
    assert failed["kind"] == 2 and failed["http_route"] == "/pay" and failed["http_method"] == "POST"


def test_parse_accepts_base64_ids_and_rejects_bad_spans():
    b64_trace = base64.b64encode(bytes.fromhex(TRACE)).decode()
    b64_span = base64.b64encode(bytes.fromhex("eee19b7ec3c1b174")).decode()
    good = _span(b64_trace, b64_span, "x", 10, 1)
    zero = _span("0" * 32, "eee19b7ec3c1b174", "zero ids", 10, 1)
    short = _span("abc", "eee19b7ec3c1b174", "short", 10, 1)
    no_start = _span(TRACE, "eee19b7ec3c1b176", "no start", 10, 1)
    no_start.pop("startTimeUnixNano")
    ancient = _span(TRACE, "eee19b7ec3c1b177", "ancient", 10, 1)
    ancient["startTimeUnixNano"] = "1000"
    backwards = _span(TRACE, "eee19b7ec3c1b178", "end before start", 10, 1)
    backwards["endTimeUnixNano"] = "5"
    rows, rejected, why = svc.parse_otlp_json(_payload([good, zero, short, no_start, ancient, backwards, "junk", 7]))
    assert [r["name"] for r in rows] == ["x", "end before start"]
    assert rows[0]["trace_id"] == TRACE and rows[0]["span_id"] == "eee19b7ec3c1b174"
    assert rows[1]["duration_ms"] == 0
    assert rejected == 6 and why


def test_parse_trims_and_ignores_unknown():
    big = "x" * 5000
    attrs = {f"k{i}": i for i in range(200)}
    sp = _span(TRACE, "eee19b7ec3c1b174", big, 10, 1, attrs=attrs, kind=99)
    sp["attributes"].append({"key": "long", "value": {"stringValue": big}})
    sp["attributes"].append({"key": "nested", "value": {"kvlistValue": {"values": [
        {"key": "a", "value": {"kvlistValue": {"values": [{"key": "b", "value": {"kvlistValue": {"values": [
            {"key": "c", "value": {"kvlistValue": {"values": [{"key": "d", "value": {"stringValue": "deep"}}]}}}]}}}]}}}]}}})
    sp["attributes"].append({"key": "", "value": {"stringValue": "no key"}})
    sp["attributes"].append({"key": "nan", "value": {"doubleValue": "NaN"}})
    sp["unknownField"] = {"anything": [1, 2, 3]}
    body = _payload([sp])
    body["somethingElse"] = True
    body["resourceSpans"][0]["schemaUrl"] = "https://opentelemetry.io/schemas/1.21.0"
    rows, rejected, _ = svc.parse_otlp_json(body)
    assert rejected == 0
    r = rows[0]
    assert len(r["name"]) == 200 and r["kind"] == 0
    assert len([k for k in r["attributes"] if not k.startswith("resource.")]) <= svc.MAX_ATTRS_PER_SPAN
    assert "long" not in r["attributes"]       # beyond the 64-attribute cap
    sp2 = _span(TRACE, "eee19b7ec3c1b175", "n", 10, 1)
    sp2["attributes"] = sp["attributes"][-5:]
    r2 = svc.parse_otlp_json(_payload([sp2]))[0][0]["attributes"]
    assert len(r2["long"]) == svc.MAX_ATTR_VALUE
    assert r2["nested"] == {"a": {"b": {"c": None}}}       # depth cap
    assert "" not in r2 and r2["nan"] is None


def test_parse_rejects_malformed_bodies():
    for bad in ([], "x", {"resourceSpans": {"a": 1}}):
        with pytest.raises(svc.OtlpError):
            svc.parse_otlp_json(bad)
    assert svc.parse_otlp_json({}) == ([], 0, "")
    assert svc.parse_otlp_json({"resourceSpans": [1, {"scopeSpans": "no"}, {"scopeSpans": [{"spans": None}]}]}) == ([], 0, "")
    many = [_span(TRACE, f"{i + 1:016x}", "s", 10, 1) for i in range(svc.MAX_SPANS_PER_REQUEST + 1)]
    with pytest.raises(svc.OtlpError, match="Too many spans"):
        svc.parse_otlp_json(_payload(many))


def test_percentile_matches_percentile_cont():
    vals = [10.0, 20.0, 30.0, 40.0]
    assert svc.percentile(vals, 0.5) == 25.0
    assert svc.percentile(vals, 0.95) == pytest.approx(38.5)
    assert svc.percentile([7.0], 0.99) == 7.0
    assert svc.percentile([], 0.5) is None


# ── ingest endpoint ──

def test_ingest_requires_token(client):
    assert _send(client, _sample(), "anything").status_code == 401      # not set up yet
    token = _token(client)
    client.cookies.clear()
    assert _send(client, _sample(), "wrong").status_code == 401
    assert _send(client, _sample(), "").status_code == 401
    r = _send(client, _sample(), token)
    assert r.status_code == 200 and r.json() == {}
    r = _send(client, _payload([_span(TRACE, "eee19b7ec3c1b199", "via header", 10, 1)]), "", **{"x-infrapulse-token": token})
    assert r.status_code == 200
    # a new token replaces the old one
    new = _token(client)
    client.cookies.clear()
    assert _send(client, _sample(), token).status_code == 401
    assert _send(client, _sample(), new).status_code == 200


def test_ingest_content_checks(client, monkeypatch):
    token = _token(client)
    client.cookies.clear()
    r = _send(client, b"\x0a\x00", token, **{"Content-Type": "application/x-protobuf"})
    assert r.status_code == 415 and "http/json" in r.json()["detail"]
    assert _send(client, "{}", token, **{"Content-Type": "text/plain"}).status_code == 415
    assert _send(client, "{not json", token).status_code == 400
    assert _send(client, "[]", token).status_code == 400
    assert _send(client, _sample(), token, **{"Content-Encoding": "br"}).status_code == 415
    # gzip
    r = _send(client, gzip.compress(json.dumps(_sample()).encode()), token, **{"Content-Encoding": "gzip"})
    assert r.status_code == 200, r.text
    assert _send(client, b"not gzip", token, **{"Content-Encoding": "gzip"}).status_code == 400
    assert _send(client, gzip.compress(b"{}")[:-6], token, **{"Content-Encoding": "gzip"}).status_code == 400
    # size caps (lowered so the test stays fast)
    monkeypatch.setattr(svc, "MAX_BODY_BYTES", 50_000)
    bomb = gzip.compress(b'{"resourceSpans": [], "pad": "' + b"a" * 200_000 + b'"}')
    assert len(bomb) < 50_000
    assert _send(client, bomb, token, **{"Content-Encoding": "gzip"}).status_code == 413
    assert _send(client, json.dumps({"pad": "a" * 60_000}), token).status_code == 413
    # partial success
    bad = _payload([_span(TRACE, "eee19b7ec3c1b180", "ok", 10, 1), _span("zz", "eee19b7ec3c1b181", "bad", 10, 1)])
    r = _send(client, bad, token)
    assert r.status_code == 200 and r.json()["partialSuccess"]["rejectedSpans"] == "1"


# ── read API ──

def _seed(client):
    token = _token(client)
    spans = []
    for i in range(10):     # 10 requests, 100..1000 ms, the last 2 fail
        tid = f"{i + 1:032x}"
        spans.append(_span(tid, f"{i + 1:016x}", "GET /items", 60_000 + i * 1000, (i + 1) * 100, kind=2,
                           code=2 if i >= 8 else 0, attrs={"http.route": "/items", "http.request.method": "GET"}))
        spans.append(_span(tid, f"{i + 101:016x}", "SELECT items", 60_000 + i * 1000 - 5, 20, parent=f"{i + 1:016x}",
                           kind=3, attrs={"db.system": "postgresql"}))
    spans.append(_span(f"{99:032x}", f"{999:016x}", "POST /items", 30_000, 50, kind=2))
    assert _send(client, _payload(spans, "shop"), token).status_code == 200
    assert _send(client, _payload([_span(f"{77:032x}", f"{777:016x}", "job", 30_000, 5, kind=1)], "worker"),
                 token).status_code == 200


def test_services_and_operations(client):
    _seed(client)
    r = client.get("/api/traces/services?minutes=60")
    assert r.status_code == 200, r.text
    svcs = {s["name"]: s for s in r.json()["services"]}
    shop = svcs["shop"]
    assert shop["count"] == 11 and shop["errors"] == 2 and shop["spans"] == 21
    assert shop["error_pct"] == pytest.approx(18.18, abs=0.01)
    assert shop["rpm"] == pytest.approx(11 / 60, abs=0.01)
    durs = sorted([(i + 1) * 100.0 for i in range(10)] + [50.0])
    assert shop["p50_ms"] == pytest.approx(svc.percentile(durs, 0.5))
    assert shop["p95_ms"] == pytest.approx(svc.percentile(durs, 0.95))
    assert svcs["worker"]["count"] == 1        # root internal span counts as a request
    d = client.get("/api/traces/services/shop?minutes=60").json()
    ops = {o["name"]: o for o in d["operations"]}
    assert set(ops) == {"GET /items", "POST /items"} and ops["GET /items"]["errors"] == 2
    assert ops["GET /items"]["p99_ms"] == pytest.approx(svc.percentile([(i + 1) * 100.0 for i in range(10)], 0.99))
    assert d["dependencies"][0]["name"] == "postgresql" and d["dependencies"][0]["count"] == 10
    assert sum(p["count"] for p in d["timeline"]) == 11 and d["summary"]["count"] == 11


def test_trace_lists_and_waterfall(client):
    _seed(client)
    rec = client.get("/api/traces?service=shop").json()["traces"]
    assert len(rec) == 11 and rec[0]["name"] == "POST /items"
    slow = client.get("/api/traces?service=shop&sort=slowest&limit=3").json()["traces"]
    assert [t["duration_ms"] for t in slow] == [1000, 900, 800] and slow[0]["span_count"] == 2
    failed = client.get("/api/traces?errors=true").json()["traces"]
    assert len(failed) == 2 and all(t["error"] for t in failed)
    assert len(client.get("/api/traces?min_ms=500&operation=GET%20/items").json()["traces"]) == 6
    assert client.get("/api/traces?sort=bogus").status_code == 422
    tid = slow[0]["trace_id"]
    t = client.get(f"/api/traces/{tid}").json()
    assert t["root"]["name"] == "GET /items" and len(t["spans"]) == 2 and t["errors"] == 1
    assert t["spans"][1]["parent_span_id"] == t["spans"][0]["span_id"]
    assert t["spans"][1]["attributes"]["db.system"] == "postgresql"
    assert client.get(f"/api/traces/{'f' * 32}").status_code == 404
    assert client.get("/api/traces/not-a-trace").status_code == 404


def test_setup_token_visibility(client, monkeypatch):
    _login(client)
    s = client.get("/api/traces/setup").json()
    assert s["endpoint"].endswith("/api/otlp/v1/traces") and not s["configured"] and s["retention_days"] == 7
    # without SETTINGS_ENCRYPTION_KEY the token is shown once
    monkeypatch.delenv("SETTINGS_ENCRYPTION_KEY", raising=False)
    r = client.post("/api/traces/setup/token", headers=HDR).json()
    assert r["stored_encrypted"] is False and r["note"]
    s = client.get("/api/traces/setup").json()
    assert s["configured"] and s["token"] is None and s["token_hidden"]
    # with it, admins can see it again
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    tok = client.post("/api/traces/setup/token", headers=HDR).json()["token"]
    assert client.get("/api/traces/setup").json()["token"] == tok
    assert client.put("/api/traces/setup", json={"retention_days": 3}, headers=HDR).json() == {"retention_days": 3}
    assert client.put("/api/traces/setup", json={"retention_days": 0}, headers=HDR).status_code == 422
    client.post("/api/auth/logout", headers=HDR)
    client.cookies.clear()
    _login(client, "viewer", "Viewer@123")
    s = client.get("/api/traces/setup")
    if s.status_code == 200:            # viewer has the apps page
        assert s.json()["token"] is None and not s.json()["is_admin"]
    else:
        assert s.status_code == 403
    assert client.post("/api/traces/setup/token", headers=HDR).status_code == 403
    assert client.put("/api/traces/setup", json={"retention_days": 9}, headers=HDR).status_code == 403


def test_read_api_needs_sign_in(client):
    assert client.get("/api/traces/services").status_code == 401
    assert client.get("/api/traces").status_code == 401


# ── retention ──

def test_purge_uses_retention(db_session):
    now = datetime.now(timezone.utc)
    with db_session() as db:
        for days, sid in ((1, "1"), (6, "2"), (8, "3"), (30, "4")):
            db.add(TraceSpan(trace_id=TRACE, span_id=sid.rjust(16, "0"), service_name="s", name="n",
                             start_time=now - timedelta(days=days)))
        db.commit()
        assert svc.purge(db) == 2
        app_settings.put(db, svc.RETENTION_KEY, "2")
        assert svc.retention_days(db) == 2
        assert svc.purge(db) == 1
        db.commit()
        assert db.query(TraceSpan).count() == 1
        app_settings.put(db, svc.RETENTION_KEY, "junk")
        assert svc.retention_days(db) == 7
