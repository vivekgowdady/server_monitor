"""Windows agent exe: downloaded from the GitHub release when missing or newer; never half-written."""
import pytest

from app.services import windows_agent as wa

EXE_BYTES = b"MZ" + b"\0" * 2046


class Resp:
    def __init__(self, status=200, data=None, body=b""):
        self.status_code, self._data, self._body = status, data, body

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, n):
        yield self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def gh(tmp_path, monkeypatch):
    monkeypatch.setenv("PLATFORM_AGENT_FETCH", "1")
    monkeypatch.setattr(wa, "_last_try", 0.0)
    monkeypatch.setattr(wa, "EXE", tmp_path / "InfraPulseAgent.exe")
    monkeypatch.setattr(wa, "STAMP", tmp_path / "InfraPulseAgent.exe.json")
    release = {"assets": [{"id": 7, "name": "InfraPulseAgent.exe", "updated_at": "2026-12-08T10:00:00Z", "size": len(EXE_BYTES),
                           "browser_download_url": "https://example.invalid/exe"}]}
    calls = []

    def get(url, **kw):
        calls.append(url)
        if "api.github.com" in url:
            return Resp(data=release) if release else Resp(404)
        return Resp(body=release["assets"][0].get("body", EXE_BYTES))
    monkeypatch.setattr(wa.requests, "get", get)
    return release, calls


def test_downloads_once_then_only_when_newer(gh):
    release, calls = gh
    assert wa.download("o/r", "windows-agent") and wa.EXE.read_bytes() == EXE_BYTES
    assert not wa.download("o/r", "windows-agent")                  # same build: nothing fetched
    assert sum("example.invalid" in c for c in calls) == 1
    release["assets"][0]["updated_at"] = "2026-12-09T10:00:00Z"
    assert wa.download("o/r", "windows-agent")


def test_missing_release_is_explained(gh):
    release, _ = gh
    release.clear()
    with pytest.raises(RuntimeError, match="hasn't run"):
        wa.download("o/r", "windows-agent")


def test_bad_download_is_not_served(gh):
    release, _ = gh
    release["assets"][0]["body"] = b"<html>not an exe" + b"\0" * (len(EXE_BYTES) - 16)
    with pytest.raises(RuntimeError, match="isn't a Windows program"):
        wa.download("o/r", "windows-agent")
    assert not wa.EXE.exists() and not list(wa.EXE.parent.glob("*.part"))


def test_refresh_never_raises_and_can_be_turned_off(gh, monkeypatch):
    release, calls = gh
    monkeypatch.setattr(wa, "_can_build", lambda: False)
    monkeypatch.setenv("AGENT_WINDOWS_RELEASE", "")
    wa.refresh()
    assert calls == [] and "turned off" in wa.state["error"]          # says why, rather than nothing
    monkeypatch.setenv("AGENT_WINDOWS_RELEASE", "o/r@windows-agent")
    release.clear()
    wa.refresh()
    assert "hasn't run" in wa.state["error"] and not wa.EXE.exists()


def test_kick_fetches_a_missing_exe_in_the_background(gh, monkeypatch):
    monkeypatch.setattr(wa, "_can_build", lambda: False)
    monkeypatch.setenv("AGENT_WINDOWS_RELEASE", "o/r@windows-agent")
    wa.kick()
    for t in __import__("threading").enumerate():
        if t.name == "windows-agent-kick":
            t.join(5)
    assert wa.EXE.read_bytes() == EXE_BYTES and wa.state == {"activity": "", "error": ""}
    calls = len(gh[1])
    wa.kick()                                                    # exe there now: nothing to do
    assert len(gh[1]) == calls


def test_off_switch(gh, monkeypatch):
    monkeypatch.setenv("PLATFORM_AGENT_FETCH", "0")
    wa.kick()
    wa.refresh()
    assert gh[1] == [] and not wa.EXE.exists()
