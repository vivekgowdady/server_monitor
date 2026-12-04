"""
Security Center: sessions, security policies and the audit trail.

  GET  /api/account/sessions                    your signed-in sessions
  POST /api/account/sessions/{sid}/revoke       sign one of them out
  POST /api/account/sessions/revoke-others      sign out everywhere else

  GET  /api/security-center/sessions            (admin) every active session
  POST /api/security-center/sessions/{sid}/revoke
  POST /api/security-center/users/{uid}/sign-out
  GET  /api/security-center/policies            (admin)
  PUT  /api/security-center/policies

  GET  /api/audit                               (admin, auditor, security analyst) newest first
  GET  /api/audit/export                        same filters, as CSV (the export is itself audited)
"""
import csv
import io
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import client_ip, current_user, require_admin, signed_in_user
from app.core.access import require_auditor
from app.core.db import get_db
from app.models.audit import AUDIT_MIN_DAYS, AuditEvent, UserSession
from app.models.user import User
from app.services import app_settings as store
from app.services import audit, policy, sessions

router = APIRouter(tags=["security-center"])


def _names(db: Session) -> dict[int, str]:
    return dict(db.execute(select(User.id, User.username)).all())


# ── your own sessions ──

@router.get("/account/sessions")
def my_sessions(request: Request, db: Session = Depends(get_db), user: User = Depends(signed_in_user)):
    cur = getattr(request.state, "session_id", None)
    return {"sessions": [sessions.out(s, cur) for s in sessions.active(db, user.id)]}


