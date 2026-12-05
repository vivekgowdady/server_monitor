"""
Inbound webhooks: acknowledge or resolve an incident by replying to an alert.

Twilio (SMS / WhatsApp) — point the number's "A message comes in" webhook at
    <PLATFORM_PUBLIC_URL>/api/hooks/twilio/<channel id>
Replies:  ACK 123   ·   RESOLVE 123 <optional note>   ·   HELP

Every request must carry a valid X-Twilio-Signature made with that channel's
auth token. The reply is accepted only from a phone number saved on an active
user's profile (Profile → Phone) whose role may act on incidents and who can
see that incident. Everything is written to the audit log.
"""
import base64
import hashlib
import hmac
import html
import os
import re
from datetime import datetime, timezone
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.incidents import visible
from app.core.access import can_act
from app.core.db import get_db
from app.models.incident import Incident, IncidentEvent, NotificationChannel
from app.models.user import User
from app.services import audit, notify
from app.services.incident_engine import resolve as engine_resolve

router = APIRouter(prefix="/hooks", tags=["hooks"])

COMMAND = re.compile(r"^\s*(ack|acknowledge|resolve|close)\s*#?(\d+)\s*(.*)$", re.I | re.S)
HELP = "Reply ACK <number> to acknowledge or RESOLVE <number> <note> to resolve an InfraPulse incident."


def twilio_signature(auth_token: str, url: str, params: dict[str, str]) -> str:
    """Twilio's request signature: HMAC-SHA1 over the URL plus sorted POST params."""
    data = url + "".join(k + params[k] for k in sorted(params))
    return base64.b64encode(hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()).decode()


def _public_url(request: Request) -> str:
    base = os.getenv("PLATFORM_PUBLIC_URL", "").rstrip("/")
    return base + request.url.path if base else str(request.url)


def _reply(text: str) -> Response:
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><Response><Message>{html.escape(text, quote=False)}</Message></Response>',
                    media_type="application/xml")


def _phone(v: str) -> str:
    return re.sub(r"[\s\-()]", "", v.removeprefix("whatsapp:"))


@router.post("/twilio/{channel_id}")
async def twilio_reply(channel_id: int, request: Request, db: Session = Depends(get_db)):
    params = dict(parse_qsl((await request.body()).decode("utf-8", "replace"), keep_blank_values=True))
    ch = db.get(NotificationChannel, channel_id)
    if ch is None or ch.type not in ("sms", "whatsapp", "voice") or not ch.enabled:
        raise HTTPException(404, "Not found")
    try:
        cfg = notify.decrypt_config(ch.config_enc)
    except notify.ChannelConfigError:
        raise HTTPException(404, "Not found")
    token = cfg.get("auth_token") or ""
    expected = twilio_signature(token, _public_url(request), params) if token else ""
    if not token or not hmac.compare_digest(expected, request.headers.get("x-twilio-signature", "")):
        audit.record(db, "hooks.twilio", ip=request.client.host if request.client else "", target=f"channel:{channel_id}",
                     result="denied", detail={"reason": "bad signature"})
        raise HTTPException(403, "Bad signature")
    request.state.audited = True

    sender = _phone(params.get("From", ""))
    user = db.scalars(select(User).where(User.phone == sender, User.is_active.is_(True))).first()
    m = COMMAND.match(params.get("Body", ""))
    if user is None:
        audit.record(db, "incident.reply", actor=sender[:6] + "…", target=f"channel:{channel_id}", result="denied",
                     detail={"reason": "unknown number"})
        return _reply("This number isn't linked to an InfraPulse account. Add it under Profile → Phone.")
    if not m:
        return _reply(HELP)
    if not can_act(user):
        return _reply("Your account is read-only, so it can't change incidents.")
    action, iid, note = m.group(1).lower(), int(m.group(2)), m.group(3).strip()[:500]
    q = select(Incident).where(Incident.id == iid)
    f = visible(db, user)
    inc = db.scalars(q if f is None else q.where(f)).first()
    if inc is None:
        return _reply(f"Incident {iid} wasn't found.")
    now = datetime.now(timezone.utc)
    if action in ("ack", "acknowledge"):
        if inc.status != "open":
            return _reply(f"Incident {iid} is already {inc.status}.")
        inc.status, inc.acknowledged_at, inc.acknowledged_by = "acknowledged", now, user.id
        if inc.assigned_to is None:
            inc.assigned_to = user.id
        db.add(IncidentEvent(incident_id=inc.id, at=now, kind="acknowledged", user_id=user.id,
                             message=f"Acknowledged by text reply ({ch.type})."))
        done = "acknowledged"
    else:
        if inc.status == "resolved":
            return _reply(f"Incident {iid} is already resolved.")
        engine_resolve(db, inc, now, note or f"Resolved by {user.username} by text reply.", user.id)
        done = "resolved"
    audit.record(db, f"incident.{done}", actor_id=user.id, actor=user.username,
                 ip=request.client.host if request.client else "", target=f"incident:{iid}", detail={"via": ch.type})
    return _reply(f"Incident {iid} {done}: {inc.title[:100]}")
