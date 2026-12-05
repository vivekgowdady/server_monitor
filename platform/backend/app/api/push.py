"""Turn browser / installed-app notifications on and off for the signed-in user."""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.core.db import get_db
from app.models.incident import PushSubscription
from app.models.user import User
from app.services import push

router = APIRouter(prefix="/push", tags=["push"])


class SubscriptionIn(BaseModel):
    endpoint: str = Field(max_length=2000)
    keys: dict[str, str]


class EndpointIn(BaseModel):
    endpoint: str = Field(max_length=2000)


@router.get("/key")
def public_key(db: Session = Depends(get_db), _: User = Depends(current_user)):
    try:
        pub, _priv = push.vapid_keys(db)
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    return {"public_key": pub}


@router.get("/devices")
def my_devices(db: Session = Depends(get_db), user: User = Depends(current_user)):
    rows = db.scalars(select(PushSubscription).where(PushSubscription.user_id == user.id)
                      .order_by(PushSubscription.created_at)).all()
    return [{"id": r.id, "endpoint": r.endpoint, "user_agent": r.user_agent, "created_at": r.created_at.isoformat(),
             "last_used_at": r.last_used_at.isoformat() if r.last_used_at else None} for r in rows]


@router.post("/subscribe", status_code=201)
def subscribe(body: SubscriptionIn, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        row = push.subscribe(db, user.id, body.model_dump(), request.headers.get("user-agent", ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"id": row.id}


@router.post("/unsubscribe")
def unsubscribe(body: EndpointIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return {"removed": push.unsubscribe(db, user.id, body.endpoint)}


@router.post("/test")
def test(db: Session = Depends(get_db), user: User = Depends(current_user)):
    try:
        ok, errors = push.send_to_users(db, [user.id], "InfraPulse test", "Notifications work on this device.", "/profile",
                                        tag="test")
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    if not ok:
        raise HTTPException(400, errors[0] if errors else "No device has notifications turned on for your account.")
    return {"sent": ok}
