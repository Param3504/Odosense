from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    DailyReconciliation,
    EnergyEvent,
    EnergyEventFieldReview,
    EnergyEventOdometerReview,
    EnergyEventResult,
    EnergyEventReview,
    EnergyEventTimeReview,
    EnergyWindow,
    Flag,
    OdometerReading,
    OdometerReadingReview,
)
from app.notes import NOTE_MAX

NEEDS_NOTE = "a note is required: say why"
LIMIT = 20


def clean_note(note, required: bool):
    stripped = note.strip() if isinstance(note, str) else ""
    if len(stripped) > NOTE_MAX:
        raise HTTPException(status_code=422, detail=f"the note must be at most {NOTE_MAX} characters")
    if required and not stripped:
        raise HTTPException(status_code=422, detail=NEEDS_NOTE)
    return stripped or None


def snapshot(session: Session, vehicle_id: int, days, event_id=None) -> dict:
    figures = []
    for day in days:
        row = session.scalars(
            select(DailyReconciliation).where(
                DailyReconciliation.vehicle_id == vehicle_id, DailyReconciliation.day == day
            )
        ).first()
        figures.append(
            {
                "day": day.isoformat(),
                "state": row.state if row is not None else None,
                "unexplained_km": row.unexplained_km if row is not None else None,
            }
        )
    window = None
    held = False
    if event_id is not None:
        result = session.scalars(
            select(EnergyEventResult).where(EnergyEventResult.energy_event_id == event_id)
        ).first()
        if result is not None:
            held = bool(result.held)
            found = session.get(EnergyWindow, result.window_id) if result.window_id else None
            if found is not None:
                window = {"state": found.state, "gap": found.gap_qty, "unit": found.unit}
    flags = session.scalars(
        select(Flag).where(Flag.vehicle_id == vehicle_id, Flag.status == "open")
    ).all()
    return {"days": figures, "window": window, "open_flags": len(flags), "fill_held": held}


def withdrawn_now(session: Session, vehicle_id: int, now: datetime) -> int:
    return len(
        session.scalars(
            select(Flag).where(
                Flag.vehicle_id == vehicle_id, Flag.status == "withdrawn", Flag.withdrawn_at == now
            )
        ).all()
    )


def _km(value):
    if value is None:
        return "not judged"
    rounded = round(value, 2)
    return f"{int(rounded) if rounded == int(rounded) else rounded} km"


def _plural(count, word):
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def effect_figures(before: dict, after: dict, withdrawn: int) -> dict:
    parts = []
    down = False
    for b, a in zip(before["days"], after["days"]):
        if b["unexplained_km"] == a["unexplained_km"] and b["state"] == a["state"]:
            continue
        parts.append(
            f"unexplained km on {b['day']} went from {_km(b['unexplained_km'])} ({b['state']}) "
            f"to {_km(a['unexplained_km'])} ({a['state']})"
        )
        if (
            b["unexplained_km"] is not None
            and a["unexplained_km"] is not None
            and a["unexplained_km"] < b["unexplained_km"]
        ):
            down = True
    bw, aw = before["window"], after["window"]
    if bw is not None and aw is not None and (
        bw["state"] != aw["state"] or bw["gap"] != aw["gap"] or bw["unit"] != aw["unit"]
    ):
        parts.append(
            f"the energy window went from {bw['state']} ({_gap(bw['gap'])} {bw['unit']} gap) "
            f"to {aw['state']} ({_gap(aw['gap'])} {aw['unit']} gap)"
        )
        if bw["gap"] is not None and aw["gap"] is not None and aw["gap"] < bw["gap"]:
            down = True
    if withdrawn:
        parts.append(f"{_plural(withdrawn, 'flag')} withdrawn")
    return {"parts": parts, "moved_down": down}


def _shown(value):
    return "not given" if value is None else str(value)


def _gap(value):
    if value is None:
        return "not judged"
    rounded = round(value, 2)
    return str(int(rounded) if rounded == int(rounded) else rounded)