@router.post("/account/sessions/revoke-others")
def revoke_my_others(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    n = sessions.revoke_user(db, user.id, user.id, keep=getattr(request.state, "session_id", None))
    audit.log(db, request, "session.revoke_others", target=f"user:{user.id}", detail={"ended": n})
    return {"ended": n}


@router.post("/account/sessions/{sid}/revoke")
def revoke_mine(sid: str, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    s = db.get(UserSession, sid)
    if not s or s.user_id != user.id:
        raise HTTPException(404, "Session not found.")
    sessions.revoke(db, sid, user.id)
    audit.log(db, request, "session.revoke", target=f"user:{user.id}", detail={"session": sid[:8]})
    return {"ok": True}


# ── admin: every session ──

@router.get("/security-center/sessions")
def all_sessions(request: Request, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    names = _names(db)
    cur = getattr(request.state, "session_id", None)
    return {"sessions": [sessions.out(s, cur, names) for s in sessions.active(db)]}


@router.post("/security-center/sessions/{sid}/revoke")
def admin_revoke(sid: str, request: Request, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    s = db.get(UserSession, sid)
    if not s:
        raise HTTPException(404, "Session not found.")
    sessions.revoke(db, sid, admin.id)
    audit.log(db, request, "session.revoke", target=f"user:{s.user_id}", detail={"session": sid[:8]})
    return {"ok": True}


@router.post("/security-center/users/{uid}/sign-out")
def admin_sign_out_user(uid: int, request: Request, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    u = db.get(User, uid)
    if not u:
        raise HTTPException(404, "User not found.")
    keep = getattr(request.state, "session_id", None) if uid == admin.id else None
    n = sessions.revoke_user(db, uid, admin.id, keep=keep)
    audit.log(db, request, "session.sign_out_user", target=f"user:{uid} {u.username}", detail={"ended": n})
    return {"ended": n}


# ── admin: policies ──

class PoliciesIn(BaseModel):
    require_admin_2fa: bool
    ip_allowlist: str = Field(default="", max_length=4000)
    session_idle_minutes: int = Field(ge=0, le=7 * 24 * 60)
    automation_enabled: bool
    automation_max_per_hour: int = Field(ge=0, le=100)
    vuln_scan_enabled: bool | None = None          # None = leave as is


def _policies(db: Session) -> dict:
    return {"require_admin_2fa": policy.flag(db, "require_admin_2fa", False),
            "ip_allowlist": store.get(db, "ip_allowlist", "") or "",
            "session_idle_minutes": policy.int_setting(db, "session_idle_minutes", 0),
            "automation_enabled": policy.flag(db, "automation_enabled", True),
            "automation_max_per_hour": policy.int_setting(db, "automation_max_per_hour", 0),
            "vuln_scan_enabled": policy.flag(db, "vuln_scan_enabled", False),
            "audit_min_days": AUDIT_MIN_DAYS}


@router.get("/security-center/policies")
def get_policies(request: Request, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    admins = db.scalars(select(User).where(User.role == "admin", User.is_active.is_(True))).all()
    return {**_policies(db), "your_ip": client_ip(request),
            "admins_without_2fa": sorted(u.username for u in admins if not u.totp_enabled)}


@router.put("/security-center/policies")
def put_policies(body: PoliciesIn, request: Request, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    try:
        nets = policy.parse_cidrs(body.ip_allowlist)
    except ValueError as e:
        raise HTTPException(422, f"IP allowlist: {e}")
    if nets and not policy.ip_allowed(client_ip(request), nets):
        raise HTTPException(422, f"Your own address ({client_ip(request)}) isn't in the allowlist; saving it would lock you out.")
    if body.require_admin_2fa and not admin.totp_enabled:
        raise HTTPException(422, "Turn on 2-step verification for your own account first (Profile).")
    before = _policies(db)
    store.put(db, "require_admin_2fa", "1" if body.require_admin_2fa else "0")
    store.put(db, "ip_allowlist", "\n".join(str(n) for n in nets))
    store.put(db, "session_idle_minutes", str(body.session_idle_minutes))
    store.put(db, "automation_enabled", "1" if body.automation_enabled else "0")
    store.put(db, "automation_max_per_hour", str(body.automation_max_per_hour))
    if body.vuln_scan_enabled is not None:
        store.put(db, "vuln_scan_enabled", "1" if body.vuln_scan_enabled else "0")
    policy.reset_cache()
    after = _policies(db)
    audit.log(db, request, "settings.security_policies", target="policies", detail={"changes": audit.changes(before, after)})
    return after


# ── audit trail ──

def _query(db: Session, q: str, action: str, result: str, days: int, before_id: int | None, limit: int):
    stmt = select(AuditEvent)
    if days:
        stmt = stmt.where(AuditEvent.at >= datetime.now(timezone.utc) - timedelta(days=days))
    if action:
        stmt = stmt.where(AuditEvent.action.like(action.replace("%", "") + "%"))
    if result:
        stmt = stmt.where(AuditEvent.result == result)
    if q:
        like = f"%{q.replace('%', '')}%"
        stmt = stmt.where(or_(AuditEvent.actor.ilike(like), AuditEvent.target.ilike(like), AuditEvent.ip.ilike(like)))
    if before_id:
        stmt = stmt.where(AuditEvent.id < before_id)
    return db.scalars(stmt.order_by(AuditEvent.id.desc()).limit(limit)).all()


def _event(e: AuditEvent) -> dict:
    at = e.at if e.at is None or e.at.tzinfo else e.at.replace(tzinfo=timezone.utc)
    return {"id": e.id, "at": at.isoformat() if at else None, "actor_id": e.actor_id, "actor": e.actor, "ip": e.ip,
            "action": e.action, "target": e.target, "result": e.result, "detail": e.detail or {}}


@router.get("/audit")
def audit_list(q: str = Query("", max_length=100), action: str = Query("", max_length=80),
               result: str = Query("", pattern="^(|ok|failed|denied)$"), days: int = Query(30, ge=0, le=3650),
               before_id: int | None = None, limit: int = Query(100, ge=1, le=500),
               db: Session = Depends(get_db), _: User = Depends(require_auditor)):
    rows = _query(db, q, action, result, days, before_id, limit)
    return {"events": [_event(e) for e in rows], "next_before_id": rows[-1].id if len(rows) == limit else None,
            "retention_days": AUDIT_MIN_DAYS}


@router.get("/audit/export")
def audit_export(request: Request, q: str = Query("", max_length=100), action: str = Query("", max_length=80),
                 result: str = Query("", pattern="^(|ok|failed|denied)$"), days: int = Query(30, ge=0, le=3650),
                 db: Session = Depends(get_db), _: User = Depends(require_auditor)):
    rows = _query(db, q, action, result, days, None, 50000)
    audit.log(db, request, "audit.export", target="audit_events",
              detail={"rows": len(rows), "filters": {"q": q, "action": action, "result": result, "days": days}})
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "time (UTC)", "actor", "actor_id", "ip", "action", "target", "result", "detail"])
    for e in rows:
        d = _event(e)
        # Neutralise spreadsheet formulas in user-controlled cells.
        safe = [("'" + str(v)) if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v
                for v in (d["actor"], d["ip"], d["action"], d["target"])]
        w.writerow([d["id"], d["at"], safe[0], d["actor_id"], safe[1], safe[2], safe[3], d["result"], d["detail"]])
    name = f"audit-{datetime.now(timezone.utc):%Y%m%d-%H%M}.csv"
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})
