"""
Agent updates pushed from InfraPulse (Linux agents that opted in at install).

The release is the agent's Python files in this repository (agent/*.py, as served
to the installer). An admin clicking Update creates an approved automation action
"agent_update" whose target is a manifest signed with this server's Ed25519 key:

    {"version", "files": {name: sha256}, "issued_at", "table_name"}  + signature

The agent checks the signature against the public key it pinned at install
(INFRAPULSE_UPDATE_KEY), that the manifest is for its own machine and fresh,
downloads each file from the ingest API and checks its SHA-256 before
replacing anything, test-imports the new code and rolls back on failure.

The private key lives in a file next to the backend (AGENT_UPDATE_KEY_FILE,
default platform/backend/.agent_update_key, mode 600, never in git or the DB).
"""
import base64
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.core.config import REPO_ROOT

AGENT_FILES = ("agent.py", "hwinfo.py", "appmon.py", "logmon.py", "inventory.py", "actions.py")
KEY_FILE = Path(os.getenv("AGENT_UPDATE_KEY_FILE") or Path(__file__).resolve().parents[2] / ".agent_update_key")


def file_bytes(name: str) -> bytes:
    """A release file exactly as agents receive it (LF line endings)."""
    if name not in AGENT_FILES:
        raise KeyError(name)
    return (REPO_ROOT / "agent" / name).read_bytes().replace(b"\r\n", b"\n")


def version_of(hashes: dict[str, str]) -> str:
    """Same formula as agent/actions.py current_version()."""
    return hashlib.sha256("\n".join(f"{k}:{hashes[k]}" for k in sorted(hashes)).encode()).hexdigest()[:12]


def release() -> dict:
    hashes = {n: hashlib.sha256(file_bytes(n)).hexdigest() for n in AGENT_FILES}
    return {"version": version_of(hashes), "files": hashes}


def _key() -> Ed25519PrivateKey:
    if KEY_FILE.exists():
        k = serialization.load_pem_private_key(KEY_FILE.read_bytes(), password=None)
        assert isinstance(k, Ed25519PrivateKey)
        return k
    k = Ed25519PrivateKey.generate()
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    return k


def public_key() -> str:
    raw = _key().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def canonical(manifest: dict) -> bytes:
    return json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()


def signed_manifest(table_name: str, now: datetime | None = None) -> dict:
    rel = release()
    manifest = {"version": rel["version"], "files": rel["files"], "table_name": table_name,
                "issued_at": (now or datetime.now(timezone.utc)).isoformat()}
    return {"manifest": manifest, "signature": base64.b64encode(_key().sign(canonical(manifest))).decode()}
