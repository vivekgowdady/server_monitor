"""Plain-language questions → SQL → the read-only terminal."""
import pytest

from app.services import ai_review, nl_query, sql_terminal

MACHINES = [{"table_name": "machine_srv1", "system_name": "srv1", "location": "HQ"}]
COLS = {"machine_srv1": [("ts", "timestamp"), ("cpu_usage", "real")]}


def test_extract_sql_strips_fences_and_chatter():
    assert nl_query.extract_sql("```sql\nSELECT 1;\n```") == "SELECT 1"
    assert nl_query.extract_sql("Here you go: WITH x AS (SELECT 1) SELECT * FROM x;") == "WITH x AS (SELECT 1) SELECT * FROM x"
    with pytest.raises(sql_terminal.TerminalError):
        nl_query.extract_sql("I can't answer that.")


def test_prompt_lists_tables_and_question():
    p = nl_query.build_prompt("busiest server?", nl_query.schema_text(MACHINES, COLS))
    assert "machine_srv1: srv1 at HQ" in p and "cpu_usage (real)" in p and p.endswith("Question: busiest server?")


def test_ask_runs_the_model_sql_through_the_terminal():
    seen = {}

    def run(q):
        seen["sql"] = q
        return {"columns": ["n"], "rows": [[1]], "count": 1, "truncated": False, "ms": 1.0, "sql": q}
    out = nl_query.ask("how many rows?", MACHINES, COLS, llm=lambda p: 'SELECT count(*) AS n FROM "machine_srv1"', run=run)
    assert out["question"] == "how many rows?" and seen["sql"].startswith("SELECT count(*)")


def test_model_cannot_write():
    # The real check() refuses it before the database is touched.
    with pytest.raises(sql_terminal.TerminalError) as e:
        nl_query.ask("drop it", MACHINES, COLS, llm=lambda p: "SELECT 1; DROP TABLE users", run=sql_terminal.check)
    assert "AI wrote" in str(e.value)


def test_llm_errors_surface_with_status():
    def boom(p):
        raise ai_review.ReviewError("busy", 429)
    with pytest.raises(sql_terminal.TerminalError) as e:
        nl_query.ask("x", MACHINES, COLS, llm=boom)
    assert e.value.status == 429


def test_endpoint_needs_key_and_admin(client, monkeypatch):
    from tests.conftest import HDR
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "Admin@123"}, headers=HDR).status_code == 200
    assert client.post("/api/terminal/ask", json={"question": "x"}, headers=HDR).status_code == 503
