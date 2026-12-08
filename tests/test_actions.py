"""agent/actions.py: opt-in, refusals, age limit, target checks; restarts with mocked PM2 / Docker / systemctl."""
import json
import pathlib
import subprocess
import sys
import time
from datetime import datetime, timezone

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "agent"))
import actions  # noqa: E402


def item(action, target, age=0, id_=1):
    ts = datetime.fromtimestamp(time.time() - age, timezone.utc).isoformat()
    return {"id": id_, "action": action, "target": target, "approved_at": ts}


@pytest.fixture(autouse=True)
def _allow(monkeypatch):
    monkeypatch.setattr(actions, "ALLOWED", {"pm2_restart", "service_restart", "docker_restart"})


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("INFRAPULSE_ACTIONS", raising=False)
    monkeypatch.delenv("REFORMMED_ACTIONS", raising=False)
    assert actions._env_allowed() == set()
    monkeypatch.setenv("INFRAPULSE_ACTIONS", "pm2_restart, shell , docker_restart")
    assert actions._env_allowed() == {"pm2_restart", "docker_restart"}          # unknown names ignored


def test_refuses_unknown_disabled_and_old(monkeypatch):
    ok, out = actions.execute(item("run_shell", {"cmd": "id"}))
    assert not ok and "not an action this agent knows" in out
    monkeypatch.setattr(actions, "ALLOWED", {"pm2_restart"})
    ok, out = actions.execute(item("docker_restart", {"container": "web"}))
    assert not ok and "not enabled on this machine" in out
    ok, out = actions.execute(item("pm2_restart", {"name": "x"}, age=actions.MAX_AGE_SECS + 60))
    assert not ok and "older than 15 minutes" in out
    ok, out = actions.execute({"id": 1, "action": "pm2_restart", "target": {"name": "x"}})
    assert not ok and "no approval time" in out


@pytest.mark.parametrize("action, target", [
    ("pm2_restart", {"name": "$(reboot)"}), ("pm2_restart", {"name": "a;b"}), ("service_restart", {"unit": "--force"}),
    ("service_restart", {"unit": "x y"}), ("docker_restart", {"container": "`id`"}),
])
def test_bad_targets_never_reach_a_command(monkeypatch, action, target):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("no command may run for a bad target"))
    monkeypatch.setattr(actions, "_docker", lambda *a, **k: pytest.fail("Docker must not be called"))
    ok, out = actions.execute(item(action, target))
    assert not ok and out.startswith("Refused")


def _fake_pm2(calls, slow=False, stuck=False):
    """A PM2 daemon: restartProcessId bumps restart_time (unless stuck); slow = the reply times out anyway."""
    procs = {0: ("cam", 3), 1: ("cam", 3), 2: ("api", 0)}

    class Core:
        _pm2_result_cache = {"ts": 1}

        @staticmethod
        def _pm2_homes(force=False):
            return [{"user": "ubuntu", "home": "/home/ubuntu/.pm2", "issues": []}]

        @staticmethod
        def _pm2_rpc(sock, method, *args, timeout=None):
            calls.append((sock, method, args, timeout))
            if method == "getMonitorData":
                return [[{"name": n, "pm_id": i, "pm2_env": {"restart_time": r, "pm_uptime": 1, "status": "online"}}
                         for i, (n, r) in procs.items()]]
            if not stuck:
                n, r = procs[args[0]["id"]]
                procs[args[0]["id"]] = (n, r + 1)
            if slow:
                raise TimeoutError("timed out")
            return []
    return Core


def test_pm2_restart_uses_rpc(monkeypatch):
    calls = []
    monkeypatch.setitem(sys.modules, "agent", _fake_pm2(calls))
    ok, out = actions.execute(item("pm2_restart", {"name": "cam", "user": "ubuntu"}))
    assert ok and "2 processes" in out and "online" in out
    restarts = [c for c in calls if c[1] == "restartProcessId"]
    assert [c[2][0]["id"] for c in restarts] == [0, 1] and all(c[3] == actions.PM2_RESTART_TIMEOUT for c in restarts)
    ok, out = actions.execute(item("pm2_restart", {"name": "nope"}))
    assert not ok and "No PM2 app named 'nope'" in out


