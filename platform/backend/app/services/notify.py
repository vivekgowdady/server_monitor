"""
Notification delivery for incidents: email, Telegram, Slack, Microsoft Teams,
generic webhooks (HMAC-signed), SMS (Twilio or any HTTP gateway), WhatsApp
(Twilio or Meta's Cloud API), phone calls (Twilio voice, read out by a
text-to-speech voice), browser push (app/services/push.py) and on-call schedules (app/services/oncall.py
resolves the person on call and sends through email / SMS / WhatsApp).
Channel settings are stored encrypted (SETTINGS_ENCRYPTION_KEY) because they
contain bot tokens, webhook URLs and API keys.

Every send is retried once; the caller records the result in notification_log.
"""
import hashlib
import hmac
import html
import json
import logging
import re
import smtplib
import ssl
import time
from dataclasses import dataclass
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid

import httpx
from cryptography.fernet import InvalidToken

from app.services import app_settings as settings_store

log = logging.getLogger(__name__)

CHANNEL_TYPES = ("email", "telegram", "slack", "teams", "webhook", "sms", "whatsapp", "voice", "push", "oncall")
# Required config keys per type; values in SECRET_KEYS are never sent back to the browser.
REQUIRED = {
    "email": ("recipients",),
    "telegram": ("bot_token", "chat_id"),
    "slack": ("webhook_url",),
    "teams": ("webhook_url",),
    "webhook": ("url",),
}
SECRET_KEYS = {"bot_token", "webhook_url", "url", "secret", "auth_token", "access_token", "token"}
PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")
SMS_PROVIDERS = ("twilio", "http")
WHATSAPP_PROVIDERS = ("twilio", "meta")
TWILIO_API = "https://api.twilio.com/2010-04-01"
META_API = "https://graph.facebook.com/v20.0"
TIMEOUT = 10.0

SEVERITY_ICON = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "🔵", "info": "⚪"}
KIND_LABEL = {"opened": "NEW INCIDENT", "resolved": "RESOLVED", "reminder": "STILL OPEN",
              "escalation": "ESCALATED", "test": "TEST", "approval": "APPROVAL NEEDED", "sla_breach": "SLA BREACHED",
              "ticket": "NEW TICKET"}


class ChannelConfigError(ValueError):
    pass


# ── encrypted config ──

def encrypt_config(cfg: dict) -> str:
    f = settings_store._fernet()
    if f is None:
        raise ChannelConfigError("SETTINGS_ENCRYPTION_KEY is not set on the server, so channel secrets "
                                 "can't be stored safely. Add it to .env and restart.")
    return f.encrypt(json.dumps(cfg).encode()).decode()


def decrypt_config(token: str) -> dict:
    f = settings_store._fernet()
    if f is None:
        raise ChannelConfigError("SETTINGS_ENCRYPTION_KEY is not set on the server.")
    try:
        return json.loads(f.decrypt(token.encode()).decode())
    except (InvalidToken, ValueError):
        raise ChannelConfigError("Channel settings can't be decrypted (was SETTINGS_ENCRYPTION_KEY changed?).")


def mask(value: str) -> str:
    v = str(value or "")
    return "••••" + v[-4:] if len(v) > 8 else "••••"


def public_config(cfg: dict) -> dict:
    return {k: (mask(v) if k in SECRET_KEYS and v else v) for k, v in cfg.items()}


def phones(v) -> list[str]:
    items = v if isinstance(v, list) else str(v or "").replace(";", ",").replace("\n", ",").split(",")
    out = sorted({re.sub(r"[\s\-()]", "", str(p)) for p in items if str(p).strip()})
    bad = [p for p in out if not PHONE_RE.match(p)]
    if bad:
        raise ChannelConfigError(f"Phone numbers need the country code, e.g. +919876543210 (not {bad[0]}).")
    return out


def _need(cfg: dict, *keys: str) -> dict:
    out = {}
    for k in keys:
        v = str(cfg.get(k) or "").strip()
        if not v:
            raise ChannelConfigError(f"'{k.replace('_', ' ')}' is required.")
        out[k] = v
    return out


