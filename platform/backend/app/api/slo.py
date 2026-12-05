"""SLO targets (Insights → SLOs). Viewers with the Analytics page see them; admins manage them."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import current_user, require_admin
from app.api.servers import allowed_tables
from app.core.access import require_page
from app.core.db import get_db
from app.models.slo import SloTarget
from app.models.user import User
from app.services import slo

router = APIRouter(prefix="/slo", tags=["slo"], dependencies=[Depends(require_page("analytics"))])


class SloIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str
    target: str = Field(min_length=1, max_length=120)
    objective_pct: float = Field(ge=50, le=99.999)
    window_days: int = 30

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        if v not in slo.KINDS:
            raise ValueError("Choose a server, an endpoint check or a backup job.")
        return v

    @field_validator("window_days")
    @classmethod
    def _window(cls, v: int) -> int:
        if v not in slo.WINDOWS:
            raise ValueError("The window is 7, 30 or 90 days.")
        return v

    @field_validator("name", "target")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()


def _get(db: Session, sid: int) -> SloTarget:
    s = db.get(SloTarget, sid)
    if s is None:
        raise HTTPException(404, "SLO not found")
    return s


@router.get("")
def list_slos(db: Session = Depends(get_db), user: User = Depends(current_user)):
    allowed = allowed_tables(db, user)          # None = every server
    items = []
    for s in db.scalars(select(SloTarget).order_by(SloTarget.name)):
        if s.kind == "server" and allowed is not None and s.target not in allowed:
            continue
        items.append(slo.out(db, s, slo.evaluate(db, s)))
    return {"items": items, "summary": {
        "total": len(items), "breached": sum(1 for i in items if i["status"] == "breached"),
        "at_risk": sum(1 for i in items if i["status"] == "at_risk")}}


@router.post("", status_code=201)
def create(body: SloIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    s = SloTarget(**body.model_dump(), created_at=datetime.now(timezone.utc))
    db.add(s)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "An SLO with that name already exists.")
    return slo.out(db, s, slo.evaluate(db, s))


@router.put("/{sid}")
def update(sid: int, body: SloIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    s = _get(db, sid)
    for k, v in body.model_dump().items():
        setattr(s, k, v)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "An SLO with that name already exists.")
    return slo.out(db, s, slo.evaluate(db, s))


@router.delete("/{sid}", status_code=204)
def remove(sid: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    db.delete(_get(db, sid))
