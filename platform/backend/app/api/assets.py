"""Purchase / warranty records per server (Hardware inventory). Admins edit; inventory viewers read."""
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.api.deps import current_user, require_admin
from app.api.servers import allowed_tables
from app.core.access import require_page
from app.core.db import get_db
from app.models.slo import AssetRecord
from app.models.user import User

router = APIRouter(prefix="/assets", tags=["assets"], dependencies=[Depends(require_page("inventory"))])

WARN_DAYS = 30


class AssetIn(BaseModel):
    asset_tag: str = Field(default="", max_length=60)
    vendor: str = Field(default="", max_length=120)
    purchase_date: date | None = None
    warranty_until: date | None = None
    cost: float | None = Field(default=None, ge=0)
    invoice_ref: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=2000)


def warranty_state(until: date | None, today: date | None = None) -> str:
    if until is None:
        return "unknown"
    left = (until - (today or date.today())).days
    return "expired" if left < 0 else "expiring" if left <= WARN_DAYS else "covered"


def _out(a: AssetRecord) -> dict:
    return {"server_table": a.server_table, "asset_tag": a.asset_tag, "vendor": a.vendor,
            "purchase_date": a.purchase_date.isoformat() if a.purchase_date else None,
            "warranty_until": a.warranty_until.isoformat() if a.warranty_until else None,
            "warranty_state": warranty_state(a.warranty_until), "cost": a.cost, "invoice_ref": a.invoice_ref,
            "notes": a.notes, "updated_at": a.updated_at.isoformat() if a.updated_at else None, "updated_by": a.updated_by}


@router.get("")
def list_assets(db: Session = Depends(get_db), user: User = Depends(current_user)):
    allowed = allowed_tables(db, user)
    rows = [a for a in db.scalars(select(AssetRecord)) if allowed is None or a.server_table in allowed]
    return {"items": {a.server_table: _out(a) for a in rows}}


@router.put("/{table}")
def save(table: str, body: AssetIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    if db.execute(text("SELECT 1 FROM machine_registry WHERE table_name = :t"), {"t": table}).first() is None:
        raise HTTPException(404, "Server not found")
    if body.purchase_date and body.warranty_until and body.warranty_until < body.purchase_date:
        raise HTTPException(400, "The warranty can't end before the purchase date.")
    a = db.get(AssetRecord, table) or AssetRecord(server_table=table)
    for k, v in body.model_dump().items():
        setattr(a, k, v.strip() if isinstance(v, str) else v)
    a.updated_at, a.updated_by = datetime.now(timezone.utc), admin.username
    db.add(a)
    db.flush()
    return _out(a)