def _validate_phone_channel(ctype: str, cfg: dict) -> dict:
    provider = str(cfg.get("provider") or "twilio").strip().lower()
    allowed = SMS_PROVIDERS if ctype == "sms" else WHATSAPP_PROVIDERS
    if provider not in allowed:
        raise ChannelConfigError(f"Provider must be one of: {', '.join(allowed)}.")
    clean: dict = {"provider": provider, "recipients": phones(cfg.get("recipients"))}
    if provider == "twilio":
        clean.update(_need(cfg, "account_sid", "auth_token", "from_number"))
        if not re.fullmatch(r"AC[0-9a-fA-F]{32}", clean["account_sid"]):
            raise ChannelConfigError("The Twilio account SID starts with AC followed by 32 characters.")
        if ctype == "whatsapp" or clean["from_number"].startswith("+"):
            phones([clean["from_number"]])
        elif not re.fullmatch(r"[A-Za-z0-9 ]{1,11}", clean["from_number"]):
            raise ChannelConfigError("'From' is a phone number (+…) or an alphanumeric sender ID of up to 11 characters.")
    elif provider == "http":
        clean.update(_need(cfg, "url"))
        if not clean["url"].startswith(("https://", "http://")):
            raise ChannelConfigError("The URL must start with https:// (or http://).")
        if cfg.get("token"):
            clean["token"] = str(cfg["token"]).strip()
    elif provider == "meta":
        clean.update(_need(cfg, "phone_number_id", "access_token"))
        if not clean["phone_number_id"].isdigit():
            raise ChannelConfigError("The WhatsApp phone number ID is the number shown in Meta → WhatsApp → API setup.")
        clean["template_name"] = str(cfg.get("template_name") or "").strip()
        clean["template_lang"] = str(cfg.get("template_lang") or "en").strip() or "en"
    return clean


def _validate_oncall(cfg: dict) -> dict:
    try:
        sid = int(cfg.get("schedule_id"))
    except (TypeError, ValueError):
        raise ChannelConfigError("Choose an on-call schedule.")
    opt = lambda k: int(cfg[k]) if str(cfg.get(k) or "").strip().isdigit() else None  # noqa: E731
    clean = {"schedule_id": sid, "who": "secondary" if cfg.get("who") == "secondary" else "primary",
             "email": str(cfg.get("email", True)).lower() in ("1", "true", "yes", "on"),
             "sms_channel_id": opt("sms_channel_id"), "whatsapp_channel_id": opt("whatsapp_channel_id")}
    if not (clean["email"] or clean["sms_channel_id"] or clean["whatsapp_channel_id"]):
        raise ChannelConfigError("Pick at least one way to reach the person on call (email, SMS or WhatsApp).")
    return clean


def _validate_voice(cfg: dict) -> dict:
    clean: dict = {"provider": "twilio", "recipients": phones(cfg.get("recipients"))}
    if not clean["recipients"]:
        raise ChannelConfigError("Add at least one phone number to call.")
    clean.update(_need(cfg, "account_sid", "auth_token", "from_number"))
    if not re.fullmatch(r"AC[0-9a-fA-F]{32}", clean["account_sid"]):
        raise ChannelConfigError("The Twilio account SID starts with AC followed by 32 characters.")
    phones([clean["from_number"]])
    try:
        clean["repeat"] = max(1, min(3, int(cfg.get("repeat") or 2)))
    except (TypeError, ValueError):
        clean["repeat"] = 2
    return clean


def _validate_push(cfg: dict) -> dict:
    who = cfg.get("user_ids")
    if who in (None, "", "all"):
        return {"user_ids": "all"}
    items = who if isinstance(who, list) else str(who).split(",")
    try:
        ids = sorted({int(str(i).strip()) for i in items if str(i).strip()})
    except ValueError:
        raise ChannelConfigError("Pick the people whose devices get these notices.")
    if not ids:
        raise ChannelConfigError("Pick at least one person, or everyone.")
    return {"user_ids": ids}


def validate_config(ctype: str, cfg: dict) -> dict:
    if ctype not in CHANNEL_TYPES:
        raise ChannelConfigError("Unknown channel type.")
    if ctype in ("sms", "whatsapp"):
        return _validate_phone_channel(ctype, cfg)
    if ctype == "voice":
        return _validate_voice(cfg)
    if ctype == "push":
        return _validate_push(cfg)
    if ctype == "oncall":
        return _validate_oncall(cfg)
    clean = {}
    for k in REQUIRED[ctype]:
        v = cfg.get(k)
        if k == "recipients":
            emails = v if isinstance(v, list) else str(v or "").split(",")
            emails = [e.strip().lower() for e in emails if str(e).strip()]
            if not emails or any("@" not in e or " " in e for e in emails):
                raise ChannelConfigError("Enter at least one valid email address.")
            clean[k] = sorted(set(emails))
            continue
        if not v or not str(v).strip():
            raise ChannelConfigError(f"'{k.replace('_', ' ')}' is required.")
        clean[k] = str(v).strip()
    for k in ("webhook_url", "url"):
        if k in clean and not clean[k].startswith(("https://", "http://")):
            raise ChannelConfigError("The URL must start with https:// (or http://).")
    if ctype == "webhook" and cfg.get("secret"):
        clean["secret"] = str(cfg["secret"]).strip()
    if ctype == "telegram" and not str(clean["chat_id"]).lstrip("-").isdigit() and not str(clean["chat_id"]).startswith("@"):
        raise ChannelConfigError("Telegram chat ID is a number (e.g. -1001234567890) or @channelname.")
    return clean


