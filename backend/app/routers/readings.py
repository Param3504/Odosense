from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import (
    OdometerReading,
    OdometerReadingResult,
    OdometerReadingReview,
    OdometerStepReset,
    OdometerStepResult,
    Owner,
)
from app.notes import RequiredNote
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


class StepBody(BaseModel):
    note: RequiredNote


def _step_for(session, owner, reading_id):
    reading = session.scalars(
        select(OdometerReading).where(
            OdometerReading.id == reading_id, OdometerReading.owner_id == owner.id
        )
    ).first()
    if reading is None:
        raise HTTPException(status_code=404, detail="odometer reading not found")
    step = session.scalars(
        select(OdometerStepResult).where(OdometerStepResult.odometer_reading_id == reading.id)
    ).first()
    return reading, step


def _step_effect(step):
    return {
        "from_km": step.from_km,
        "to_km": step.to_km,
        "recorded_at": step.recorded_at.isoformat(),
        "reversible": True,
    }


@router.post("/odometer-readings/{reading_id}/reset")
def record_step_reset(
    reading_id: int,
    body: StepBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    reading, step = _step_for(session, owner, reading_id)
    if step is None or not step.continues or step.state != "open":
        raise HTTPException(
            status_code=422, detail="this reading is not an odometer step that continues from the lower figure"
        )
    now = now_ist()
    reset = session.scalars(
        select(OdometerStepReset).where(OdometerStepReset.odometer_reading_id == reading.id)
    ).first()
    if reset is None:
        reset = OdometerStepReset(
            owner_id=owner.id, vehicle_id=reading.vehicle_id, odometer_reading_id=reading.id
        )
        session.add(reset)
    reset.effective_at = reading.recorded_at
    reset.note = body.note
    reset.decided_at = now
    reset.removed_at = None
    decisions.record(
        session,
        owner.id,
        reading.vehicle_id,
        "odometer_reset_recorded",
        ("reading", reading.id, reading.recorded_at.date()),
        "recorded",
        body.note,
        _step_effect(step),
        True,
        now,
    )
    session.commit()
    rebuild(
        session,
        owner.id,
        {reading.vehicle_id},
        None,
        now,
        "odometer_step_recorded",
        change_note=body.note,
    )
    return {
        "odometer_reading_id": reading.id,
        "state": "recorded",
        "effective_at": reset.effective_at.isoformat(),
        "decided_at": now.isoformat(),
    }


@router.delete("/odometer-readings/{reading_id}/reset")
def remove_step_reset(
    reading_id: int,
    body: StepBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    reading, step = _step_for(session, owner, reading_id)
    reset = session.scalars(
        select(OdometerStepReset).where(OdometerStepReset.odometer_reading_id == reading.id)
    ).first()
    if reset is None or reset.removed_at is not None or step is None:
        raise HTTPException(status_code=409, detail="no reset is recorded for this reading")
    now = now_ist()
    reset.removed_at = now
    decisions.record(
        session,
        owner.id,
        reading.vehicle_id,
        "odometer_reset_removed",
        ("reading", reading.id, reading.recorded_at.date()),
        "removed",
        body.note,
        _step_effect(step),
        False,
        now,
    )
    session.commit()
    rebuild(
        session,
        owner.id,
        {reading.vehicle_id},
        None,
        now,
        "odometer_step_removed",
        change_note=body.note,
    )
    return {"odometer_reading_id": reading.id, "state": "open", "removed_at": now.isoformat()}
