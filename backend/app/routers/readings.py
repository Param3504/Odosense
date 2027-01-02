from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.action_refusals import failed, item, item_words, not_found, refuse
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
from app.config import load_settings
from app.notes import RequiredNote
from app.services import corrections, decisions
from app.engine.figures import exact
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
        not_found()
    if body.status == "corrected" and (body.corrected_km is None or body.corrected_km < 0):
        refuse(422, "The corrected reading must be zero or more; nothing was changed.")
    review = session.scalars(
        select(OdometerReadingReview).where(OdometerReadingReview.odometer_reading_id == reading.id)
    ).first()
    result = session.scalars(
        select(OdometerReadingResult).where(OdometerReadingResult.odometer_reading_id == reading.id)
    ).first()
    if review is None and (result is None or result.state != "held"):
        refuse(
            409,
            f"{item_words(session, 'reading', reading)} is not held for review; nothing was changed; reload.",
            [item(session, "reading", reading, "it is not held for review")],
            reload=True,
        )
    held_before = review is None and result is not None and result.state == "held"
    uploaded = reading.reading_km
    if body.status == "corrected":
        tolerance = load_settings(session, owner.id).tol_abs_km
        note = corrections.clean_note(body.note, held_before or abs(body.corrected_km - uploaded) > tolerance)
    else:
        note = corrections.clean_note(body.note, False)
    now = now_ist()
    days = [reading.recorded_at.date(), reading.recorded_at.date() + timedelta(days=1)]
    before = corrections.snapshot(session, reading.vehicle_id, days)
    try:
        if review is None:
            review = OdometerReadingReview(
                owner_id=owner.id, vehicle_id=reading.vehicle_id, odometer_reading_id=reading.id
            )
            session.add(review)
        review.status = body.status
        review.corrected_km = body.corrected_km if body.status == "corrected" else None
        review.note = note
        review.decided_at = now
        session.flush()
        rebuild(session, owner.id, {reading.vehicle_id}, None, now, "data_changed", commit=False)
        after_result = session.scalars(
            select(OdometerReadingResult).where(OdometerReadingResult.odometer_reading_id == reading.id)
        ).first()
        effect = {
            "reading_km": reading.reading_km,
            "corrected_km": review.corrected_km,
            "recorded_at": reading.recorded_at.isoformat(),
        }
        leaves_out = False
        if body.status == "corrected":
            after = corrections.snapshot(session, reading.vehicle_id, days)
            detail = corrections.build_effect(
                f"Corrected the odometer reading of {reading.recorded_at.isoformat()} from "
                f"{exact(uploaded)} km to {exact(body.corrected_km)} km",
                uploaded,
                body.corrected_km,
                "km",
                abs(body.corrected_km - uploaded),
                held_before,
                after_result is not None and after_result.state == "held",
                before,
                after,
                corrections.withdrawn_now(session, reading.vehicle_id, now),
                effect,
            )
            leaves_out = detail.pop("leaves_evidence_out")
            effect = detail
        decisions.record(
            session,
            owner.id,
            reading.vehicle_id,
            "reading_review",
            ("reading", reading.id, reading.recorded_at.date()),
            body.status,
            note,
            effect,
            leaves_out,
            now,
        )
        session.commit()
    except Exception:
        session.rollback()
        failed("The review could not be applied; nothing was changed.")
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
        not_found()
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
    try:
        session.flush()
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
        rebuild(
            session,
            owner.id,
            {reading.vehicle_id},
            None,
            now,
            "odometer_step_recorded",
            change_note=body.note,
            commit=False,
        )
        session.commit()
    except Exception:
        session.rollback()
        failed("The reset could not be recorded; nothing was changed.")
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
        refuse(
            409,
            f"No reset is recorded for {item_words(session, 'reading', reading)}. Nothing was changed.",
        )
    now = now_ist()
    reset.removed_at = now
    try:
        session.flush()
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
        rebuild(
            session,
            owner.id,
            {reading.vehicle_id},
            None,
            now,
            "odometer_step_removed",
            change_note=body.note,
            commit=False,
        )
        session.commit()
    except Exception:
        session.rollback()
        failed("The reset could not be removed; nothing was changed.")
    return {"odometer_reading_id": reading.id, "state": "open", "removed_at": now.isoformat()}
