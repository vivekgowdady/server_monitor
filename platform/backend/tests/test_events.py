"""Live updates (server-sent events)."""
import asyncio

from app.api import events


class FakeRequest:
    def __init__(self, polls_before_disconnect=99):
        self.left = polls_before_disconnect

    async def is_disconnected(self):
        self.left -= 1
        return self.left < 0


def _collect(request, ids, monkeypatch, max_secs=60):
    monkeypatch.setattr(events, "POLL_SECS", 0)
    monkeypatch.setattr(events, "MAX_STREAM_SECS", max_secs)
    seq = iter(ids)
    last = [0]

    def latest():
        last[0] = next(seq, last[0])
        return last[0]

    async def run():
        return [chunk async for chunk in events.stream(request, latest)]
    return asyncio.run(run())


def test_stream_sends_only_changes(monkeypatch):
    out = _collect(FakeRequest(polls_before_disconnect=4), [5, 5, 6, 6, 9], monkeypatch)
    assert out[0].startswith("retry: 5000\nevent: hello")
    changes = [c for c in out if c.startswith("event: incidents")]
    assert changes == ['event: incidents\ndata: {"incidents": 6}\n\n', 'event: incidents\ndata: {"incidents": 9}\n\n']


def test_stream_ends_so_the_browser_reconnects(monkeypatch):
    out = _collect(FakeRequest(), [1], monkeypatch, max_secs=0)
    assert len(out) == 1          # hello, then the stream closes and the session is re-checked on reconnect


def test_events_need_sign_in(client):
    assert client.get("/api/events").status_code == 401


def test_streams_share_one_db_reading(monkeypatch):
    from app.api import events
    calls = []
    monkeypatch.setattr(events, "latest_incident_event", lambda: calls.append(1) or len(calls))
    monkeypatch.setattr(events, "_shared", {"at": float("-inf"), "value": 0})
    assert [events._shared_latest() for _ in range(50)] == [1] * 50     # 50 streams polling at once → 1 query
    events._shared["at"] -= events.POLL_SECS
    assert events._shared_latest() == 2 and len(calls) == 2
