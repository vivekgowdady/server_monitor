"""
Session tokens, password / TOTP checks and in-memory rate limiting.

Sessions are signed JWTs in an httpOnly cookie. Each token carries the user's
password fingerprint, so changing a password logs out every existing session.
"""
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

import jwt
import pyotp
from werkzeug.security import check_password_hash, generate_password_hash

from app.core.config import get_settings

SESSION_COOKIE = "rm_session"
TWO_FACTOR_COOKIE = "rm_2fa"
_ALGO = "HS256"

# A fixed hash checked when the user doesn't exist, so a wrong username takes
# as long as a wrong password (no username enumeration by timing).
_DUMMY_HASH = generate_password_hash(secrets.token_hex(16))


def verify_password(password_hash: str | None, password: str) -> bool:
    if not password_hash:
        check_password_hash(_DUMMY_HASH, password)
        return False
    try:
        return check_password_hash(password_hash, password)
    except (ValueError, TypeError):
        return False


def make_token(user_id: int, fingerprint: str, kind: str, ttl: timedelta, sid: str | None = None, **extra) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "fp": fingerprint, "typ": kind,
               "iat": now, "exp": now + ttl}
    if sid:
        payload["sid"] = sid
    payload.update(extra)
    return jwt.encode(payload, get_settings().secret, algorithm=_ALGO)


def read_token(token: str | None, kind: str) -> dict | None:
    if not token:
        return None
    try:
        data = jwt.decode(token, get_settings().secret, algorithms=[_ALGO])
    except jwt.PyJWTError:
        return None
    return data if data.get("typ") == kind else None


class RateLimiter:
    """Sliding-window counter per key, kept in memory (single backend process)."""

    def __init__(self, limit: int, window_secs: int):
        self.limit, self.window = limit, window_secs
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> list[float]:
        hits = [t for t in self._hits.get(key, ()) if now - t < self.window]
        if hits:
            self._hits[key] = hits
        else:
            self._hits.pop(key, None)
        return hits

    def blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key, time.monotonic())) >= self.limit

    def hit(self, key: str) -> None:
        with self._lock:
            now = time.monotonic()
            self._hits[key] = self._prune(key, now) + [now]
            if len(self._hits) > 10000:
                for k in list(self._hits)[:5000]:
                    self._hits.pop(k, None)

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)


login_limiter = RateLimiter(limit=10, window_secs=15 * 60)
two_factor_limiter = RateLimiter(limit=5, window_secs=15 * 60)

_used_codes: dict[tuple[int, str], float] = {}
_used_lock = threading.Lock()
_REPLAY_SECS = 120


def check_totp(secret: str | None, user_id: int, code: str) -> bool:
    """Valid code that hasn't been used in the last two minutes."""
    code = (code or "").strip()
    if not secret or not code.isdigit() or not pyotp.TOTP(secret).verify(code, valid_window=1):
        return False
    now = time.monotonic()
    with _used_lock:
        for k in [k for k, t in _used_codes.items() if now - t > _REPLAY_SECS]:
            del _used_codes[k]
        if (user_id, code) in _used_codes:
            return False
        _used_codes[(user_id, code)] = now
    return True
