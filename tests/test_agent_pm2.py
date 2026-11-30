"""
Monitor agent PM2 polling (agent/agent.py). Regression tests for the
22-23 Nov 2026 incident on 192.168.3.25: the agent's `pm2 jlist` started a
second PM2 daemon inside reformmed-agent.service, and its workers lost the
render group.

The agent must stay read-only. It must never start a PM2 client, daemon or
worker, and it must fail closed (report, don't query) whenever the daemon
for a PM2_HOME is missing, duplicated or ambiguously owned.
"""
import importlib.util
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _stub(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    return mod


def _load_agent():
    # The agent's runtime deps aren't part of the web app's requirements; stub
    # whatever is missing. The functions under test don't touch them.
    class _E(Exception):
        pass
    stubs = {
        "psutil": dict(NoSuchProcess=_E, AccessDenied=_E, ZombieProcess=_E,
                       STATUS_ZOMBIE="zombie", process_iter=lambda *a, **k: iter(())),
        "requests": {},
        "dotenv": dict(load_dotenv=lambda *a, **k: None),
    }
    for name, attrs in stubs.items():
        try:
            __import__(name)
        except ImportError:
            sys.modules[name] = _stub(name, **attrs)
    spec = importlib.util.spec_from_file_location("reformmed_agent", os.path.join(ROOT, "agent", "agent.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


agent = _load_agent()


# ── amp / axon framing ────────────────────────────────────────────────────

def test_amp_frame_layout_matches_axon():
    frame = agent._amp_encode([{"a": 1}, "id"])
    assert frame[0] == 0x12                       # version 1, 2 args
    (n1,) = struct.unpack(">I", frame[1:5])
    assert frame[5:5 + n1] == b'j:{"a": 1}'
    (n2,) = struct.unpack(">I", frame[5 + n1:9 + n1])
    assert frame[9 + n1:9 + n1 + n2] == b"s:id"


def _fake_daemon(server_sock, reply_body, extra_before=None):
    """Plays PM2's rep socket: read one request, answer it."""
    def run():
        import time
        req = agent._amp_read(server_sock, time.monotonic() + 5)
        seen.append(req)
        if extra_before is not None:                # an unrelated reply first
            server_sock.sendall(agent._amp_encode([extra_before, "other:1"]))
        server_sock.sendall(agent._amp_encode([reply_body, req[-1]]))
    seen = []
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, seen


def test_axon_call_getmonitordata_roundtrip():
    a, b = socket.socketpair()
    procs = [{"name": "bodycraft_axelera_chip_1", "pm_id": 0, "pid": 42,
              "pm2_env": {"status": "online"}, "monit": {"cpu": 5, "memory": 1024}}]
    t, seen = _fake_daemon(b, {"args": [procs]}, extra_before={"args": []})
    try:
        result = agent._axon_call(a, "getMonitorData", {}, timeout=5)
    finally:
        t.join(5)
        a.close(); b.close()
    assert seen[0][0] == {"type": "call", "method": "getMonitorData", "args": [{}]}
    assert isinstance(seen[0][1], str)
    assert result == [procs]


def test_axon_call_error_reply_raises():
    a, b = socket.socketpair()
    t, _ = _fake_daemon(b, {"error": "boom"})
    try:
        with pytest.raises(RuntimeError, match="boom"):
            agent._axon_call(a, "getMonitorData", {}, timeout=5)
    finally:
        t.join(5)
        a.close(); b.close()


def test_axon_call_times_out_instead_of_hanging():
    a, b = socket.socketpair()
    try:
        with pytest.raises((TimeoutError, socket.timeout)):
            agent._axon_call(a, "getMonitorData", {}, timeout=0.3)
    finally:
        a.close(); b.close()


# ── /proc/net/unix parsing ────────────────────────────────────────────────

def test_parse_unix_listeners_only_listening():
    text = (
        "Num       RefCount Protocol Flags    Type St Inode Path\n"
        "0000000000000000: 00000002 00000000 00010000 0001 01 1001 /home/reformmed/.pm2/rpc.sock\n"
        "0000000000000000: 00000003 00000000 00000000 0001 03 1002 /home/reformmed/.pm2/rpc.sock\n"
        "0000000000000000: 00000002 00000000 00010000 0001 01 1003 /home/reformmed/.pm2/pub.sock\n"
        "0000000000000000: 00000002 00000000 00010000 0001 01 1004 @abstract\n"
        "0000000000000000: 00000002 00000000 00000000 0002 01 1005\n"
    )
    assert agent._parse_unix_listeners(text) == {
        "/home/reformmed/.pm2/rpc.sock": {"1001"},
        "/home/reformmed/.pm2/pub.sock": {"1003"},
    }


# ── ownership assessment (fail closed) ────────────────────────────────────

def _state(**kw):
    st = {"daemons": {100}, "pidfile": 100, "pidfile_stale": False,
          "rpc": {100}, "pub": {100}, "units": {100: "pm2-reformmed.service"},
          "main_pids": {"pm2-reformmed.service": 100}}
    st.update(kw)
    return st


def test_healthy_daemon_is_queryable():
    assert agent._assess_pm2_home(_state(), "reformmed-agent.service") == (100, [])


def test_incident_two_daemons_fails_closed():
    """The exact 22 Nov layout: agent-spawned 1677214 owns the sockets, systemd's 1677226 owns pm2.pid."""
    st = {"daemons": {1677214, 1677226}, "pidfile": 1677226, "pidfile_stale": False,
          "rpc": {1677214}, "pub": {1677214},
          "units": {1677214: "reformmed-agent.service", 1677226: "pm2-reformmed.service"},
          "main_pids": {"pm2-reformmed.service": 1677226}}
    pid, issues = agent._assess_pm2_home(st, "reformmed-agent.service")
    assert pid is None
    cats = {c for c, _ in issues}
    assert {"duplicate daemons", "socket/pid mismatch", "daemon in agent cgroup"} <= cats
    text = " ".join(d for _, d in issues)
    assert "1677214" in text and "1677226" in text


@pytest.mark.parametrize("kw, cat", [
    ({"rpc": {200}}, "socket/pid mismatch"),          # sockets held by another process
    ({"pub": set()}, "socket/pid mismatch"),          # no listener
    ({"pidfile": None}, "socket/pid mismatch"),       # pm2.pid missing
    ({"pidfile": 999}, "socket/pid mismatch"),        # pm2.pid disagrees
    ({"main_pids": {"pm2-reformmed.service": 555}}, "not service MainPID"),
    ({"units": {100: "reformmed-agent.service"}, "main_pids": {}}, "daemon in agent cgroup"),
])
def test_ambiguous_ownership_fails_closed(kw, cat):
    pid, issues = agent._assess_pm2_home(_state(**kw), "reformmed-agent.service")
    assert pid is None
    assert cat in {c for c, _ in issues}


def test_dead_daemon_with_stale_pidfile_is_reported():
    pid, issues = agent._assess_pm2_home(
        _state(daemons=set(), pidfile=818625, pidfile_stale=True, rpc=set(), pub=set(), units={}, main_pids={}))
    assert pid is None and issues[0][0] == "not running"


def test_cleanly_stopped_home_has_no_issues():
    pid, issues = agent._assess_pm2_home(
        _state(daemons=set(), pidfile=None, rpc=set(), pub=set(), units={}, main_pids={}))
    assert (pid, issues) == (None, [])


# ── get_pm2_processes: never spawns anything ──────────────────────────────

@pytest.fixture
def no_spawning(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError(f"agent tried to spawn a process: {a!r}")
    for name in ("run", "Popen", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    monkeypatch.setattr(os, "popen", forbidden)
    agent._pm2_result_cache.update(ts=0.0, procs=[])
    agent._pm2_logged_issues.clear()


def _home(**kw):
    h = {"user": "reformmed", "home": "/home/reformmed/.pm2", "pid": 100, "daemons": [100], "issues": []}
    h.update(kw)
    return h


@pytest.mark.parametrize("home", [
    _home(pid=None, daemons=[1677214, 1677226],
          issues=[("duplicate daemons", "2 daemons"), ("daemon in agent cgroup", "pid 1677214")]),
    _home(pid=None, daemons=[], issues=[("not running", "pm2.pid names dead pid 818625")]),
])
def test_unhealthy_home_reported_not_queried(monkeypatch, no_spawning, home):
    monkeypatch.setattr(agent, "_pm2_homes", lambda force=False: [home])
    monkeypatch.setattr(agent, "_pm2_rpc", lambda *a: pytest.fail("queried an unhealthy PM2_HOME"))
    procs = agent.get_pm2_processes()
    assert len(procs) == 1
    entry = procs[0]
    assert entry["status"] == "errored" and entry["pm2_user"] == "reformmed"
    assert entry["name"].startswith("⚠ PM2 daemon reformmed:")


def test_healthy_home_queried_over_socket_only(monkeypatch, no_spawning):
    calls = []
    def fake_rpc(path, method, *args):
        calls.append((path, method, args))
        return [[{"name": "chennai_cash_counter_cam12_camera", "pm_id": 4, "pid": 77,
                  "pm2_env": {"status": "online", "restart_time": 3, "pm_uptime": 0},
                  "monit": {"cpu": 12, "memory": 200 * 1024 ** 2}}]]
    monkeypatch.setattr(agent, "_pm2_homes", lambda force=False: [_home()])
    monkeypatch.setattr(agent, "_pm2_rpc", fake_rpc)
    procs = agent.get_pm2_processes()
    assert calls == [(os.path.join("/home/reformmed/.pm2", "rpc.sock"), "getMonitorData", ({},))]
    assert procs[0]["name"] == "chennai_cash_counter_cam12_camera"
    assert procs[0]["restarts"] == 3 and procs[0]["mem_mb"] == 200.0


def test_unreachable_socket_reported_not_retried_via_cli(monkeypatch, no_spawning):
    def refused(*a):
        raise ConnectionRefusedError("no listener")
    monkeypatch.setattr(agent, "_pm2_homes", lambda force=False: [_home()])
    monkeypatch.setattr(agent, "_pm2_rpc", refused)
    procs = agent.get_pm2_processes()
    assert [p["status"] for p in procs] == ["errored"]
    assert "unreachable" in procs[0]["name"]


def test_issue_entry_parses_as_down_on_dashboard():
    from blueprints.servers import parse_pm2
    entry = agent._pm2_issue_entry(_home(), [("duplicate daemons", "x")])
    parsed = parse_pm2(json.dumps([entry]))
    assert parsed[0]["status"] == "errored" and parsed[0]["user"] == "reformmed"
