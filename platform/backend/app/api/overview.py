"""Overview tiles. Reads the legacy tables directly while the rewrite is in progress."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.core.db import get_db
from app.models.user import User
from app.services.metrics import status_of

router = APIRouter(prefix="/overview", tags=["overview"])


class OverviewOut(BaseModel):
    servers_total: int
    servers_online: int
    servers_offline: int


@router.get("", response_model=OverviewOut)
def overview(db: Session = Depends(get_db), user: User = Depends(current_user)):
    if not db.scalar(text("SELECT to_regclass('machine_registry') IS NOT NULL")):
        return OverviewOut(servers_total=0, servers_online=0, servers_offline=0)
    if not user.is_admin and not user.can_view_servers:
        return OverviewOut(servers_total=0, servers_online=0, servers_offline=0)
    from app.api.servers import allowed_tables  # noqa: PLC0415
    allowed = allowed_tables(db, user)           # servers given one by one, by organization or department
    seen = [r for r in db.execute(text("SELECT table_name, last_seen, report_interval FROM machine_registry")).mappings()
            if allowed is None or r["table_name"] in allowed]
    online = sum(status_of(r) == "online" for r in seen)
    return OverviewOut(servers_total=len(seen), servers_online=online, servers_offline=len(seen) - online)
