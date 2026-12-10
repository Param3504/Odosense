from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import Owner, Vehicle
from app.services.rebuild import rebuild as run_rebuild
from app.timeutil import now_ist

router = APIRouter()


@router.post("/rebuild")
def rebuild_all(owner: Owner = Depends(current_owner), session: Session = Depends(get_session)):
    ids = set(session.scalars(select(Vehicle.id).where(Vehicle.owner_id == owner.id)))
    return run_rebuild(session, owner.id, ids, None, now_ist(), "data_changed")
