"""
AI review (admin only).

  GET  /api/review        is it set up, which model, and the snapshot KPIs
  POST /api/review/run    collect a snapshot, ask the model, return markdown
"""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.api.servers import raw_cursor
from app.core.db import get_db
from app.models.user import User
from app.services import ai_review

router = APIRouter(prefix="/review", tags=["review"])


def _kpis(d: dict) -> dict:
    return {"servers": len(d["machines"]), "online": d["online"], "offline": d["offline"],
            "incidents": len(d["incidents"]), "checks_down": sum(1 for c in d["checks"] if c["status"] == "down"),
            "feeds_stopped": sum(1 for w in d["watches"] if w["state"] in ("dead", "error"))}


@router.get("")
def status(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    d = ai_review.collect(raw_cursor(db), with_forecast=False)
    return {"configured": ai_review.configured(), "model": ai_review.model(), "snapshot": _kpis(d)}


@router.post("/run")
async def run(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    # The snapshot reads every server (and its 14-day disk forecast): run it off
    # the event loop so other requests and live streams aren't frozen meanwhile.
    d = await run_in_threadpool(lambda: ai_review.collect(raw_cursor(db)))
    try:
        text, used = await run_in_threadpool(ai_review.review_with_model, ai_review.prompt(d))
    except ai_review.ReviewError as e:
        raise HTTPException(e.status, str(e))
    return {"text": text, "model": used, "generated_at": d["generated_at"], "snapshot": _kpis(d)}
