from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import Owner
from app.notes import RequiredNote
from app.services import time_meaning
from app.services.rebuild import rebuild
from app.timeutil import now_ist

router = APIRouter()


class MeaningBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meaning: Literal["start", "end", "not_stated", "date_only", "posted_date"]
    note: RequiredNote
    lag_days: int | None = None


@router.post("/energy-sources/{source}/time-meaning")
def set_time_meaning(
    source: str,
    body: MeaningBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    now = now_ist()
    cars = time_meaning.sources_with_unstated(session, owner.id, source)
    row, entry = time_meaning.set_meaning(session, owner.id, source, body.meaning, body.note, now, body.lag_days)
    session.commit()
    if cars:
        rebuild(session, owner.id, cars, None, now, "data_changed", change_note="time meaning changed")
    return {"source": row.source, "meaning": row.meaning, "lag_days": row.lag_days, "decision_id": entry.id}
