"""agent/appmon.py: Docker (mocked Engine API) and systemd parsing. Read-only by design."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "agent"))
import appmon  # noqa: E402

LIST = [{"Id": "a" * 64, "Names": ["/web"], "Image": "nginx:1.27", "State": "running", "Status": "Up 2 hours"},
        {"Id": "b" * 64, "Names": ["/job"], "Image": "busybox", "State": "exited", "Status": "Exited (3) 1 minute ago"}]
INSPECT = {"a": {"RestartCount": 2, "State": {"ExitCode": 0, "Health": {"Status": "healthy"}, "OOMKilled": False},
                 "HostConfig": {"RestartPolicy": {"Name": "always"}}},
           "b": {"RestartCount": 0, "State": {"ExitCode": 3, "OOMKilled": True}, "HostConfig": {"RestartPolicy": {"Name": ""}}}}


def _stats(total, system, rx):
    return {"cpu_stats": {"cpu_usage": {"total_usage": total}, "system_cpu_usage": system, "online_cpus": 4},
            "memory_stats": {"usage": 300 * 1024 ** 2, "limit": 1024 ** 3, "stats": {"inactive_file": 100 * 1024 ** 2}},
            "networks": {"eth0": {"rx_bytes": rx, "tx_bytes": rx // 2}}, "pids_stats": {"current": 5}}


def test_docker_snapshot(monkeypatch):
    samples = iter([_stats(1_000, 10_000, 0), _stats(1_500, 12_000, 1024 * 60)])
    calls = []

    def fake_get(path, timeout=8):
        calls.append(path)
        if path == "/info":
            return {"ServerVersion": "27.0", "ContainersRunning": 1, "ContainersStopped": 1, "Containers": 2, "Images": 3}
        if path.startswith("/containers/json"):
            return LIST
        if path.endswith("/json"):
            return INSPECT[path.split("/")[2][0]]
        return next(samples)
    monkeypatch.setattr(appmon, "IS_WIN", False)
    monkeypatch.setattr(appmon.os.path, "exists", lambda p: True)
    monkeypatch.setattr(appmon, "_http_get", fake_get)
    times = iter([100.0, 160.0])
    monkeypatch.setattr(appmon.time, "time", lambda: next(times))
    appmon._cprev.clear()
    appmon.docker()
    d = appmon.docker()
    assert {k: d[k] for k in ("version", "running", "stopped", "images")} == {"version": "27.0", "running": 1, "stopped": 1, "images": 3}
    job, web = d["containers"]                                  # exited sorts before running
    assert (job["name"], job["exit_code"], job["oom_killed"], job["restart_policy"]) == ("job", 3, True, "no")
    assert (web["health"], web["restart_count"], web["restart_policy"]) == ("healthy", 2, "always")
    assert web["mem_used_mb"] == 200.0 and web["mem_limit_mb"] == 1024.0 and web["pids"] == 5
    assert web["cpu_percent"] == 100.0                           # 500 / 2000 * 4 CPUs
    assert web["net_rx_kbs"] == 1.0                              # 60 KB over 60 s
    assert all(c.startswith("/") and "stats" in c or "json" in c or c == "/info" for c in calls)   # GET-only paths


def test_docker_absent_or_unreadable(monkeypatch):
    monkeypatch.setattr(appmon, "IS_WIN", False)
    monkeypatch.setattr(appmon.os.path, "exists", lambda p: False)
    assert appmon.docker() is None
    monkeypatch.setattr(appmon.os.path, "exists", lambda p: True)

    def denied(path, timeout=8):
        raise PermissionError(13, "denied")
    monkeypatch.setattr(appmon, "_http_get", denied)
    assert "permission" in appmon.docker()["error"].lower()


SHOW = """Id=nginx.service
Description=nginx web server
LoadState=loaded
ActiveState=active
SubState=running
UnitFileState=enabled
NRestarts=3
MainPID=812
ActiveEnterTimestampMonotonic=1000000000
MemoryCurrent=52428800
CPUUsageNSec=2000000000
Result=success
Type=notify
ConditionResult=yes

Id=pm2-app.service
Description=PM2
LoadState=loaded
ActiveState=failed
SubState=failed
UnitFileState=enabled
NRestarts=5
MainPID=0
ActiveEnterTimestampMonotonic=0
MemoryCurrent=[not set]
CPUUsageNSec=[not set]
Result=exit-code
Type=forking
ConditionResult=yes

Id=setup.service
Description=One-time setup
LoadState=loaded
ActiveState=inactive
SubState=dead
UnitFileState=enabled
NRestarts=0
MainPID=0
ActiveEnterTimestampMonotonic=0
MemoryCurrent=18446744073709551615
CPUUsageNSec=[not set]
Result=success
Type=oneshot
ConditionResult=yes

Id=postgresql.service
Description=PostgreSQL
LoadState=loaded
ActiveState=inactive
SubState=dead
UnitFileState=enabled
NRestarts=0
MainPID=0
ActiveEnterTimestampMonotonic=0
MemoryCurrent=[not set]
CPUUsageNSec=[not set]
Result=success
Type=notify
ConditionResult=yes
"""


def test_systemd_parsing(monkeypatch):
    def fake_run(cmd):
        if "list-units" in cmd:
            return "nginx.service loaded active running nginx\npm2-app.service loaded failed failed PM2\n"
        return SHOW
    monkeypatch.setattr(appmon, "_run", fake_run)
    monkeypatch.setattr(appmon, "_uptime", lambda: 4600.0)
    appmon._sprev.clear()
    s = appmon.systemd_services()
    assert (s["running"], s["failed"], s["inactive"], s["total"]) == (1, 1, 2, 4)
    names = [u["name"] for u in s["units"]]
    assert names == ["pm2-app.service", "postgresql.service", "nginx.service"]   # failed, stopped-but-enabled, running
    nginx = s["units"][2]
    assert (nginx["restarts"], nginx["pid"], nginx["active_secs"], nginx["mem_mb"]) == (3, 812, 3600, 50.0)
    assert s["units"][0]["result"] == "exit-code" and "mem_mb" not in s["units"][0]


def test_collect_is_throttled(monkeypatch):
    monkeypatch.setattr(appmon, "docker", lambda: None)
    monkeypatch.setattr(appmon, "services", lambda: {"manager": "systemd"})
    appmon._last["t"] = 0.0
    assert set(appmon.collect(60)) == {"docker_info", "services_info"}
    assert appmon.collect(60) == {}                             # again within the minute: nothing
