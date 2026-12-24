"""The installer of the homelab-diagram editor (platform/frontend/get_diagram_editor.py)."""
import hashlib
import importlib.util
import io
import json
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "frontend" / "get_diagram_editor.py"
PAGE = '<head><base href="/" /></head>'


@pytest.fixture(scope="module")
def editor():
    spec = importlib.util.spec_from_file_location("get_diagram_editor", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_zip(**extra) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in {"index.html": PAGE, "404.html": PAGE, "js/boot.js": "1", "LICENSE": "MIT", **extra}.items():
            z.writestr(f"homelab-diagram/{name}", text)
    return buf.getvalue()


def test_installs_under_its_path_and_replaces_the_old_copy(editor, tmp_path):
    target = tmp_path / "diagram-editor"
    target.mkdir()
    (target / "old.js").write_text("old")
    data = make_zip()
    editor.install(data, target, hashlib.sha256(data).hexdigest())
    assert '<base href="/diagram-editor/" />' in (target / "index.html").read_text()
    assert (target / "js" / "boot.js").exists() and (target / "LICENSE").exists() and not (target / "old.js").exists()
    assert json.loads((target / "infrapulse.json").read_text()) == {"version": editor.VERSION}


def test_refuses_another_file_and_keeps_the_old_copy(editor, tmp_path):
    target = tmp_path / "diagram-editor"
    target.mkdir()
    (target / "old.js").write_text("old")
    with pytest.raises(SystemExit, match="checksum"):
        editor.install(make_zip(), target)
    bad = make_zip(**{"../../evil.txt": "x"})
    with pytest.raises(SystemExit, match="Unsafe"):
        editor.install(bad, target, hashlib.sha256(bad).hexdigest())
    assert (target / "old.js").exists() and not (tmp_path / "evil.txt").exists()


def test_an_interrupted_install_is_not_taken_for_a_complete_one(editor, tmp_path, monkeypatch):
    target = tmp_path / "diagram-editor"
    data = make_zip()
    sha = hashlib.sha256(data).hexdigest()
    editor.install(data, target, sha)
    real = Path.write_bytes

    def disk_full(self, content):
        if self.name == "boot.js":
            raise OSError("disk full")
        return real(self, content)
    monkeypatch.setattr(Path, "write_bytes", disk_full)
    with pytest.raises(OSError):
        editor.install(data, target, sha)
    assert not editor.installed(target)
    monkeypatch.undo()
    editor.install(data, target, sha)
    assert editor.installed(target)


def test_starting_again_downloads_nothing(editor, tmp_path, monkeypatch):
    target = tmp_path / "diagram-editor"
    assert not editor.installed(target)
    data = make_zip()
    editor.install(data, target, hashlib.sha256(data).hexdigest())
    assert editor.installed(target)

    def no_download(*a, **k):
        raise AssertionError("downloaded")
    monkeypatch.setattr(editor.urllib.request, "urlopen", no_download)
    monkeypatch.setattr("sys.argv", ["x", "--if-needed", "--target", str(target)])
    editor.main()
    (target / "infrapulse.json").write_text('{"version": "0.0.1"}')         # an older one is replaced
    assert not editor.installed(target)
