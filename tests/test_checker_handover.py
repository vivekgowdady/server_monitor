"""The legacy checker stands down when the new platform runs the checks
(app_settings.platform_runs_checks, set in the platform's Alerts → Delivery)."""
import asyncio

import offline_checker


class FakeConn:
    def __init__(self, settings):
        self.settings = settings

    async def fetch(self, _q):
        return [{"key": k, "value": v} for k, v in self.settings.items()]


def _refresh(settings):
    return asyncio.run(offline_checker._refresh_smtp_and_master_switch(FakeConn(settings)))


def test_checker_runs_by_default():
    _refresh({})
    assert offline_checker._platform_owns_checks is False


def test_checker_stands_down_when_platform_owns_checks():
    _refresh({"platform_runs_checks": "1"})
    assert offline_checker._platform_owns_checks is True
    _refresh({"platform_runs_checks": "0"})
    assert offline_checker._platform_owns_checks is False


def test_main_loop_skips_machines_when_platform_owns_checks(monkeypatch):
    """One cycle with the switch on: no machine query, no status update, heartbeat still written."""
    queries, beats = [], []

    class Conn(FakeConn):
        async def fetch(self, q):
            queries.append(q)
            return await super().fetch(q)

        async def execute(self, q, *a):
            queries.append(q)

    class Acquire:
        async def __aenter__(self):
            return Conn({"platform_runs_checks": "1"})

        async def __aexit__(self, *a):
            return False

    class Pool:
        def acquire(self):
            return Acquire()

    async def create_pool(**_kw):
        return Pool()

    async def idle_loop(_executor):
        await asyncio.sleep(3600)

    class Stop(BaseException):  # main() catches Exception and keeps looping
        pass

    monkeypatch.setattr(offline_checker.asyncpg, "create_pool", create_pool)
    monkeypatch.setattr(offline_checker, "_ensure_monitor_tables", lambda: None)
    monkeypatch.setattr(offline_checker, "_dvr_loop", idle_loop)
    monkeypatch.setattr(offline_checker, "_dbmon_loop", idle_loop)
    monkeypatch.setattr(offline_checker, "_heartbeat", lambda: beats.append(1))
    real_sleep = asyncio.sleep

    async def sleep(s):
        if s == offline_checker.CHECK_INTERVAL_SECS:
            raise Stop
        await real_sleep(0)
    monkeypatch.setattr(offline_checker.asyncio, "sleep", sleep)

    try:
        asyncio.run(offline_checker.main())
    except Stop:
        pass
    assert queries == ["SELECT key, value FROM app_settings"]
    assert beats == [1]
