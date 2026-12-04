"""
Automation (Operations → Automation): admin-approved recovery actions.

  GET    /api/automation                       servers (what each allows), actions, rules, settings
  GET    /api/automation/targets/{table}       PM2 apps / services / containers on a server, with state
  POST   /api/automation/actions               request an action        (users with access to that server)
  POST   /api/automation/actions/{id}/approve  approve                  (admin; second admin if two-person rule is on)
  POST   /api/automation/actions/{id}/reject   reject                   (admin)
  POST   /api/automation/actions/{id}/cancel   cancel before it runs    (requester or admin)
  GET    /api/automation/actions/{id}          one action with its audit trail
  POST/PUT/DELETE /api/automation/rules[/{id}] recovery rules           (admin)
  PUT    /api/automation/settings              two-person rule          (admin)
"""
import os
import threading
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.servers import allowed_tables, raw_cursor, servers_user
from app.core.access import require_actor, require_page
from app.core.db import get_db
from app.models.automation import ACTIONS, TARGET_KEY, AutomationAction, AutomationEvent, AutomationRule
from app.models.user import User
from app.services import app_settings as settings_store
from app.services import automation as svc
from app.services import metrics as m

router = APIRouter(prefix="/automation", tags=["automation"], dependencies=[Depends(require_page("automation"))])


def _iso(v):
    if v is None:
        return None
    return (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).isoformat()


def _names(db: Session) -> dict[int, str]:
    return {u.id: u.username for u in db.scalars(select(User))}


def _servers(db: Session) -> dict[str, dict]:
    cols = "table_name, system_name, location, last_seen"
    try:
        with db.begin_nested():
            rows = db.execute(text(f"SELECT {cols}, actions_allowed, actions_seen_at FROM machine_registry")).mappings().all()
    except Exception:
        rows = [{**r, "actions_allowed": None, "actions_seen_at": None}
                for r in db.execute(text(f"SELECT {cols} FROM machine_registry")).mappings().all()]
    return {r["table_name"]: {"table_name": r["table_name"], "system_name": r["system_name"], "location": r["location"],
                              "status": m.effective_status(r["last_seen"]),
                              "allowed": [a for a in (r["actions_allowed"] or "").split(",") if a in ACTIONS],
                              "reported_at": _iso(r["actions_seen_at"])} for r in rows}


def _check_server(db: Session, user: User, table: str) -> None:
    allowed = allowed_tables(db, user)
    if not m.TABLE_RE.match(table or "") or (allowed is not None and table not in allowed):
        raise HTTPException(404, "Server not found")


def _action_out(a: AutomationAction, names: dict, servers: dict, user: User | None = None, two_person: bool = False) -> dict:
    s = servers.get(a.table_name, {})
    out = {"id": a.id, "table_name": a.table_name, "server": s.get("system_name") or a.table_name, "location": s.get("location"),
           "action": a.action, "action_label": ACTIONS.get(a.action, a.action), "target": a.target or {},
           "description": svc.describe(a), "reason": a.reason, "source": a.source, "rule_id": a.rule_id, "status": a.status,
           "requested_by": names.get(a.requested_by) if a.requested_by else None, "requested_at": _iso(a.requested_at),
           "approved_by": names.get(a.approved_by) if a.approved_by else None, "approved_at": _iso(a.approved_at),
           "decided_by": names.get(a.decided_by) if a.decided_by else None, "sent_at": _iso(a.sent_at),
           "finished_at": _iso(a.finished_at), "output": a.output}
    if user is not None:
        out["can_approve"] = user.is_admin and a.status == "pending" and not (two_person and a.requested_by == user.id)
        out["can_cancel"] = a.status in ("pending", "approved") and (user.is_admin or a.requested_by == user.id)
    return out


def _rule_out(r: AutomationRule, servers: dict) -> dict:
    s = servers.get(r.table_name, {})
    return {"id": r.id, "name": r.name, "table_name": r.table_name, "server": s.get("system_name") or r.table_name,
            "action": r.action, "action_label": ACTIONS.get(r.action, r.action), "target": r.target or {},
            "description": svc.describe(r), "for_minutes": r.for_minutes, "cooldown_minutes": r.cooldown_minutes,
            "enabled": r.enabled, "down_since": _iso(r.down_since), "last_proposed_at": _iso(r.last_proposed_at),
            "last_state": r.last_state, "server_allows": r.action in s.get("allowed", [])}