def test_pm2_restart_slow_reply_still_counts_when_it_restarted(monkeypatch):
    monkeypatch.setitem(sys.modules, "agent", _fake_pm2([], slow=True))
    ok, out = actions.execute(item("pm2_restart", {"name": "cam"}))
    assert ok and "Restarted PM2 app 'cam'" in out


def test_pm2_restart_that_did_not_happen_fails(monkeypatch):
    monkeypatch.setattr(actions, "PM2_VERIFY_SECS", 0)
    monkeypatch.setitem(sys.modules, "agent", _fake_pm2([], slow=True, stuck=True))
    ok, out = actions.execute(item("pm2_restart", {"name": "cam"}))
    assert not ok and "did not restart" in out


def test_service_restart_checks_the_unit_exists(monkeypatch):
    monkeypatch.setattr(actions, "IS_WIN", False)
    ran = []

    def fake_run(cmd, **kw):
        ran.append(cmd)
        out = {"show": "loaded" if cmd[-1] == "nginx.service" else "not-found", "is-active": "active", "restart": ""}[cmd[1]]
        return subprocess.CompletedProcess(cmd, 0, out, "")
    monkeypatch.setattr(subprocess, "run", fake_run)
    ok, out = actions.execute(item("service_restart", {"unit": "nginx"}))
    assert ok and "now active" in out and ["systemctl", "restart", "--", "nginx.service"] in ran
    ok, out = actions.execute(item("service_restart", {"unit": "ghost"}))
    assert not ok and "No systemd unit" in out and ["systemctl", "restart", "--", "ghost.service"] not in ran


def test_docker_restart(monkeypatch):
    def fake(method, path, timeout=60):
        if method == "GET":
            return 200, json.dumps([{"Id": "a" * 64, "Names": ["/web"]}]).encode()
        assert path == f"/containers/{'a' * 64}/restart?t=10"
        return 204, b""
    monkeypatch.setattr(actions, "_docker", fake)
    ok, out = actions.execute(item("docker_restart", {"container": "web"}))
    assert ok and "aaaaaaaaaaaa" in out
    ok, out = actions.execute(item("docker_restart", {"container": "db"}))
    assert not ok and "No container named 'db'" in out


def test_poll_reports_results(monkeypatch):
    posts = []

    class Resp:
        def __init__(self, code, body):
            self.status_code, self._b = code, body

        def json(self):
            return self._b

    def fake_post(url, json=None, headers=None, timeout=None):
        posts.append((url, json))
        if url.endswith("/actions/poll"):
            return Resp(200, {"actions": [item("docker_restart", {"container": "x;y"}, id_=7)]})
        return Resp(200, {})
    monkeypatch.setattr(actions._http, "post", fake_post)   # keep-alive session
    actions._last.update(t=0.0, unsupported=False)
    assert actions.poll("http://s", "machine_a", {}) == 1
    assert posts[0][1]["allowed"] == ["docker_restart", "pm2_restart", "service_restart"]
    assert posts[1][0].endswith("/actions/result") and posts[1][1]["id"] == 7 and posts[1][1]["ok"] is False


def test_unsent_result_is_retried_next_poll(monkeypatch):
    posts, down = [], {"on": True}

    class Resp:
        def __init__(self, code, body):
            self.status_code, self._b = code, body

        def json(self):
            return self._b

    def fake_post(url, json=None, headers=None, timeout=None):
        posts.append(url)
        if url.endswith("/actions/poll"):
            return Resp(200, {"actions": [item("docker_restart", {"container": "x;y"}, id_=8)] if len(posts) == 1 else []})
        if down["on"]:
            raise actions.requests.ConnectionError("server restarting")
        return Resp(200, {})
    monkeypatch.setattr(actions._http, "post", fake_post)
    monkeypatch.setattr(actions.time, "sleep", lambda s: None)
    actions._unsent.clear()
    actions._last.update(t=0.0, unsupported=False)
    actions.poll("http://s", "machine_a", {})
    assert len(actions._unsent) == 1                       # kept
    down["on"] = False
    actions._last.update(t=0.0)
    actions.poll("http://s", "machine_a", {})
    assert actions._unsent == [] and posts[-1].endswith("/actions/result")
