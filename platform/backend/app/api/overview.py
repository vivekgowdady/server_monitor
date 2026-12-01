"""Overview tiles. Reads the legacy tables directly while the rewrite is in progress."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.core.db import get_db
from app.models.user import User

router = APIRouter(prefix="/overview", tags=["overview"])


class OverviewOut(BaseModel):
    servers_total: int
    servers_online: int
    servers_offline: int


@router.get("", response_model=OverviewOut)
def overview(db: Session = Depends(get_db), user: User = Depends(current_user)):
    if not db.scalar(text("SELECT to_regclass('machine_registry') IS NOT NULL")):
        return OverviewOut(servers_total=0, servers_online=0, servers_offline=0)
    sql = """
        SELECT COUNT(*) AS total,
               COUNT(*) FILTER (WHERE status = 'online') AS online
        FROM machine_registry
    """
    params = {}
    if not user.is_admin:
        # Same rule as the legacy app (User.allowed_servers): a non-admin sees
        # only the servers listed for them in user_server_access.
        if not user.can_view_servers:
            return OverviewOut(servers_total=0, servers_online=0, servers_offline=0)
        sql += " WHERE table_name IN (SELECT table_name FROM user_server_access WHERE user_id = :uid)"
        params["uid"] = user.id
    row = db.execute(text(sql), params).one()
    return OverviewOut(servers_total=row.total, servers_online=row.online,
                       servers_offline=row.total - row.online)