@router.get("")
def overview(status: str = "all", limit: int = Query(200, ge=1, le=1000),
             db: Session = Depends(get_db), user: User = Depends(servers_user)):
    visible = allowed_tables(db, user)
    servers = {t: s for t, s in _servers(db).items() if visible is None or t in visible}
    names, tp = _names(db), svc.two_person(db)
    q = select(AutomationAction).order_by(AutomationAction.requested_at.desc()).limit(limit)
    if visible is not None:
        q = q.where(AutomationAction.table_name.in_(list(visible) or [""]))
    if status in ("pending", "approved", "sent", "succeeded", "failed", "rejected", "cancelled", "expired"):
        q = q.where(AutomationAction.status == status)
    acts = [_action_out(a, names, servers, user, tp) for a in db.scalars(q)]
    since = datetime.now(timezone.utc) - timedelta(days=30)
    recent = db.scalars(select(AutomationAction).where(AutomationAction.requested_at >= since)).all()
    if visible is not None:
        recent = [a for a in recent if a.table_name in visible]
    done = [a for a in recent if a.status in ("succeeded", "failed")]
    rules = [_rule_out(r, servers) for r in db.scalars(select(AutomationRule).order_by(AutomationRule.name))
             if visible is None or r.table_name in visible]
    return {"actions": acts, "rules": rules, "servers": sorted(servers.values(), key=lambda s: (s["system_name"] or "").lower()),
            "action_types": [{"id": k, "label": v, "target_key": TARGET_KEY[k]} for k, v in ACTIONS.items()],
            "is_admin": user.is_admin, "two_person": tp,
            "summary": {"pending": sum(1 for a in recent if a.status == "pending"),
                        "running": sum(1 for a in recent if a.status in ("approved", "sent")),
                        "succeeded_30d": sum(1 for a in done if a.status == "succeeded"),
                        "failed_30d": sum(1 for a in done if a.status == "failed"),
                        "success_rate_30d": round(sum(1 for a in done if a.status == "succeeded") * 100 / len(done), 1) if done else None,
                        "opted_in": sum(1 for s in servers.values() if s["allowed"]), "servers": len(servers),
                        "rules": len(rules)}}


@router.get("/targets/{table}")
def targets(table: str, db: Session = Depends(get_db), user: User = Depends(servers_user)):
    _check_server(db, user, table)
    allowed, seen = svc.allowed_actions(db, table)
    snap = svc.snapshot(raw_cursor(db), table) if db.bind.dialect.name == "postgresql" else {"pm2": [], "services": [], "containers": [], "fresh": False}
    return {"allowed": allowed, "reported_at": _iso(seen), **snap}


@router.get("/actions/{aid}")
def action_detail(aid: int, db: Session = Depends(get_db), user: User = Depends(servers_user)):
    a = db.get(AutomationAction, aid)
    if a is None:
        raise HTTPException(404, "Action not found")
    _check_server(db, user, a.table_name)
    names = _names(db)
    events = db.scalars(select(AutomationEvent).where(AutomationEvent.action_id == aid).order_by(AutomationEvent.at, AutomationEvent.id))
    return {**_action_out(a, names, _servers(db), user, svc.two_person(db)),
            "events": [{"at": _iso(e.at), "kind": e.kind, "user": names.get(e.user_id) if e.user_id else None, "message": e.message}
                       for e in events]}


class RequestIn(BaseModel):
    table_name: str = Field(max_length=80)
    action: str
    target: dict
    reason: str = Field(default="", max_length=2000)


def _notify_later(action_id: int) -> None:
    """Approval notifications go out after the request is saved, off the request thread."""
    def run():
        from app.core.db import session_factory  # noqa: PLC0415
        try:
            with session_factory() as db:
                a = db.get(AutomationAction, action_id)
                if a is not None and a.status == "pending":
                    s = _servers(db).get(a.table_name, {})
                    svc.notify_approval(db, a, s.get("system_name") or a.table_name, os.getenv("PLATFORM_PUBLIC_URL", "").rstrip("/"))
                    db.commit()
        except Exception as e:
            svc.log.warning("approval notification failed: %s", e)
    if os.getenv("PLATFORM_ENGINE", "1") == "1":       # not in tests
        threading.Thread(target=run, name="approval-notify", daemon=True).start()


