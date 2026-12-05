"""
Plain-language questions over the metric tables (SQL terminal → "Ask").

Gemini turns the question into one SELECT. That SELECT runs exactly like a
query typed into the terminal (sql_terminal.run: single statement, read-only
transaction, statement timeout, the infrapulse_terminal role that can only
read machine_* tables and log_entries), so a bad or malicious answer from the
model can't do more than a person at the terminal could. The SQL is always
shown next to the result.
"""
from __future__ import annotations

import re

from app.services import ai_review, sql_terminal

MAX_QUESTION = 500
MAX_MACHINES = 80


def schema_text(machines: list[dict], columns: dict[str, list[tuple[str, str]]]) -> str:
    L = ["Servers (one metric table each; ts is the sample time, UTC):"]
    for r in machines[:MAX_MACHINES]:
        L.append(f"  {r['table_name']}: {r['system_name']} at {r['location']}")
    if len(machines) > MAX_MACHINES:
        L.append(f"  … and {len(machines) - MAX_MACHINES} more")
    for t, cols in columns.items():
        L.append(f"Columns of {t}: " + ", ".join(f"{c} ({d})" for c, d in cols))
    return "\n".join(L)


def build_prompt(question: str, schema: str) -> str:
    return "\n".join([
        "You write one PostgreSQL SELECT query that answers the question below.",
        "Rules:",
        "- Output only the SQL, no explanation, no markdown fences.",
        "- One statement, starting with SELECT or WITH. Never modify data.",
        "- Only these tables exist for you: the machine_* metric tables listed and log_entries.",
        "- Quote table names with double quotes. Use now() - interval '…' for time ranges.",
        "- When comparing servers, UNION ALL one SELECT per table and add a literal server name column.",
        "- Return at most 500 rows (add LIMIT). Round numbers to 1 decimal.",
        "",
        schema,
        "",
        f"Question: {question}",
    ])


def extract_sql(answer: str) -> str:
    """The model's SQL without fences or a trailing explanation."""
    text = answer.strip()
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, re.S | re.I)
    if m:
        text = m.group(1).strip()
    m = re.search(r"\b(WITH|SELECT)\b", text, re.I)
    if not m:
        raise sql_terminal.TerminalError("The AI didn't return a query. Try asking more precisely.", 502)
    return text[m.start():].strip().rstrip(";").strip()


def ask(question: str, machines: list[dict], columns: dict, llm=ai_review.review, run=sql_terminal.run) -> dict:
    q = (question or "").strip()
    if not q:
        raise sql_terminal.TerminalError("Type a question.")
    if len(q) > MAX_QUESTION:
        raise sql_terminal.TerminalError(f"Keep the question under {MAX_QUESTION} characters.")
    try:
        answer = llm(build_prompt(q, schema_text(machines, columns)))
    except ai_review.ReviewError as e:
        raise sql_terminal.TerminalError(str(e), e.status) from e
    query = extract_sql(answer)
    try:
        return {**run(query), "question": q}
    except sql_terminal.TerminalError as e:
        e.args = (f"{e} (the AI wrote: {query[:300]})",)
        raise
