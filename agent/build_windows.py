"""
Build InfraPulseAgent.exe (Windows) with PyInstaller.

    python agent/build_windows.py

Output: platform/backend/downloads/InfraPulseAgent.exe, which the platform
serves at /api/agent/windows (Settings → Agents → Download for Windows).
Run on Windows; needs: pip install pyinstaller pystray pillow psutil requests python-dotenv
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "platform" / "backend" / "downloads"


def main():
    if sys.platform != "win32":
        sys.exit("Build the Windows agent on Windows.")
    from PIL import Image

    work = Path(tempfile.mkdtemp(prefix="infrapulse-build-"))
    try:
        logo = ROOT / "static" / "logo.png"
        ico = work / "app.ico"
        Image.open(logo).save(ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
        cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
               "--name", "InfraPulseAgent", "--icon", str(ico),
               "--add-data", f"{logo};.", "--add-data", f"{ico};.", "--add-data", f"{ROOT / 'agent' / 'PRIVACY.md'};.",
               "--hidden-import", "agent", "--hidden-import", "hwinfo", "--hidden-import", "appmon", "--hidden-import", "logmon", "--hidden-import", "inventory", "--hidden-import", "actions", "--hidden-import", "pystray._win32",
               "--hidden-import", "cryptography.hazmat.primitives.asymmetric.ed25519",
               "--paths", str(ROOT / "agent"),
               "--distpath", str(OUT), "--workpath", str(work / "build"), "--specpath", str(work),
               str(ROOT / "agent" / "windows_app.py")]
        print("Building…")
        subprocess.run(cmd, check=True)
        exe = OUT / "InfraPulseAgent.exe"
        print(f"Built {exe} ({exe.stat().st_size / 1e6:.1f} MB)")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
