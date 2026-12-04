"""
Audit trail: record(…) writes one audit_events row in its own transaction, so
a failed sign-in (whose request is rolled back) is still recorded, and an
audit write can never break the action it describes.

Request bodies are never stored: they can hold passwords, keys and tokens.
"""
import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.audit import AuditEvent

_log = logging.getLogger("audit")

_SECRET_KEYS = ("password", "secret", "token", "key", "otp", "code", "config")


def scrub(d):
    """Copy of a dict with secret-looking values replaced (for before / after snapshots)."""
    if isinstance(d, dict):
        return {k: ("•••" if any(s in str(k).lower() for s in _SECRET_KEYS) and v not in (None, "", [], {}) else scrub(v))
                for k, v in d.items()}
    if isinstance(d, list):
        return [scrub(x) for x in d]
    return d


def record(db: Session, action: str, *, actor_id: int | None = None, actor: str = "", ip: str = "", target: str = "",
           result: str = "ok", detail: dict | None = None) -> None:
    try:
        with Session(bind=db.get_bind()) as s:
            s.add(AuditEvent(at=datetime.now(timezone.utc), actor_id=actor_id, actor=(actor or "")[:120], ip=(ip or "")[:64],
                             action=action[:80], target=(target or "")[:300], result=result, detail=scrub(detail or {})))
            s.commit()
    except Exception as e:                      # never let auditing break the request
        _log.warning("audit write failed (%s): %s", action, e)


def mask_phone(v: str | None) -> str:
    """+919876543210 → +91•••••••210 (enough to tell numbers apart in the audit trail)."""
    v = v or ""
    return v if len(v) < 7 else v[:3] + "•" * (len(v) - 6) + v[-3:]


def changes(before: dict, after: dict) -> dict:
    """Only the fields that changed: {field: [old, new]}."""
    out = {}
    for k in sorted(set(before) | set(after)):
        if before.get(k) != after.get(k):
            out[k] = [before.get(k), after.get(k)]
    return scrub(out)


def log(db: Session, request, action: str, *, target: str = "", result: str = "ok", detail: dict | None = None,
        user=None, actor: str = "") -> None:
    """record(…) for a request: actor = the signed-in user (or `user` / `actor`), IP from the
    connection. Marks the request as audited so the catch-all middleware doesn't add a second row."""
    if user is not None:
        actor_id, name = user.id, user.username
    else:
        actor_id, name = getattr(request.state, "actor", (None, ""))
    record(db, action, actor_id=actor_id, actor=name or actor,
           ip=request.client.host if request.client else "", target=target, result=result, detail=detail)
    request.state.audited = True