@router.post("/actions", status_code=201)
def create(body: RequestIn, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    _check_server(db, user, body.table_name)
    try:
        a = svc.request(db, body.table_name, body.action, body.target, body.reason, user.id)
    except svc.AutomationError as e:
        raise HTTPException(e.status, str(e))
    db.commit()
    _notify_later(a.id)
    return _action_out(a, _names(db), _servers(db), user, svc.two_person(db))


def _act(db: Session, aid: int, user: User) -> AutomationAction:
    a = db.get(AutomationAction, aid)
    if a is None:
        raise HTTPException(404, "Action not found")
    _check_server(db, user, a.table_name)
    return a


class NoteIn(BaseModel):
    note: str = Field(default="", max_length=2000)


@router.post("/actions/{aid}/approve")
def approve(aid: int, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    a = _act(db, aid, admin)
    try:
        svc.approve(db, a, admin.id)
    except svc.AutomationError as e:
        raise HTTPException(e.status, str(e))
    return _action_out(a, _names(db), _servers(db), admin, svc.two_person(db))


@router.post("/actions/{aid}/reject")
def reject(aid: int, body: NoteIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    a = _act(db, aid, admin)
    try:
        svc.decide(db, a, admin.id, "rejected", body.note)
    except svc.AutomationError as e:
        raise HTTPException(e.status, str(e))
    return _action_out(a, _names(db), _servers(db), admin)


@router.post("/actions/{aid}/cancel")
def cancel(aid: int, body: NoteIn, db: Session = Depends(get_db), user: User = Depends(require_actor)):
    a = _act(db, aid, user)
    if not (user.is_admin or a.requested_by == user.id):
        raise HTTPException(403, "Only the requester or an admin can cancel this.")
    try:
        svc.decide(db, a, user.id, "cancelled", body.note)
    except svc.AutomationError as e:
        raise HTTPException(e.status, str(e))
    return _action_out(a, _names(db), _servers(db), user)


class RuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    table_name: str = Field(max_length=80)
    action: str
    target: dict
    for_minutes: int = Field(default=5, ge=1, le=1440)
    cooldown_minutes: int = Field(default=60, ge=5, le=10080)
    enabled: bool = True


def _apply_rule(db: Session, r: AutomationRule, body: RuleIn) -> None:
    if not m.TABLE_RE.match(body.table_name) or db.execute(text("SELECT 1 FROM machine_registry WHERE table_name = :t"),
                                                           {"t": body.table_name}).first() is None:
        raise HTTPException(404, "Server not found")
    try:
        target = svc.clean_target(body.action, body.target)
    except svc.AutomationError as e:
        raise HTTPException(422, str(e))
    changed = (r.table_name, r.action, r.target) != (body.table_name, body.action, target)
    r.name, r.table_name, r.action, r.target = body.name.strip(), body.table_name, body.action, target
    r.for_minutes, r.cooldown_minutes, r.enabled = body.for_minutes, body.cooldown_minutes, body.enabled
    if changed:
        r.down_since, r.last_state = None, ""


@router.post("/rules", status_code=201)
def create_rule(body: RuleIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    r = AutomationRule(created_by=admin.id, created_at=datetime.now(timezone.utc), last_state="")
    _apply_rule(db, r, body)
    try:
        with db.begin_nested():
            db.add(r)
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A rule with that name already exists.")
    return _rule_out(r, _servers(db))


@router.put("/rules/{rid}")
def update_rule(rid: int, body: RuleIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    r = db.get(AutomationRule, rid)
    if r is None:
        raise HTTPException(404, "Rule not found")
    _apply_rule(db, r, body)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise HTTPException(409, "A rule with that name already exists.")
    return _rule_out(r, _servers(db))


@router.delete("/rules/{rid}", status_code=204)
def delete_rule(rid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    r = db.get(AutomationRule, rid)
    if r is None:
        raise HTTPException(404, "Rule not found")
    db.delete(r)


class SettingsIn(BaseModel):
    two_person: bool


@router.put("/settings")
def save_settings(body: SettingsIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    settings_store.put(db, "automation_two_person", "1" if body.two_person else "0")
    return {"two_person": body.two_person}