# ── message ──

@dataclass
class Message:
    kind: str           # opened | resolved | reminder | escalation | test
    incident_id: int | None
    severity: str
    title: str
    detail: str
    status: str
    opened_at: str
    link: str | None = None

    @property
    def subject(self) -> str:
        icon = "✅" if self.kind == "resolved" else SEVERITY_ICON.get(self.severity, "")
        ref = f" #{self.incident_id}" if self.incident_id else ""
        return f"{icon} [{KIND_LABEL.get(self.kind, self.kind.upper())}]{ref} {self.title}"

    def text(self) -> str:
        lines = [self.subject, "", f"Severity: {self.severity.upper()}", f"Status: {self.status}",
                 f"Opened: {self.opened_at}"]
        if self.detail:
            lines += ["", self.detail]
        if self.link:
            lines += ["", self.link]
        return "\n".join(lines)

    def html(self) -> str:
        e = html.escape
        rows = "".join(f"<tr><td style='color:#56657d;padding:4px 12px 4px 0'>{e(k)}</td><td><b>{e(v)}</b></td></tr>"
                       for k, v in (("Severity", self.severity.upper()), ("Status", self.status), ("Opened", self.opened_at)))
        link = f"<p><a href='{e(self.link)}'>Open incident</a></p>" if self.link else ""
        return (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px'><h2 style='margin:0 0 12px'>{e(self.subject)}</h2>"
                f"<table>{rows}</table><p style='white-space:pre-line'>{e(self.detail)}</p>{link}"
                f"<p style='color:#94a3b8;font-size:12px'>InfraPulse</p></div>")

    def short(self, limit: int = 320) -> str:
        """For SMS / WhatsApp: subject, first line of the detail, link."""
        first = (self.detail or "").strip().splitlines()[0] if (self.detail or "").strip() else ""
        tail = f"\n{self.link}" if self.link else ""
        body = self.subject + (f"\n{first}" if first else "")
        room = limit - len(tail)
        return (body if len(body) <= room else body[:max(0, room - 1)] + "…") + tail

    def payload(self) -> dict:
        return {"event": f"incident.{self.kind}", "incident": {
            "id": self.incident_id, "title": self.title, "severity": self.severity, "status": self.status,
            "detail": self.detail, "opened_at": self.opened_at, "url": self.link}}


# ── senders ──

def _post(url: str, **kw) -> None:
    r = httpx.post(url, timeout=TIMEOUT, **kw)
    if r.status_code >= 300:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")


def _send_telegram(cfg: dict, m: Message) -> None:
    e = html.escape
    body = f"<b>{e(m.subject)}</b>\nSeverity: <b>{e(m.severity.upper())}</b>\n{e(m.detail)}"
    if m.link:
        body += f"\n<a href=\"{e(m.link)}\">Open incident</a>"
    r = httpx.post(f"https://api.telegram.org/bot{cfg['bot_token']}/sendMessage", timeout=TIMEOUT,
                   json={"chat_id": cfg["chat_id"], "text": body[:4000], "parse_mode": "HTML",
                         "disable_web_page_preview": True})
    if r.status_code >= 300:
        # Don't echo the URL: it contains the bot token.
        raise RuntimeError(f"Telegram: {r.json().get('description', r.status_code) if r.headers.get('content-type','').startswith('application/json') else r.status_code}")


def _send_slack(cfg: dict, m: Message) -> None:
    _post(cfg["webhook_url"], json={"text": f"*{m.subject}*\n{m.detail}" + (f"\n<{m.link}|Open incident>" if m.link else "")})


def _send_teams(cfg: dict, m: Message) -> None:
    color = {"critical": "E5484D", "high": "F76808", "medium": "F5D90A", "resolved": "30A46C"}
    _post(cfg["webhook_url"], json={
        "@type": "MessageCard", "@context": "https://schema.org/extensions",
        "themeColor": color.get("resolved" if m.kind == "resolved" else m.severity, "0A74C2"),
        "summary": m.subject, "title": m.subject, "text": m.detail.replace("\n", "<br>") or " ",
        **({"potentialAction": [{"@type": "OpenUri", "name": "Open incident", "targets": [{"os": "default", "uri": m.link}]}]} if m.link else {}),
    })


