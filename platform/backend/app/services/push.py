"""
Browser push notifications (Web Push with VAPID) for the installable app.

Each browser that turns on notifications (Profile → Notifications on this
device) stores a subscription. A "Browser push" channel sends incident notices
to the subscribed devices of the people it names.

The VAPID key pair is made on first use. The private key is kept encrypted in
app_settings (SETTINGS_ENCRYPTION_KEY), like the other channel secrets.
"""
from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.incident import PushSubscription
from app.services import app_settings as settings_store

log = logging.getLogger(__name__)

PUBLIC_KEY = "vapid_public_key"
PRIVATE_KEY = "vapid_private_key"      # stored encrypted
TTL_SECONDS = 4 * 3600                 # undelivered notices expire after this


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def make_keys() -> tuple[str, str]:
    """(public key for the browser, private key PEM)."""
    key = ec.generate_private_key(ec.SECP256R1())
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    return _b64url(pub), pem


def vapid_keys(db: Session) -> tuple[str, str]:
    """The deployment's key pair, made and saved the first time it's needed."""
    pub = settings_store.get(db, PUBLIC_KEY, "")
    priv = settings_store.get_encrypted(db, PRIVATE_KEY, "")
    if pub and priv:
        return pub, priv
    if not settings_store.encryption_configured():
        raise RuntimeError("SETTINGS_ENCRYPTION_KEY is not set, so push keys can't be stored safely.")
    pub, priv = make_keys()
    settings_store.put_encrypted(db, PRIVATE_KEY, priv)
    settings_store.put(db, PUBLIC_KEY, pub)
    db.flush()
    return pub, priv


def subscribe(db: Session, user_id: int, sub: dict, user_agent: str = "") -> PushSubscription:
    endpoint = str(sub.get("endpoint") or "")
    keys = sub.get("keys") or {}
    if not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
        raise ValueError("That isn't a valid push subscription.")
    row = db.scalars(select(PushSubscription).where(PushSubscription.endpoint == endpoint)).first()
    if row is None:
        row = PushSubscription(endpoint=endpoint, created_at=datetime.now(timezone.utc))
        db.add(row)
    row.user_id, row.p256dh, row.auth, row.user_agent = user_id, keys["p256dh"], keys["auth"], user_agent[:200]
    db.flush()
    return row


def unsubscribe(db: Session, user_id: int, endpoint: str) -> bool:
    row = db.scalars(select(PushSubscription).where(PushSubscription.endpoint == endpoint,
                                                    PushSubscription.user_id == user_id)).first()
    if row is not None:
        db.delete(row)
    return row is not None


def _webpush(sub: PushSubscription, payload: str, private_pem: str, contact: str) -> None:
    from pywebpush import webpush  # noqa: PLC0415
    webpush(subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
            data=payload, vapid_private_key=private_pem, vapid_claims={"sub": contact}, ttl=TTL_SECONDS, timeout=10)


def send_to_users(db: Session, user_ids: list[int] | None, title: str, body: str, url: str = "/",
                  tag: str = "", sender=_webpush) -> tuple[int, list[str]]:
    """Push to every device of these users (None = everyone subscribed).
    Returns (devices reached, errors). Subscriptions the push service says are
    gone (404 / 410) are removed."""
    _pub, priv = vapid_keys(db)
    q = select(PushSubscription)
    if user_ids is not None:
        q = q.where(PushSubscription.user_id.in_(user_ids))
    subs = list(db.scalars(q))
    contact = "mailto:" + (settings_store.get(db, "alert_from_email", "") or "alerts@infrapulse.local")
    payload = json.dumps({"title": title[:120], "body": body[:400], "url": url, "tag": tag})
    ok, errors = 0, []
    for s in subs:
        try:
            sender(s, payload, priv, contact)
            ok += 1
            s.last_used_at = datetime.now(timezone.utc)
        except Exception as e:  # pywebpush.WebPushException carries the HTTP response
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status in (404, 410):
                db.delete(s)            # the browser unsubscribed or the app was removed
            else:
                errors.append(str(e)[:200] or e.__class__.__name__)
    db.flush()
    return ok, errors
