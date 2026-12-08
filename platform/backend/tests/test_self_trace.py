"""InfraPulse tracing itself (PLATFORM_SELF_TRACE=1): request + query spans, writer."""
import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import self_trace
from app.core.db import Base
from app.models.trace import TraceSpan


@pytest.fixture
def setup():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[TraceSpan.__table__])
    with engine.begin() as c:
        c.execute(text("CREATE TABLE things (id INTEGER PRIMARY KEY, name TEXT)"))
        c.execute(text("INSERT INTO things VALUES (1, 'a'), (2, 'b')"))
    factory = sessionmaker(bind=engine)

    def get_db():
        with factory() as db:
            yield db

    app = FastAPI()

    @app.get("/api/things/{thing_id}")
    def one(thing_id: int, db: Session = Depends(get_db)):     # sync: runs in the threadpool
        db.execute(text("SELECT name FROM things WHERE id = :i"), {"i": thing_id}).all()
        db.execute(text("SELECT count(*) FROM things")).all()
        return {"ok": True}

    @app.get("/api/broken")
    async def broken(db: Session = Depends(get_db)):
        try:
            db.execute(text("SELECT * FROM missing_table"))
        except Exception:
            pass
        raise HTTPException(503, "down")

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/plain")
    def plain():
        return {}

    rows: list[dict] = []
    self_trace._listen()
    app.add_middleware(self_trace.SelfTraceMiddleware, sink=rows.extend)
    return TestClient(app), rows, factory


def test_request_and_query_spans(setup, monkeypatch):
    client, rows, _ = setup
    monkeypatch.setenv("PLATFORM_SELF_TRACE_SERVICE", "infrapulse-test")
    assert client.get("/api/things/1").status_code == 200
    server = [r for r in rows if r["kind"] == 2]
    queries = [r for r in rows if r["kind"] == 3]
    assert len(server) == 1
    s = server[0]
    assert s["name"] == "GET /api/things/{thing_id}" and s["http_route"] == "/api/things/{thing_id}"
    assert s["http_status"] == 200 and not s["is_error"] and s["parent_span_id"] == ""
    assert s["service_name"] == "infrapulse-test"
    assert s["attributes"]["infrapulse.queries"] == 2
    assert [q["name"] for q in queries] == ["SELECT things", "SELECT things"]
    for q in queries:
        assert q["trace_id"] == s["trace_id"] and q["parent_span_id"] == s["span_id"]
        assert q["db_system"] == "sqlite"
        assert q["start_time"] >= s["start_time"]
    # placeholders kept, values never
    assert queries[0]["attributes"]["db.statement"] == "SELECT name FROM things WHERE id = ?"
    assert "'a'" not in str(rows)


def test_errors_and_failed_queries(setup):
    client, rows, _ = setup
    assert client.get("/api/broken").status_code == 503
    s = next(r for r in rows if r["kind"] == 2)
    q = next(r for r in rows if r["kind"] == 3)
    assert s["is_error"] and s["http_status"] == 503 and s["status_code"] == 2
    assert q["is_error"] and q["name"] == "SELECT missing_table" and "OperationalError" in q["status_message"]


def test_skipped_paths_and_sampling(setup, monkeypatch):
    client, rows, _ = setup
    client.get("/api/health")
    client.get("/plain")
    assert rows == []
    monkeypatch.setenv("PLATFORM_SELF_TRACE_SAMPLE", "0")
    client.get("/api/things/2")
    assert rows == []


def test_queries_outside_requests_are_ignored(setup):
    _, rows, factory = setup
    with factory() as db:
        db.execute(text("SELECT 1")).all()
    assert rows == []


def test_flusher_writes_spans(setup):
    client, rows, factory = setup
    client.get("/api/things/1")
    self_trace._buffer.clear()
    self_trace._buffer.extend(rows)
    assert self_trace._Flusher(factory).flush() == 3
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(TraceSpan)) == 3
        assert db.scalar(select(func.count()).select_from(TraceSpan).where(TraceSpan.kind == 2)) == 1
    assert not self_trace._buffer


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("PLATFORM_SELF_TRACE", raising=False)
    assert not self_trace.enabled()
    from app.main import app
    assert not any(m.cls is self_trace.SelfTraceMiddleware for m in app.user_middleware)
