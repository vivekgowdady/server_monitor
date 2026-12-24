"""
Puts the homelab-diagram editor into public/diagram-editor, so the web app can show it at Network → Network diagram.

run_dev.py runs this on every start (it does nothing when the editor is up to date), and the Docker image includes
the editor, so it is only needed by hand on a server without internet:

    python platform/frontend/get_diagram_editor.py --zip file.zip    # from a file downloaded on another computer

The editor is https://github.com/Goblinmine/homelab-diagram (MIT; its LICENSE is kept beside it). One release is
pinned here with its checksum: the page runs on InfraPulse's own address, so nothing else may take its place.
"""
import argparse
import hashlib
import io
import json
import sys
import urllib.request
import zipfile
from pathlib import Path

VERSION = "0.6.1"
SHA256 = "64afcabb55ea82501814c0c79bc515ee60feea856c57b03f2991be8ddaf1b46a"
URL = f"https://github.com/Goblinmine/homelab-diagram/releases/download/v{VERSION}/homelab-diagram-v{VERSION}-web.zip"
TARGET = Path(__file__).resolve().parent / "public" / "diagram-editor"
BASE = "/diagram-editor/"
MARKER = "infrapulse.json"          # its version; there only when the editor is complete


def install(data: bytes, target: Path = TARGET, sha256: str = SHA256) -> None:
    got = hashlib.sha256(data).hexdigest()
    if got != sha256:
        raise SystemExit(f"The file is not homelab-diagram v{VERSION}: checksum {got}, expected {sha256}. Nothing was installed.")
    # Check everything before touching the copy in place.
    root = target.resolve()
    files: dict[Path, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            rel = info.filename.partition("/")[2]          # everything is in one top folder
            if info.is_dir() or not rel:
                continue
            out = (root / rel).resolve()
            if root not in out.parents:
                raise SystemExit(f"Unsafe path in the zip: {info.filename}. Nothing was installed.")
            files[out] = z.read(info)
    for name in ("index.html", "404.html"):
        page = files.get(root / name, b"")
        if b'<base href="/" />' not in page:
            raise SystemExit(f"{name} is not as expected. Nothing was installed.")
        files[root / name] = page.replace(b'<base href="/" />', f'<base href="{BASE}" />'.encode())
    # Written in place, not renamed into place: Vite watches public/ while it runs, and Windows refuses to rename a
    # watched folder. The marker goes first and comes back last, so the page never opens a half-written editor.
    marker = root / MARKER
    marker.unlink(missing_ok=True)
    for out, content in files.items():
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(content)
    for old in root.rglob("*"):
        if old.is_file() and old not in files:
            old.unlink()
    marker.write_text(json.dumps({"version": VERSION}), encoding="utf-8")


def installed(target: Path = TARGET) -> bool:
    """Whether this version is in place already."""
    try:
        return json.loads((target / MARKER).read_text(encoding="utf-8"))["version"] == VERSION
    except (OSError, ValueError, KeyError, TypeError):
        return False


def main() -> None:
    ap = argparse.ArgumentParser(description="Install the homelab-diagram editor for the Network diagram page.")
    ap.add_argument("--zip", type=Path, help=f"use this copy of {URL.rsplit('/', 1)[1]} instead of downloading it")
    ap.add_argument("--target", type=Path, default=TARGET, help=argparse.SUPPRESS)
    ap.add_argument("--if-needed", action="store_true", help="do nothing when this version is installed already")
    a = ap.parse_args()
    if a.if_needed and installed(a.target):
        return
    if a.zip:
        data = a.zip.read_bytes()
    else:
        print(f"Downloading {URL} (14 MB)")
        try:
            with urllib.request.urlopen(URL, timeout=120) as r:
                data = r.read()
        except OSError as e:
            sys.exit(f"Download failed: {e}. Download it on another computer and pass it with --zip.")
    install(data, a.target)
    print(f"homelab-diagram v{VERSION} is installed in {a.target}. Open the Network diagram page.")


if __name__ == "__main__":
    main()
