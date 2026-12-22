from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import OdometerReading, OdometerReadingResult, OdometerReadingReview, Owner
from app.services import decisions
from app.services.rebuild import rebuild
from app.timeutil import now_ist

router = APIRouter()


class ReadingReviewBody(BaseModel):
    status: Literal["confirmed", "corrected"]
    corrected_km: float | None = None
    note: str | None = None


@router.post("/odometer-readings/{reading_id}/review")
def review_reading(
    reading_id: int,
    body: ReadingReviewBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    reading = session.scalars(
        select(OdometerReading).where(
            OdometerReading.id == reading_id, OdometerReading.owner_id == owner.id
        )
    ).first()
    if reading is None:
        raise HTTPException(status_code=404, detail="odometer reading not found")
    if body.status == "corrected" and (body.corrected_km is None or body.corrected_km < 0):
        raise HTTPException(status_code=422, detail="corrected_km must be zero or more")
    review = session.scalars(
        select(OdometerReadingReview).where(OdometerReadingReview.odometer_reading_id == reading.id)
    ).first()
    result = session.scalars(
        select(OdometerReadingResult).where(OdometerReadingResult.odometer_reading_id == reading.id)
    ).first()
    if review is None and (result is None or result.state != "held"):
        raise HTTPException(status_code=409, detail="this odometer reading is not held for review")
    now = now_ist()
    if review is None:
        review = OdometerReadingReview(
            owner_id=owner.id, vehicle_id=reading.vehicle_id, odometer_reading_id=reading.id
        )
        session.add(review)
    review.status = body.status
    review.corrected_km = body.corrected_km if body.status == "corrected" else None
    review.note = body.note
    review.decided_at = now
    decisions.record(
        session,
        owner.id,
        reading.vehicle_id,
        "reading_review",
        ("reading", reading.id, reading.recorded_at.date()),
        body.status,
        body.note,
        {
            "reading_km": reading.reading_km,
            "corrected_km": review.corrected_km,
            "recorded_at": reading.recorded_at.isoformat(),
        },
        False,
        now,
    )
    session.commit()
    rebuild(session, owner.id, {reading.vehicle_id}, None, now, "data_changed")
    result = session.scalars(
        select(OdometerReadingResult).where(OdometerReadingResult.odometer_reading_id == reading.id)
    ).first()
    return {
        "odometer_reading_id": reading.id,
        "status": review.status,
        "corrected_km": review.corrected_km,
        "state": result.state if result is not None else review.status,
        "decided_at": review.decided_at.isoformat(),
    }
