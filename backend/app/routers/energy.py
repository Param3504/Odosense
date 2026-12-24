from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.engine.duplicates import DUPLICATE_REASONS
from app.models import (
    EnergyEvent,
    EnergyEventOdometerReview,
    EnergyEventResult,
    EnergyEventReview,
    EnergyEventTimeReview,
    EnergyNotCounted,
    Owner,
)
from app.notes import require_note
from app.services import decisions
from app.services.rebuild import rebuild
from app.timeutil import now_ist, to_ist

router = APIRouter()


class ReviewBody(BaseModel):
    status: Literal["confirmed", "corrected", "excluded"]
    corrected_quantity: float | None = Field(default=None, gt=0)
    note: str | None = None

    @model_validator(mode="after")
    def excluded_needs_a_note(self):
        if self.status == "excluded":
            self.note = require_note(self.note or "")
        return self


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
    if body.status == "excluded":
        held_reason = session.scalar(
            select(EnergyEventResult.held_reason).where(
                EnergyEventResult.owner_id == owner.id, EnergyEventResult.energy_event_id == event.id
            )
        )
        reported = session.scalars(
            select(EnergyNotCounted.id).where(
                EnergyNotCounted.owner_id == owner.id, EnergyNotCounted.counted_event_id == event.id
            )
        ).first()
        if held_reason not in DUPLICATE_REASONS and reported is None:
            raise HTTPException(status_code=422, detail="only a possible duplicate can be left out")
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
    decisions.record(
        session,
        owner.id,
        event.vehicle_id,
        "fill_review",
        ("fill", event.id, event.occurred_at.date()),
        body.status,
        body.note,
        {
            "quantity": event.quantity,
            "corrected_quantity": review.corrected_quantity,
            "unit": event.unit,
            "energy_type": event.energy_type,
            "occurred_at": event.occurred_at.isoformat(),
        },
        body.status == "excluded",
        now,
    )
    session.commit()
    rebuild(session, owner.id, {event.vehicle_id}, None, now, "data_changed")
    return {
        "energy_event_id": event.id,
        "status": review.status,
        "corrected_quantity": review.corrected_quantity,
        "decided_at": review.decided_at.isoformat(),
    }


class OdometerBody(BaseModel):
    status: Literal["confirmed", "corrected"]
    reading_km: float | None = None
    note: str | None = None


@router.post("/energy-events/{event_id}/odometer")
def review_event_odometer(
    event_id: int,
    body: OdometerBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    event = session.scalars(
        select(EnergyEvent).where(EnergyEvent.id == event_id, EnergyEvent.owner_id == owner.id)
    ).first()
    if event is None:
        raise HTTPException(status_code=404, detail="energy event not found")
    if body.status == "corrected" and (body.reading_km is None or body.reading_km < 0):
        raise HTTPException(status_code=422, detail="reading_km must be zero or more")
    result = session.scalars(
        select(EnergyEventResult).where(EnergyEventResult.energy_event_id == event.id)
    ).first()
    if result is None or result.odometer_state != "conflict":
        raise HTTPException(status_code=409, detail="the odometer figure on this fill is not in conflict")
    now = now_ist()
    review = session.scalars(
        select(EnergyEventOdometerReview).where(EnergyEventOdometerReview.energy_event_id == event.id)
    ).first()
    if review is None:
        review = EnergyEventOdometerReview(
            owner_id=owner.id, vehicle_id=event.vehicle_id, energy_event_id=event.id
        )
        session.add(review)
    review.status = body.status
    review.corrected_km = body.reading_km if body.status == "corrected" else None
    review.note = body.note
    review.decided_at = now
    decisions.record(
        session,
        owner.id,
        event.vehicle_id,
        "fill_odometer_review",
        ("fill", event.id, event.occurred_at.date()),
        body.status,
        body.note,
        {
            "stated_km": event.odometer_km,
            "corrected_km": review.corrected_km,
            "occurred_at": event.occurred_at.isoformat(),
        },
        False,
        now,
    )
    session.commit()
    rebuild(session, owner.id, {event.vehicle_id}, None, now, "data_changed")
    result = session.scalars(
        select(EnergyEventResult).where(EnergyEventResult.energy_event_id == event.id)
    ).first()
    return {
        "energy_event_id": event.id,
        "status": review.status,
        "reading_km": review.corrected_km,
        "odometer_state": result.odometer_state,
        "odometer_used_km": result.odometer_used_km,
        "decided_at": review.decided_at.isoformat(),
    }


class TimeBody(BaseModel):
    status: Literal["confirmed", "corrected"]
    corrected_at: datetime | None = None
    note: str | None = None


@router.post("/energy-events/{event_id}/time")
def review_event_time(
    event_id: int,
    body: TimeBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    event = session.scalars(
        select(EnergyEvent).where(EnergyEvent.id == event_id, EnergyEvent.owner_id == owner.id)
    ).first()
    if event is None:
        raise HTTPException(status_code=404, detail="energy event not found")
    if body.status == "corrected" and body.corrected_at is None:
        raise HTTPException(status_code=422, detail="corrected_at is required")
    result = session.scalars(
        select(EnergyEventResult).where(EnergyEventResult.energy_event_id == event.id)
    ).first()
    if result is None or not result.time_note:
        raise HTTPException(status_code=409, detail="this fill has no time note")
    now = now_ist()
    review = session.scalars(
        select(EnergyEventTimeReview).where(EnergyEventTimeReview.energy_event_id == event.id)
    ).first()
    if review is None:
        review = EnergyEventTimeReview(
            owner_id=owner.id, vehicle_id=event.vehicle_id, energy_event_id=event.id
        )
        session.add(review)
    review.status = body.status
    review.corrected_at = to_ist(body.corrected_at) if body.status == "corrected" else None
    review.note = body.note
    review.decided_at = now
    decisions.record(
        session,
        owner.id,
        event.vehicle_id,
        "fill_time_review",
        ("fill", event.id, event.occurred_at.date()),
        body.status,
        body.note,
        {
            "occurred_at": event.occurred_at.isoformat(),
            "corrected_at": review.corrected_at.isoformat() if review.corrected_at else None,
        },
        False,
        now,
    )
    session.commit()
    rebuild(session, owner.id, {event.vehicle_id}, None, now, "data_changed")
    result = session.scalars(
        select(EnergyEventResult).where(EnergyEventResult.energy_event_id == event.id)
    ).first()
    return {
        "energy_event_id": event.id,
        "status": review.status,
        "corrected_at": review.corrected_at.isoformat() if review.corrected_at else None,
        "time_note": result.time_note,
        "time_state": result.time_state,
        "decided_at": review.decided_at.isoformat(),
    }
