"""agent/logmon.py: classification, file tailing, journald and Event Log parsing; ingest validation."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "agent"))
import logmon  # noqa: E402


def test_classify():
    assert logmon.classify("kernel: Out of memory: Killed process 123") == "critical"
    assert logmon.classify("Traceback (most recent call last):") == "error"
    assert logmon.classify("WARNING: disk almost full") == "warning"
    assert logmon.classify("Started session 4") == "info"
    assert logmon.classify("plain stderr line", "warning") == "warning"


def test_file_tail_starts_at_end_and_follows_rotation(tmp_path, monkeypatch):
    monkeypatch.setattr(logmon, "MIN_LEVEL", "warning")
    f = tmp_path / "app.log"
    f.write_text("old error that must not be shipped\n")
    t = logmon.FileTail(str(f))
    assert t.read() == []
    with f.open("a") as fh:
        fh.write("all good\nERROR: db down\npartial warn")
    got = t.read()
    assert [e["message"] for e in got] == ["ERROR: db down"] and got[0]["level"] == "error"
    with f.open("a") as fh:
        fh.write("ing line\n")
    assert t.read()[0]["message"] == "partial warning line"
    f.unlink()
    f.write_text("fatal: after rotation\n")
    assert t.read()[0]["level"] == "critical"


def test_fold_repeats():
    def e(m):
        return logmon.entry(0, "error", "s", "a", m)
    out = logmon.fold_repeats([e("x"), e("x"), e("x"), e("y")])
    assert [o["message"] for o in out] == ["x (repeated 3 times)", "y"]


def test_journal_parsing(monkeypatch):
    lines = [
        {"__CURSOR": "c1", "PRIORITY": "3", "__REALTIME_TIMESTAMP": "1764800000000000",
         "SYSLOG_IDENTIFIER": "nginx", "_SYSTEMD_UNIT": "nginx.service", "MESSAGE": "upstream timed out"},
        {"__CURSOR": "c2", "PRIORITY": "4", "__REALTIME_TIMESTAMP": "1764800001000000",
         "SYSLOG_IDENTIFIER": "kernel", "MESSAGE": [104, 105]},
    ]
    calls = []

    class R:
        stdout = "\n".join(json.dumps(x) for x in lines)

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return R()
    monkeypatch.setattr(logmon.subprocess, "run", fake_run)
    j = logmon.Journal()
    got = j.read()
    assert got[0]["level"] == "error" and got[0]["source"] == "journal:nginx.service" and got[0]["app"] == "nginx"
    assert got[1]["message"] == "hi" and got[1]["level"] == "warning"
    assert "--since" in calls[0] and j.cursor == "c2"
    j.read()
    assert calls[1][-2:] == ["--after-cursor", "c2"]


EVENTS = """<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><Provider Name='disk'/>
<EventID>7</EventID><Level>2</Level><TimeCreated SystemTime='2026-12-04T10:15:30.1234567Z'/><EventRecordID>42</EventRecordID></System>
<RenderingInfo Culture='en-US'><Message>The device has a bad block.</Message></RenderingInfo></Event>
<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><Provider Name='Service Control Manager'/>
<EventID>7034</EventID><Level>3</Level><TimeCreated SystemTime='2026-12-04T10:15:31Z'/><EventRecordID>43</EventRecordID></System>
<EventData><Data>Spooler</Data><Data>1</Data></EventData></Event>"""


def test_event_log_parsing():
    got = logmon.parse_events(EVENTS, "System")
    assert [r for r, _ in got] == [42, 43]
    e = got[0][1]
    assert e["level"] == "error" and e["app"] == "disk" and e["message"] == "[7] The device has a bad block."
    assert e["ts"].startswith("2026-12-04T10:15:30")
    assert got[1][1]["level"] == "warning" and got[1][1]["message"] == "[7034] Spooler | 1"


def test_event_log_tracks_record_ids(monkeypatch):
    monkeypatch.setattr(logmon, "MIN_LEVEL", "warning")
    queries = []

    class R:
        stdout = EVENTS

    def fake_run(cmd, **kw):
        queries.append(cmd[3])
        return R()
    monkeypatch.setattr(logmon.subprocess, "run", fake_run)
    ev = logmon.EventLog("System")
    assert [e["message"][:4] for e in ev.read()] == ["[7] ", "[703"]
    assert "timediff" in queries[0] and "Level=3" in queries[0]
    ev.read()
    assert "EventRecordID > 43" in queries[1]


def test_collector_keeps_unsent_entries(monkeypatch):
    c = logmon.Collector.__new__(logmon.Collector)
    c.journal, c.events, c.pending = None, [], []
    batches = iter([[logmon.entry(1, "error", "f", "", "a")], [logmon.entry(2, "error", "f", "", "b")]])

    class Src:
        source = "f"

        def read(self):
            return next(batches)
    c.files = {"f": Src()}
    assert [e["message"] for e in c.collect()] == ["a"]
    assert [e["message"] for e in c.collect()] == ["a", "b"]     # "a" was never confirmed
    c.sent(2)
    assert c.pending == []


def test_ingest_cleans_entries():
    sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "server"))
    import main
    rows = main._clean_log_entries([
        {"ts": "2026-12-04T10:00:00Z", "level": "ERROR", "source": "s", "app": "a", "message": "boom\x00\x07"},
        {"level": "nope", "message": "x"}, {"level": "error", "message": "   "}, "junk",
        {"ts": "1999-01-01T00:00:00", "level": "warning", "message": "m" * 5000},
    ])
    assert len(rows) == 2 and rows[0][3] == "error" and rows[0][4] == "boom"
    assert len(rows[1][4]) == 4000 and rows[1][0].year >= 2026
