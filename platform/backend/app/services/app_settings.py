"""
The legacy `app_settings` key/value table (owned by the legacy app's db.py),
plus encrypted values (SMTP credentials) using the same Fernet key
(SETTINGS_ENCRYPTION_KEY), so both apps read each other's settings.
"""
import logging
import os
import secrets
import string

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import text
from sqlalchemy.orm import Session

log = logging.getLogger(__name__)

AGENT_API_KEY = "agent_api_key"           # the "secret access key"
AGENT_ACCESS_KEY = "agent_access_key"     # the "access key" ID (IPAK…)
RETENTION_MIN_DAYS = 1
RETENTION_MAX_DAYS = 3650


def get(db: Session, key: str, default: str = "") -> str:
    v = db.execute(text("SELECT value FROM app_settings WHERE key = :k"), {"k": key}).scalar()
    return default if v is None else v


def get_many(db: Session) -> dict[str, str]:
    return {k: v for k, v in db.execute(text("SELECT key, value FROM app_settings"))}


def put(db: Session, key: str, value: str) -> None:
    db.execute(text("""
        INSERT INTO app_settings (key, value) VALUES (:k, :v)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
    """), {"k": key, "v": value})


def _fernet() -> Fernet | None:
    key = os.getenv("SETTINGS_ENCRYPTION_KEY", "")
    if not key:
        return None
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError):
        log.error("SETTINGS_ENCRYPTION_KEY is invalid")
        return None


def encryption_configured() -> bool:
    return _fernet() is not None


def get_encrypted(db: Session, key: str, default: str = "") -> str:
    f = _fernet()
    token = get(db, key, "")
    if f is None or not token:
        return default
    try:
        return f.decrypt(token.encode()).decode()
    except InvalidToken:
        return default


def put_encrypted(db: Session, key: str, value: str) -> bool:
    f = _fernet()
    if f is None:
        return False
    put(db, key, f.encrypt(value.encode()).decode())
    return True


def new_access_key() -> str:
    """Access key ID: 'IPAK' + 16 upper-case letters/digits."""
    return "IPAK" + "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(16))


def agent_access_key(db: Session) -> str:
    """The access key, created on first use (older databases don't have one)."""
    key = get(db, AGENT_ACCESS_KEY, "")
    if not key:
        key = new_access_key()
        db.execute(text("""
            INSERT INTO app_settings (key, value) VALUES (:k, :v)
            ON CONFLICT (key) DO NOTHING
        """), {"k": AGENT_ACCESS_KEY, "v": key})
        key = get(db, AGENT_ACCESS_KEY, key)
    return key


def regenerate_agent_key(db: Session) -> tuple[str, str]:
    """New access key + secret access key. Every agent must be updated afterwards."""
    access, secret = new_access_key(), secrets.token_urlsafe(32)
    put(db, AGENT_ACCESS_KEY, access)
    put(db, AGENT_API_KEY, secret)
    return access, secret
