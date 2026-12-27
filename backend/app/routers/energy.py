from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.engine.duplicates import DUPLICATE_REASONS
from app.models import (
    EnergyEvent,
    EnergyEventFullReview,
    EnergyEventOdometerReview,
    EnergyEventResult,
    EnergyEventReview,
    EnergyEventTimeReview,
    EnergyNotCounted,
    Owner,
)
from app.config import load_settings
from app.notes import require_note
from app.services import corrections, decisions
from app.services.car_facts import plain
from app.services.rebuild import rebuild
from app.timeutil import now_ist, to_ist

router = APIRouter()


def _held_after(session, event_id, field):
    result = session.scalars(
        select(EnergyEventResult).where(EnergyEventResult.energy_event_id == event_id)
    ).first()
    if result is None:
        return False
    if field == "held":
        return bool(result.held)
    return result.odometer_state == "conflict"


def _apply(session, owner, event, now, days, write, kind, choice, note, effect, leaves_out, detail=None):
    before = corrections.snapshot(session, event.vehicle_id, days, event.id) if detail else None
    try:
        write()
        session.flush()
        rebuild(session, owner.id, {event.vehicle_id}, None, now, "data_changed", commit=False)
        if detail:
            after = corrections.snapshot(session, event.vehicle_id, days, event.id)
            figures = corrections.build_effect(
                detail["head"],
                detail["uploaded"],
                detail["corrected"],
                detail["unit"],
                detail["moved"],
                detail["held_before"],
                _held_after(session, event.id, detail["held_field"]),
                before,
                after,
                corrections.withdrawn_now(session, event.vehicle_id, now),
                effect,
            )
            leaves_out = figures.pop("leaves_evidence_out")
            effect = figures
        decisions.record(
            session,
            owner.id,
            event.vehicle_id,
            kind,
            ("fill", event.id, event.occurred_at.date()),
            choice,
            note,
            effect,
            leaves_out,
            now,
        )
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the review could not be applied; nothing was changed")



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
    result = session.scalars(
        select(EnergyEventResult).where(EnergyEventResult.energy_event_id == event.id)
    ).first()
    held_before = review is None and result is not None and result.held_reason is not None
    detail = None
    if body.status == "corrected":
        share = load_settings(session, owner.id).energy_tol_pct
        needed = held_before or abs(quantity - event.quantity) > share * event.quantity
        note = corrections.clean_note(body.note, needed)
        detail = {
            "head": f"Corrected a fill of {plain(event.quantity)} {event.unit} on {event.occurred_at.date().isoformat()} "
            f"to {plain(quantity)} {event.unit}",
            "uploaded": event.quantity,
            "corrected": quantity,
            "unit": event.unit,
            "moved": abs(quantity - event.quantity),
            "held_before": held_before,
            "held_field": "held",
        }
    else:
        note = corrections.clean_note(body.note, body.status == "excluded")
    holder = {}

    def write():
        row = review
        if row is None:
            row = EnergyEventReview(owner_id=owner.id, vehicle_id=event.vehicle_id, energy_event_id=event.id)
            session.add(row)
        row.status = body.status
        row.corrected_quantity = quantity
        row.note = note
        row.decided_at = now
        holder["row"] = row

    _apply(
        session,
        owner,
        event,
        now,
        [event.occurred_at.date()],
        write,
        "fill_review",
        body.status,
        note,
        {
            "quantity": event.quantity,
            "corrected_quantity": quantity,
            "unit": event.unit,
            "energy_type": event.energy_type,
            "occurred_at": event.occurred_at.isoformat(),
        },
        body.status == "excluded",
        detail,
    )
    row = holder["row"]
    return {
        "energy_event_id": event.id,
        "status": row.status,
        "corrected_quantity": row.corrected_quantity,
        "decided_at": row.decided_at.isoformat(),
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
    detail = None
    if body.status == "corrected":
        tolerance = load_settings(session, owner.id).tol_abs_km
        stated = event.odometer_km
        needed = stated is None or abs(body.reading_km - stated) > tolerance
        note = corrections.clean_note(body.note, needed)
        detail = {
            "head": f"Corrected the odometer figure on the fill of {event.occurred_at.date().isoformat()} "
            f"from {plain(stated)} km to {plain(body.reading_km)} km",
            "uploaded": stated,
            "corrected": body.reading_km,
            "unit": "km",
            "moved": abs(body.reading_km - stated) if stated is not None else None,
            "held_before": True,
            "held_field": "odometer",
        }
    else:
        note = corrections.clean_note(body.note, False)
    holder = {}

    def write():
        row = review
        if row is None:
            row = EnergyEventOdometerReview(
                owner_id=owner.id, vehicle_id=event.vehicle_id, energy_event_id=event.id
            )
            session.add(row)
        row.status = body.status
        row.corrected_km = body.reading_km if body.status == "corrected" else None
        row.note = note
        row.decided_at = now
        holder["row"] = row

    _apply(
        session,
        owner,
        event,
        now,
        [event.occurred_at.date()],
        write,
        "fill_odometer_review",
        body.status,
        note,
        {
            "stated_km": event.odometer_km,
            "corrected_km": body.reading_km if body.status == "corrected" else None,
            "occurred_at": event.occurred_at.isoformat(),
        },
        False,
        detail,
    )
    row = holder["row"]
    result = session.scalars(
        select(EnergyEventResult).where(EnergyEventResult.energy_event_id == event.id)
    ).first()
    return {
        "energy_event_id": event.id,
        "status": row.status,
        "reading_km": row.corrected_km,
        "odometer_state": result.odometer_state,
        "odometer_used_km": result.odometer_used_km,
        "decided_at": row.decided_at.isoformat(),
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
    held_before = review is None and result.held_reason is not None
    detail = None
    days = [event.occurred_at.date()]
    corrected_at = to_ist(body.corrected_at) if body.status == "corrected" else None
    if body.status == "corrected":
        other_day = corrected_at.date() != event.occurred_at.date()
        note = corrections.clean_note(body.note, held_before or other_day)
        if other_day:
            days.append(corrected_at.date())
        days.sort()
        detail = {
            "head": f"Corrected the time of a fill from {event.occurred_at.isoformat()} "
            f"to {corrected_at.isoformat()}",
            "uploaded": event.occurred_at.isoformat(),
            "corrected": corrected_at.isoformat(),
            "unit": "minutes",
            "moved": round(abs((corrected_at - event.occurred_at).total_seconds()) / 60, 2),
            "held_before": held_before,
            "held_field": "held",
        }
    else:
        note = corrections.clean_note(body.note, False)
    holder = {}

    def write():
        row = review
        if row is None:
            row = EnergyEventTimeReview(
                owner_id=owner.id, vehicle_id=event.vehicle_id, energy_event_id=event.id
            )
            session.add(row)
        row.status = body.status
        row.corrected_at = corrected_at
        row.note = note
        row.decided_at = now
        holder["row"] = row

    _apply(
        session,
        owner,
        event,
        now,
        days,
        write,
        "fill_time_review",
        body.status,
        note,
        {
            "occurred_at": event.occurred_at.isoformat(),
            "corrected_at": corrected_at.isoformat() if corrected_at else None,
        },
        False,
        detail,
    )
    row = holder["row"]
    result = session.scalars(
        select(EnergyEventResult).where(EnergyEventResult.energy_event_id == event.id)
    ).first()
    return {
        "energy_event_id": event.id,
        "status": row.status,
        "corrected_at": row.corrected_at.isoformat() if row.corrected_at else None,
        "time_note": result.time_note,
        "time_state": result.time_state,
        "decided_at": row.decided_at.isoformat(),
    }


class FullBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_full: bool
    note: str | None = None


@router.post("/energy-events/{event_id}/full")
def state_full_flag(
    event_id: int,
    body: FullBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    event = session.scalars(
        select(EnergyEvent).where(EnergyEvent.id == event_id, EnergyEvent.owner_id == owner.id)
    ).first()
    if event is None:
        raise HTTPException(status_code=404, detail="energy event not found")
    note = corrections.clean_note(body.note, not body.is_full)
    now = now_ist()
    days = [event.occurred_at.date()]
    holder = {}
    try:
        before = corrections.snapshot(session, event.vehicle_id, days, event.id)
        row = session.scalars(
            select(EnergyEventFullReview).where(EnergyEventFullReview.energy_event_id == event.id)
        ).first()
        if row is None:
            row = EnergyEventFullReview(owner_id=owner.id, vehicle_id=event.vehicle_id, energy_event_id=event.id)
            session.add(row)
        row.is_full = body.is_full
        row.note = note
        row.decided_at = now
        holder["row"] = row
        session.flush()
        rebuild(session, owner.id, {event.vehicle_id}, None, now, "data_changed", commit=False)
        after = corrections.snapshot(session, event.vehicle_id, days, event.id)
        said = "a full fill" if body.is_full else "not a full fill"
        figures = corrections.build_effect(
            f"Stated that the fill of {plain(event.quantity)} {event.unit} on {days[0].isoformat()} is {said}",
            event.is_full,
            body.is_full,
            "flag",
            None,
            False,
            False,
            before,
            after,
            corrections.withdrawn_now(session, event.vehicle_id, now),
            {"field": "is_full", "quantity": event.quantity, "fill_unit": event.unit},
        )
        figures.pop("leaves_evidence_out")
        decisions.record(
            session,
            owner.id,
            event.vehicle_id,
            "fill_full_review",
            ("fill", event.id, days[0]),
            "confirmed" if body.is_full else "corrected",
            note,
            figures,
            not body.is_full,
            now,
        )
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the review could not be applied; nothing was changed")
    row = holder["row"]
    return {
        "energy_event_id": event.id,
        "is_full": row.is_full,
        "note": row.note,
        "decided_at": row.decided_at.isoformat(),
    }