def _send_webhook(cfg: dict, m: Message) -> None:
    body = json.dumps(m.payload(), separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json", "User-Agent": "InfraPulse/1.0"}
    if cfg.get("secret"):
        sig = hmac.new(cfg["secret"].encode(), body, hashlib.sha256).hexdigest()
        headers["X-InfraPulse-Signature"] = f"sha256={sig}"
    _post(cfg["url"], content=body, headers=headers)


def _each(recipients: list[str], send) -> None:
    if not recipients:
        raise RuntimeError("No phone numbers on this channel.")
    errors = []
    for to in recipients:
        try:
            send(to)
        except Exception as e:
            errors.append(f"{to[:4]}…{to[-2:]}: {str(e)[:200]}")
    if errors:
        raise RuntimeError(f"{len(errors)} of {len(recipients)} failed: " + "; ".join(errors))


def _twilio(cfg: dict, to: str, body: str, whatsapp: bool) -> None:
    pre = "whatsapp:" if whatsapp else ""
    r = httpx.post(f"{TWILIO_API}/Accounts/{cfg['account_sid']}/Messages.json", timeout=TIMEOUT,
                   auth=(cfg["account_sid"], cfg["auth_token"]), data={"From": pre + cfg["from_number"], "To": pre + to, "Body": body})
    if r.status_code >= 300:
        try:
            raise RuntimeError(f"Twilio {r.status_code}: {r.json().get('message', '')[:200]}")
        except ValueError:
            raise RuntimeError(f"Twilio HTTP {r.status_code}")


def _send_sms(cfg: dict, m: Message) -> None:
    body = m.short(320)
    if cfg.get("provider") == "http":
        headers = {"User-Agent": "InfraPulse/1.0"}
        if cfg.get("token"):
            headers["Authorization"] = f"Bearer {cfg['token']}"
        _each(cfg.get("recipients") or [], lambda to: _post(cfg["url"], json={"to": to, "text": body}, headers=headers))
    else:
        _each(cfg.get("recipients") or [], lambda to: _twilio(cfg, to, body, False))


def _send_whatsapp(cfg: dict, m: Message) -> None:
    body = m.short(1000)
    if cfg.get("provider") != "meta":
        _each(cfg.get("recipients") or [], lambda to: _twilio(cfg, to, body, True))
        return
    headers = {"Authorization": f"Bearer {cfg['access_token']}"}
    url = f"{META_API}/{cfg['phone_number_id']}/messages"

    def one(to: str) -> None:
        msg: dict = {"messaging_product": "whatsapp", "to": to.lstrip("+")}
        if cfg.get("template_name"):    # needed to start a conversation (outside the 24-hour window)
            msg.update(type="template", template={"name": cfg["template_name"], "language": {"code": cfg.get("template_lang") or "en"},
                                                  "components": [{"type": "body", "parameters": [{"type": "text", "text": m.short(900)}]}]})
        else:
            msg.update(type="text", text={"body": body, "preview_url": False})
        r = httpx.post(url, json=msg, headers=headers, timeout=TIMEOUT)
        if r.status_code >= 300:
            try:
                raise RuntimeError(f"WhatsApp {r.status_code}: {r.json().get('error', {}).get('message', '')[:200]}")
            except ValueError:
                raise RuntimeError(f"WhatsApp HTTP {r.status_code}")
    _each(cfg.get("recipients") or [], one)


def spoken(m: Message) -> str:
    """What a phone call says: short, no symbols or links."""
    kind = {"opened": "New incident", "resolved": "Resolved", "reminder": "Still open",
            "escalation": "Escalated", "test": "Test call"}.get(m.kind, "Incident")
    ref = f" number {m.incident_id}" if m.incident_id else ""
    title = re.sub(r"[^\w\s.,:/()-]", " ", m.title)
    return f"InfraPulse. {kind}{ref}. Severity {m.severity}. {title}."


def twiml_say(text: str, repeat: int = 2) -> str:
    """TwiML that reads the message `repeat` times."""
    once = html.escape(text)
    say = f'<Say voice="alice">{once}</Say>'
    return '<?xml version="1.0" encoding="UTF-8"?><Response>' + '<Pause length="1"/>'.join([say] * repeat) + "</Response>"


def _send_voice(cfg: dict, m: Message) -> None:
    twiml = twiml_say(spoken(m), int(cfg.get("repeat") or 2))

    def one(to: str) -> None:
        r = httpx.post(f"{TWILIO_API}/Accounts/{cfg['account_sid']}/Calls.json", timeout=TIMEOUT,
                       auth=(cfg["account_sid"], cfg["auth_token"]),
                       data={"From": cfg["from_number"], "To": to, "Twiml": twiml})
        if r.status_code >= 300:
            try:
                raise RuntimeError(f"Twilio {r.status_code}: {r.json().get('message', '')[:200]}")
            except ValueError:
                raise RuntimeError(f"Twilio HTTP {r.status_code}")
    _each(cfg.get("recipients") or [], one)


def _send_email(cfg: dict, m: Message, smtp: dict) -> None:
    if not smtp.get("host") or not smtp.get("username") or not smtp.get("password"):
        raise RuntimeError("SMTP isn't configured. Set it in Settings → Email / SMTP.")
    msg = MIMEMultipart("alternative")
    msg["Subject"] = m.subject.replace("\n", " ")
    msg["From"] = smtp.get("from") or smtp["username"]
    msg["To"] = ", ".join(cfg["recipients"])
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="infrapulse")
    msg.attach(MIMEText(m.text(), "plain", "utf-8"))
    msg.attach(MIMEText(m.html(), "html", "utf-8"))
    port = int(smtp.get("port") or 465)
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(smtp["host"], port, context=ctx, timeout=TIMEOUT) as s:
            s.login(smtp["username"], smtp["password"])
            s.sendmail(msg["From"], cfg["recipients"], msg.as_string())
    else:
        with smtplib.SMTP(smtp["host"], port, timeout=TIMEOUT) as s:
            s.starttls(context=ctx)
            s.login(smtp["username"], smtp["password"])
            s.sendmail(msg["From"], cfg["recipients"], msg.as_string())