def build_effect(head, uploaded, corrected, unit, moved, held_before, held_after, before, after, withdrawn, extra):
    figures = effect_figures(before, after, withdrawn)
    released = bool(held_before and not held_after)
    text = head + (": " + "; ".join(figures["parts"]) if figures["parts"] else "") + "."
    return {
        **extra,
        "uploaded": uploaded,
        "corrected": corrected,
        "unit": unit,
        "released_hold": released,
        "moved": moved,
        "before_figures": before,
        "after_figures": after,
        "flags_withdrawn": withdrawn,
        "text": text,
        "leaves_evidence_out": released or figures["moved_down"],
    }


def corrections_for_car(session: Session, vehicle_id: int) -> list:
    rows = []
    for review, reading in session.execute(
        select(OdometerReadingReview, OdometerReading)
        .join(OdometerReading, OdometerReading.id == OdometerReadingReview.odometer_reading_id)
        .where(OdometerReadingReview.vehicle_id == vehicle_id, OdometerReadingReview.status == "corrected")
    ):
        rows.append(
            {
                "kind": "reading",
                "item_id": reading.id,
                "day": reading.recorded_at.date().isoformat(),
                "uploaded": reading.reading_km,
                "corrected": review.corrected_km,
                "unit": "km",
                "note": review.note,
                "decided_at": review.decided_at,
            }
        )
    for review, event in session.execute(
        select(EnergyEventReview, EnergyEvent)
        .join(EnergyEvent, EnergyEvent.id == EnergyEventReview.energy_event_id)
        .where(EnergyEventReview.vehicle_id == vehicle_id, EnergyEventReview.status == "corrected")
    ):
        rows.append(
            {
                "kind": "fill_quantity",
                "item_id": event.id,
                "day": event.occurred_at.date().isoformat(),
                "uploaded": event.quantity,
                "corrected": review.corrected_quantity,
                "unit": event.unit,
                "note": review.note,
                "decided_at": review.decided_at,
            }
        )
    for review, event in session.execute(
        select(EnergyEventOdometerReview, EnergyEvent)
        .join(EnergyEvent, EnergyEvent.id == EnergyEventOdometerReview.energy_event_id)
        .where(
            EnergyEventOdometerReview.vehicle_id == vehicle_id,
            EnergyEventOdometerReview.status == "corrected",
        )
    ):
        rows.append(
            {
                "kind": "fill_odometer",
                "item_id": event.id,
                "day": event.occurred_at.date().isoformat(),
                "uploaded": event.odometer_km,
                "corrected": review.corrected_km,
                "unit": "km",
                "note": review.note,
                "decided_at": review.decided_at,
            }
        )
    for review, event in session.execute(
        select(EnergyEventTimeReview, EnergyEvent)
        .join(EnergyEvent, EnergyEvent.id == EnergyEventTimeReview.energy_event_id)
        .where(EnergyEventTimeReview.vehicle_id == vehicle_id, EnergyEventTimeReview.status == "corrected")
    ):
        rows.append(
            {
                "kind": "fill_time",
                "item_id": event.id,
                "day": event.occurred_at.date().isoformat(),
                "uploaded": event.occurred_at.isoformat(),
                "corrected": review.corrected_at.isoformat() if review.corrected_at else None,
                "unit": None,
                "note": review.note,
                "decided_at": review.decided_at,
            }
        )
    for review, event in session.execute(
        select(EnergyEventFieldReview, EnergyEvent)
        .join(EnergyEvent, EnergyEvent.id == EnergyEventFieldReview.energy_event_id)
        .where(EnergyEventFieldReview.vehicle_id == vehicle_id)
    ):
        differing = [n for n in review.fields if getattr(review, n) != getattr(event, n)]
        if not differing:
            continue
        rows.append(
            {
                "kind": "fill_fields",
                "item_id": event.id,
                "day": event.occurred_at.date().isoformat(),
                "uploaded": ", ".join(f"{n} {_shown(getattr(event, n))}" for n in differing),
                "corrected": ", ".join(f"{n} {_shown(getattr(review, n))}" for n in differing),
                "unit": None,
                "note": review.note,
                "decided_at": review.decided_at,
            }
        )
    rows.sort(key=lambda r: (r["decided_at"], r["item_id"]), reverse=True)
    return [{**r, "decided_at": r["decided_at"].isoformat()} for r in rows[:LIMIT]]
