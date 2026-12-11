from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import EnergyEvent, EnergyEventReview, Owner
from app.services.rebuild import rebuild
from app.timeutil import now_ist

router = APIRouter()


class ReviewBody(BaseModel):
    status: Literal["confirmed", "corrected"]
    corrected_quantity: float | None = Field(default=None, gt=0)
    note: str | None = None


@router.post("/energy-events/{event_id}/review")
def review_event(
    event_id: int,
    body: ReviewBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    event = session.scalars(
        select(EnergyEvent).where(EnergyEvent.id == event_id, EnergyEvent.owner_id == owner.id)
    ).first()
    if event is None:
        raise HTTPException(status_code=404, detail="energy event not found")
    if body.status == "corrected" and body.corrected_quantity is None:
        raise HTTPException(status_code=422, detail="corrected_quantity is required")
    quantity = body.corrected_quantity if body.status == "corrected" else None
    now = now_ist()
    review = session.scalars(
        select(EnergyEventReview).where(EnergyEventReview.energy_event_id == event.id)
    ).first()
    if review is None:
        review = EnergyEventReview(
            owner_id=owner.id, vehicle_id=event.vehicle_id, energy_event_id=event.id
        )
        session.add(review)
    review.status = body.status
    review.corrected_quantity = quantity
    review.note = body.note
    review.decided_at = now
    session.commit()
    rebuild(session, owner.id, {event.vehicle_id}, None, now, "data_changed")
    return {
        "energy_event_id": event.id,
        "status": review.status,
        "corrected_quantity": review.corrected_quantity,
        "decided_at": review.decided_at.isoformat(),
    }
