"""
Security policies stored in app_settings (Security Center → Policies):

  require_admin_2fa        "1": every Super Admin must use two-step verification
  ip_allowlist             CIDR list, one per line / comma; empty = anyone may connect
  automation_enabled       "0" = emergency stop: no recovery action is approved or delivered
  automation_max_per_hour  approved recovery actions per server per hour
  session_idle_minutes     sign out after this long without activity (0 = off)
"""
import ipaddress
import time

from sqlalchemy.orm import Session

from app.services import app_settings as store

_cache: dict = {"at": 0.0, "nets": []}
ALWAYS_ALLOWED = ("127.0.0.1/32", "::1/128")      # the server itself can always reach the app (no lock-out)


def parse_cidrs(text: str) -> list:
    nets = []
    for part in (text or "").replace(";", ",").replace("\n", ",").split(","):
        part = part.strip()
        if not part:
            continue
        nets.append(ipaddress.ip_network(part, strict=False))       # ValueError on bad input
    return nets


def allowlist(db: Session) -> list:
    """Cached for 30 s so the check costs nothing per request."""
    now = time.monotonic()
    if now - _cache["at"] > 30:
        try:
            _cache["nets"] = parse_cidrs(store.get(db, "ip_allowlist", ""))
        except Exception:
            _cache["nets"] = []
        _cache["at"] = now
    return _cache["nets"]


def reset_cache() -> None:
    _cache["at"] = 0.0


def ip_allowed(ip: str, nets: list) -> bool:
    if not nets:
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in n for n in nets + [ipaddress.ip_network(c) for c in ALWAYS_ALLOWED])


def int_setting(db: Session, key: str, default: int) -> int:
    try:
        return int(store.get(db, key, str(default)) or default)
    except ValueError:
        return default


def flag(db: Session, key: str, default: bool) -> bool:
    return store.get(db, key, "1" if default else "0") == "1"


def two_factor_required(db: Session, user) -> bool:
    """The account must use 2FA: set on the user, or the 'require 2FA for admins' policy."""
    return bool(user.totp_required) or (user.is_admin and flag(db, "require_admin_2fa", False))
