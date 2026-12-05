"""
Live updates over server-sent events.

GET /api/events keeps a stream open and sends `incidents` whenever an incident
is opened, acknowledged, assigned, noted, notified or resolved, so open pages
refresh at once instead of waiting for their next poll. Events carry only a
counter — pages fetch what changed through the normal, access-checked APIs —
so nothing leaks to an account that can't see the incident.

No database connection is held while a stream is open: the sign-in check runs
before streaming starts (FastAPI closes request sessions then), and each poll
opens and closes its own short session. Streams end after a few minutes and the
browser reconnects, which re-checks the session (sign-out, revoked, idle).
All open streams share one cached reading of the latest event id, so the
database sees about one query per POLL_SECS however many browsers are open.
"""
import asyncio
import json
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from app.api.deps import current_user
from app.models.incident import IncidentEvent
from app.models.user import User

router = APIRouter(tags=["events"])

POLL_SECS = 3.0
KEEPALIVE_SECS = 20.0
MAX_STREAM_SECS = 300.0


def latest_incident_event() -> int:
    from app.core.db import session_factory  # noqa: PLC0415
    with session_factory() as db:
        return db.scalar(select(func.max(IncidentEvent.id))) or 0


_shared = {"at": float("-inf"), "value": 0}


def _shared_latest() -> int:
    """latest_incident_event(), reused for POLL_SECS across every stream."""
    now = time.monotonic()
    if now - _shared["at"] >= POLL_SECS * 0.9:
        _shared["value"], _shared["at"] = latest_incident_event(), now
    return _shared["value"]


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def stream(request: Request, latest=None):
    latest = latest or _shared_latest
    last = await run_in_threadpool(latest)
    started = beat = time.monotonic()
    # Tell the browser how long to wait before reconnecting, and that we're live.
    yield "retry: 5000\n" + _sse("hello", {"incidents": last})
    while time.monotonic() - started < MAX_STREAM_SECS:
        await asyncio.sleep(POLL_SECS)
        if await request.is_disconnected():
            return
        try:
            now_id = await run_in_threadpool(latest)
        except Exception:
            continue                                  # a DB hiccup: try again next poll
        if now_id != last:
            last = now_id
            yield _sse("incidents", {"incidents": now_id})
            beat = time.monotonic()
        elif time.monotonic() - beat >= KEEPALIVE_SECS:
            yield ": keepalive\n\n"                   # keeps proxies from closing an idle stream
            beat = time.monotonic()


@router.get("/events")
def events(request: Request, _: User = Depends(current_user)):
    return StreamingResponse(stream(request), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