def send_plain_email(smtp: dict, to: list[str], subject: str, body: str) -> str | None:
    """A plain-text email (password reset codes…). Returns None on success, or an error string."""
    if not smtp.get("host") or not smtp.get("username") or not smtp.get("password"):
        return "SMTP isn't configured. Set it in Settings → Email / SMTP."
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = " ".join(subject.splitlines())
    msg["From"] = smtp.get("from") or smtp["username"]
    msg["To"] = ", ".join(to)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="infrapulse")
    try:
        port = int(smtp.get("port") or 465)
        ctx = ssl.create_default_context()
        if port == 465:
            with smtplib.SMTP_SSL(smtp["host"], port, context=ctx, timeout=TIMEOUT) as s:
                s.login(smtp["username"], smtp["password"])
                s.sendmail(msg["From"], to, msg.as_string())
        else:
            with smtplib.SMTP(smtp["host"], port, timeout=TIMEOUT) as s:
                s.starttls(context=ctx)
                s.login(smtp["username"], smtp["password"])
                s.sendmail(msg["From"], to, msg.as_string())
    except Exception as e:
        return str(e)[:500] or e.__class__.__name__
    return None


def deliver(ctype: str, cfg: dict, m: Message, smtp: dict | None = None, retries: int = 1) -> str | None:
    """Send one message. Returns None on success, or an error string."""
    last = None
    for attempt in range(retries + 1):
        try:
            if ctype == "telegram":
                _send_telegram(cfg, m)
            elif ctype == "slack":
                _send_slack(cfg, m)
            elif ctype == "teams":
                _send_teams(cfg, m)
            elif ctype == "webhook":
                _send_webhook(cfg, m)
            elif ctype == "email":
                _send_email(cfg, m, smtp or {})
            elif ctype == "sms":
                _send_sms(cfg, m)
            elif ctype == "whatsapp":
                _send_whatsapp(cfg, m)
            elif ctype == "voice":
                _send_voice(cfg, m)
            elif ctype == "push":
                return "Push channels are sent through oncall.deliver_via (they need the database)."
            elif ctype == "oncall":
                return "On-call channels are sent through oncall.deliver_via (they need the schedule)."
            else:
                return f"Unknown channel type {ctype}"
            return None
        except Exception as e:  # network, auth, HTTP errors → retry once, then report
            last = str(e)[:500] or e.__class__.__name__
            if attempt < retries:
                time.sleep(2)
    log.warning("Notification via %s failed: %s", ctype, last)
    return last


def smtp_settings(db) -> dict:
    return {"host": settings_store.get(db, "smtp_host", "smtp.gmail.com"),
            "port": settings_store.get(db, "smtp_port", "465"),
            "from": settings_store.get(db, "alert_from_email", ""),
            "username": settings_store.get_encrypted(db, "smtp_username", ""),
            "password": settings_store.get_encrypted(db, "smtp_password", "")}
