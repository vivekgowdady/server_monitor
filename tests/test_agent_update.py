"""agent/actions.py: pushed agent updates (signed manifest, hash check, test import, swap, rollback)."""
import base64
import hashlib
import json
import pathlib
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

AGENT = pathlib.Path(__file__).parents[1] / "agent"
sys.path.insert(0, str(AGENT))
import actions  # noqa: E402

FILES = actions.AGENT_FILES


def lf(b: bytes) -> bytes:
    return b.replace(bytes([13, 10]), bytes([10]))


def release(contents: dict[str, bytes]) -> dict:
    hashes = {n: hashlib.sha256(c).hexdigest() for n, c in contents.items()}
    return {"version": actions.version_of(hashes), "files": hashes}


def signed(key, contents, table="machine_x", issued=None):
    rel = release(contents)
    m = {**rel, "table_name": table, "issued_at": (issued or datetime.now(timezone.utc)).isoformat()}
    sig = key.sign(json.dumps(m, sort_keys=True, separators=(",", ":")).encode())
    return {"version": rel["version"], "manifest": m, "signature": base64.b64encode(sig).decode()}


@pytest.fixture
def key():
    return Ed25519PrivateKey.generate()


def test_check_manifest(key):
    contents = {n: lf((AGENT / n).read_bytes()) for n in FILES}
    t = signed(key, contents)
    now = time.time()
    assert actions.check_manifest(t, "machine_x", now, key.public_key())["version"] == t["version"]
    with pytest.raises(actions.Refused, match="another machine"):
        actions.check_manifest(t, "machine_y", now, key.public_key())
    with pytest.raises(actions.Refused, match="signature"):
        actions.check_manifest(t, "machine_x", now, Ed25519PrivateKey.generate().public_key())
    bad = json.loads(json.dumps(t))
    bad["manifest"]["files"]["agent.py"] = "0" * 64              # tampered after signing
    with pytest.raises(actions.Refused, match="signature"):
        actions.check_manifest(bad, "machine_x", now, key.public_key())
    old = signed(key, contents, issued=datetime.now(timezone.utc) - timedelta(hours=1))
    with pytest.raises(actions.Refused, match="too old"):
        actions.check_manifest(old, "machine_x", now, key.public_key())


@pytest.fixture
def install(tmp_path, monkeypatch, key):
    """A copy of the agent in tmp_path, set up as if installed with updates on."""
    for n in FILES:
        shutil.copy(AGENT / n, tmp_path / n)
    monkeypatch.setattr(actions, "AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(actions, "BACKUP_DIR", str(tmp_path / ".backup"))
    monkeypatch.setattr(actions, "STATE_FILE", str(tmp_path / ".update_state.json"))
    monkeypatch.setattr(actions, "UPDATES_ON", True)
    monkeypatch.setattr(actions, "IS_WIN", False)
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(actions, "UPDATE_KEY", base64.b64encode(pub).decode())
    monkeypatch.setitem(actions._ctx, "table_name", "machine_x")
    monkeypatch.setitem(actions._ctx, "api_url", "http://ingest")
    monkeypatch.setitem(actions._ctx, "restart", False)
    return tmp_path


def serve(monkeypatch, files: dict[str, bytes]):
    def get(url, headers=None, timeout=None):
        name = url.rsplit("/", 1)[1]
        return NS(status_code=200, content=files[name]) if name in files else NS(status_code=404, content=b"")
    monkeypatch.setattr(actions._http, "get", get)


def test_update_swaps_files_and_rolls_back(install, monkeypatch, key):
    new = {n: lf((AGENT / n).read_bytes()) for n in FILES}
    new["hwinfo.py"] += b"# new release\n"
    serve(monkeypatch, new)
    before = actions.current_version()
    out = actions.agent_update(signed(key, new))
    assert "Updated" in out and actions._ctx["restart"] is True
    assert (install / "hwinfo.py").read_bytes() == new["hwinfo.py"]
    assert actions.current_version() == release(new)["version"] != before
    assert json.loads((install / ".update_state.json").read_text())["from"] == before
    # The new version never reports: after MAX_BOOTS starts the backup comes back.
    monkeypatch.setattr(actions, "restart_self", lambda: None)
    for _ in range(actions.MAX_BOOTS):
        actions.boot_check()
    assert actions.current_version() == release(new)["version"]
    actions.boot_check()
    assert actions.current_version() == before and not (install / ".update_state.json").exists()


def test_update_confirmed_keeps_it(install, monkeypatch, key):
    new = {n: lf((AGENT / n).read_bytes()) for n in FILES}
    new["logmon.py"] += b"# v2\n"
    serve(monkeypatch, new)
    actions.agent_update(signed(key, new))
    actions.boot_check()
    actions.update_confirmed()
    assert not (install / ".update_state.json").exists()
    assert actions.current_version() == release(new)["version"]


def test_tampered_download_changes_nothing(install, monkeypatch, key):
    new = {n: lf((AGENT / n).read_bytes()) for n in FILES}
    new["agent.py"] += b"# v2\n"
    t = signed(key, new)
    served = dict(new, **{"agent.py": new["agent.py"] + b"import os; os.system('evil')\n"})
    serve(monkeypatch, served)
    before = actions.current_version()
    with pytest.raises(actions.Refused, match="doesn't match"):
        actions.agent_update(t)
    assert actions.current_version() == before and not (install / ".backup").exists()


def test_broken_release_is_not_installed(install, monkeypatch, key):
    new = {n: lf((AGENT / n).read_bytes()) for n in FILES}
    new["inventory.py"] += b"raise RuntimeError('boom at import')\n"
    serve(monkeypatch, new)
    before = actions.current_version()
    with pytest.raises(RuntimeError, match="test run"):
        actions.agent_update(signed(key, new))
    assert actions.current_version() == before


def test_refused_when_not_opted_in(install, monkeypatch, key):
    monkeypatch.setattr(actions, "UPDATES_ON", False)
    ok, out = actions.execute({"action": "agent_update", "approved_at": datetime.now(timezone.utc).isoformat(), "target": {}})
    assert not ok and "not enabled" in out
