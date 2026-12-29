import hashlib
import json
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    EnergyEvent,
    EnergyEventFieldReview,
    EnergyEventFullReview,
    EnergyEventOdometerReview,
    EnergyEventReview,
    GpsTrip,
    OdometerReading,
    OdometerReadingResult,
    OdometerReadingReview,
    RowConflict,
    TripFigureReview,
    TripResult,
    TripReview,
    Upload,
)
from app.services import corrections, decisions
from app.services.holds import sync_hold_marks
from app.services.rebuild import rebuild
from app.timeutil import now_ist

LISTED_LIMIT = 20
DECIDED_STATES = ("kept", "used", "reversed")
FIELD_REVIEWED = ("unit", "measure_point", "amount", "charge_level_pct")
LABELS = {
    "reading_km": ("reading", "km"),
    "distance_km": ("distance", "km"),
    "quantity": ("quantity", None),
    "unit": ("unit", ""),
    "is_full": ("full flag", ""),
    "measure_point": ("measure point", ""),
    "amount": ("amount", ""),
    "odometer_km": ("odometer", "km"),
    "charge_level_pct": ("charge level", "percent"),
}
ENERGY_FIELDS = ("quantity", "unit", "is_full", "measure_point", "amount", "odometer_km", "charge_level_pct")


def plain(value):
    if value is None:
        return "not given"
    if isinstance(value, bool):
        return "full" if value else "not full"
    if isinstance(value, float):
        rounded = round(value, 2)
        return str(int(rounded)) if rounded == int(rounded) else str(rounded)
    return str(value)


def phrase(values: dict, unit, labelled: bool = True) -> str:
    parts = []
    for name in sorted(values, key=lambda n: list(LABELS).index(n)):
        label, label_unit = LABELS[name]
        suffix = unit if label_unit is None else label_unit
        figure = plain(values[name])
        if suffix and values[name] is not None:
            figure = f"{figure} {suffix}"
        parts.append(f"{label} {figure}" if labelled else figure)
    return ", ".join(parts)


def uploaded_key(uploaded: dict) -> str:
    return hashlib.sha256(json.dumps(uploaded, sort_keys=True).encode("utf-8")).hexdigest()


def note_conflict(session, tally, owner_id, vehicle, kind, subject_id, stored, uploaded, unit, actionable, line):
    key = uploaded_key(uploaded)
    existing = session.scalars(
        select(RowConflict).where(
            RowConflict.owner_id == owner_id,
            RowConflict.kind == kind,
            RowConflict.subject_id == subject_id,
            RowConflict.uploaded_key == key,
        )
    ).first()
    item = {
        "line": line,
        "kind": kind,
        "registration": vehicle.registration,
        "stored": stored,
        "uploaded": uploaded,
        "already": None,
    }
    if existing is not None and existing.state != "superseded":
        item["state"] = existing.state
        item["already"] = (
            "already listed"
            if existing.state == "open"
            else f"already decided on {existing.decided_at.date().isoformat()}"
        )
        tally.conflict_items.append(item)
        return
    for other in session.scalars(
        select(RowConflict).where(
            RowConflict.owner_id == owner_id,
            RowConflict.kind == kind,
            RowConflict.subject_id == subject_id,
            RowConflict.state == "open",
        )
    ):
        other.state = "superseded"
    if existing is not None:
        existing.state = "open"
        existing.row_number = line
        record = existing
    else:
        record = RowConflict(
            owner_id=owner_id,
            vehicle_id=vehicle.id,
            kind=kind,
            subject_id=subject_id,
            upload_id=None,
            row_number=line,
            stored=stored,
            uploaded=uploaded,
            unit=unit,
            uploaded_key=key,
            actionable=actionable,
            state="open",
            created_at=now_ist(),
        )
        session.add(record)
    session.flush()
    tally.conflict_records.append(record)
    item["state"] = "open"
    tally.conflict_items.append(item)


def conflict_message(tally) -> str | None:
    if not tally.conflict_items:
        return None
    lines = ", ".join(str(i["line"]) for i in tally.conflict_items[:5])
    return (
        f"{len(tally.conflict_items)} rows differ from stored figures; the stored figures were kept. "
        f"They are listed under Checks for your decision. First lines: {lines}."
    )


def _subject(session, conflict):
    model = {"reading": OdometerReading, "trip": GpsTrip, "fill": EnergyEvent}[conflict.kind]
    return session.get(model, conflict.subject_id)


def _when(conflict, subject):
    if conflict.kind == "reading":
        return subject.recorded_at
    if conflict.kind == "trip":
        return subject.started_at
    return subject.occurred_at


def _days(conflict, subject):
    if conflict.kind == "reading":
        day = subject.recorded_at.date()
        return [day, day + timedelta(days=1)]
    if conflict.kind == "trip":
        return sorted({subject.started_at.date(), subject.ended_at.date()})
    return [subject.occurred_at.date()]


def _unit_side(values: dict, quantity, unit) -> str:
    rest = {k: v for k, v in values.items() if k not in ("quantity", "unit")}
    head = f"{plain(values.get('quantity', quantity))} {values['unit']}"
    return head if not rest else f"{head}, {phrase(rest, unit)}"


def _text(conflict, subject, uploaded_on, registration):
    when = _when(conflict, subject).isoformat()
    unit = conflict.unit
    labelled = len(conflict.uploaded) > 1
    if conflict.kind == "fill" and "unit" in conflict.uploaded:
        text = (
            f"{registration}: the file of {uploaded_on} has "
            f"{_unit_side(conflict.uploaded, subject.quantity, conflict.uploaded['unit'])} for {when}; "
            f"the stored figure is {_unit_side(conflict.stored, subject.quantity, conflict.stored['unit'])}."
        )
    else:
        text = (
            f"{registration}: the file of {uploaded_on} has {phrase(conflict.uploaded, unit)} for {when}; "
            f"the stored {'figures are' if labelled else 'figure is'} {phrase(conflict.stored, unit, labelled)}."
        )
    on = conflict.decided_at.date().isoformat() if conflict.decided_at else None
    if conflict.state == "open":
        text += " The stored figure is still used."
        if conflict.kind == "fill" and conflict.actionable:
            text += " Use the uploaded figure to correct the stored fill, or Keep the stored figure."
    elif conflict.state == "kept":
        text += f" You kept the stored figure on {on}."
    elif conflict.state == "used":
        text += f" You used the uploaded figure on {on}; the stored row is unchanged."
    elif conflict.state == "reversed":
        text += f" You used the uploaded figure and then reversed it on {on}; the stored figure is used."
    if not conflict.actionable and conflict.state in ("open", "kept"):
        text += " This figure cannot be changed from the page; the stored row stays."
    return text


def block(session: Session, owner, vehicles: list) -> dict:
    registrations = {v.id: v.registration for v in vehicles}
    open_rows = list(
        session.scalars(
            select(RowConflict)
            .where(RowConflict.owner_id == owner.id, RowConflict.state == "open")
            .order_by(RowConflict.created_at, RowConflict.id)
        )
    )
    decided = list(
        session.scalars(
            select(RowConflict)
            .where(RowConflict.owner_id == owner.id, RowConflict.state.in_(DECIDED_STATES))
            .order_by(RowConflict.decided_at.desc(), RowConflict.id.desc())
            .limit(LISTED_LIMIT)
        )
    )
    uploads = {
        u.id: u.uploaded_at.date().isoformat()
        for u in session.scalars(select(Upload).where(Upload.owner_id == owner.id))
    }
    items = []
    for conflict in open_rows + decided:
        subject = _subject(session, conflict)
        registration = registrations.get(conflict.vehicle_id, "")
        uploaded_on = uploads.get(conflict.upload_id, conflict.created_at.date().isoformat())
        items.append(
            {
                "id": conflict.id,
                "vehicle_id": conflict.vehicle_id,
                "registration": registration,
                "kind": conflict.kind,
                "when": _when(conflict, subject).isoformat(),
                "stored": conflict.stored,
                "uploaded": conflict.uploaded,
                "unit": conflict.unit,
                "actionable": conflict.actionable,
                "state": conflict.state,
                "note": conflict.note,
                "decided_at": conflict.decided_at.isoformat() if conflict.decided_at else None,
                "upload_id": conflict.upload_id,
                "line": conflict.row_number,
                "waiting_days": None,
                "keeps": None,
                "text": _text(conflict, subject, uploaded_on, registration),
            }
        )
    return {"items": items, "text": " ".join(i["text"] for i in items if i["state"] == "open")}


def car_lines(rows: list) -> dict:
    lines = {}
    by_car = {}
    for row in rows:
        if row["state"] == "open":
            by_car.setdefault(row["vehicle_id"], []).append(row)
    for vehicle_id, mine in by_car.items():
        ages = [r["waiting_days"] for r in mine if r["waiting_days"] is not None]
        oldest = max(ages) if ages else 0
        days = f"{oldest} day" if oldest == 1 else f"{oldest} days"
        if len(mine) == 1:
            lines[vehicle_id] = (
                f"1 uploaded figure differs from the stored figure and is not used (oldest {days})"
            )
        else:
            lines[vehicle_id] = (
                f"{len(mine)} uploaded figures differ from stored figures and are not used (oldest {days})"
            )
    return lines


def _get(session, owner, conflict_id):
    conflict = session.scalars(
        select(RowConflict).where(RowConflict.id == conflict_id, RowConflict.owner_id == owner.id)
    ).first()
    if conflict is None:
        raise HTTPException(status_code=404, detail="row conflict not found")
    return conflict


def _upsert(session, model, owner_id, conflict, key, column):
    row = session.scalars(select(model).where(column == key)).first()
    if row is None:
        row = model(owner_id=owner_id, vehicle_id=conflict.vehicle_id)
        session.add(row)
    return row


def _write_reviews(session, owner_id, conflict, subject, figures, status, note, now):
    if conflict.kind == "reading":
        row = _upsert(session, OdometerReadingReview, owner_id, conflict, subject.id, OdometerReadingReview.odometer_reading_id)
        row.odometer_reading_id = subject.id
        row.status = status
        row.corrected_km = figures["reading_km"] if status == "corrected" else None
        row.note = note
        row.decided_at = now
    elif conflict.kind == "trip":
        row = _upsert(session, TripFigureReview, owner_id, conflict, subject.id, TripFigureReview.gps_trip_id)
        row.gps_trip_id = subject.id
        row.status = status
        row.corrected_km = figures["distance_km"] if status == "corrected" else None
        row.note = note
        row.decided_at = now
    else:
        if "quantity" in figures:
            row = _upsert(session, EnergyEventReview, owner_id, conflict, subject.id, EnergyEventReview.energy_event_id)
            row.energy_event_id = subject.id
            row.status = status
            row.corrected_quantity = figures["quantity"] if status == "corrected" else None
            row.note = note
            row.decided_at = now
        if "is_full" in figures:
            row = _upsert(session, EnergyEventFullReview, owner_id, conflict, subject.id, EnergyEventFullReview.energy_event_id)
            row.energy_event_id = subject.id
            row.is_full = figures["is_full"]
            row.note = note
            row.decided_at = now
        named = [name for name in FIELD_REVIEWED if name in figures]
        if named:
            row = _upsert(session, EnergyEventFieldReview, owner_id, conflict, subject.id, EnergyEventFieldReview.energy_event_id)
            row.energy_event_id = subject.id
            for name in named:
                setattr(row, name, figures[name])
            row.fields = sorted(set(row.fields or []) | set(named))
            row.note = note
            row.decided_at = now
        if "odometer_km" in figures:
            row = _upsert(session, EnergyEventOdometerReview, owner_id, conflict, subject.id, EnergyEventOdometerReview.energy_event_id)
            row.energy_event_id = subject.id
            row.status = status
            row.corrected_km = figures["odometer_km"] if status == "corrected" else None
            row.note = note
            row.decided_at = now
    session.flush()


def _held(session, conflict, subject, before: dict | None):
    if conflict.kind == "fill":
        return bool(before["fill_held"]) if before is not None else False
    if conflict.kind == "reading":
        result = session.scalars(
            select(OdometerReadingResult).where(OdometerReadingResult.odometer_reading_id == subject.id)
        ).first()
        return result is not None and result.state == "held"
    result = session.scalars(select(TripResult).where(TripResult.gps_trip_id == subject.id)).first()
    return result is not None and result.state == "undecided"


def _moved(stored, uploaded):
    for name in uploaded:
        a, b = stored.get(name), uploaded[name]
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
            return abs(b - a)
    return None


def _decide(session, owner, conflict, choice, note, figures, status, head, source, target):
    now = now_ist()
    subject = _subject(session, conflict)
    days = _days(conflict, subject)
    event_id = subject.id if conflict.kind == "fill" else None
    try:
        before = corrections.snapshot(session, conflict.vehicle_id, days, event_id)
        held_before = _held(session, conflict, subject, before)
        _write_reviews(session, owner.id, conflict, subject, figures, status, note, now)
        rebuild(session, owner.id, {conflict.vehicle_id}, None, now, "data_changed", commit=False)
        after = corrections.snapshot(session, conflict.vehicle_id, days, event_id)
        held_after = _held(session, conflict, subject, after)
        effect = corrections.build_effect(
            head,
            source,
            target,
            conflict.unit,
            _moved(source, target),
            held_before,
            held_after,
            before,
            after,
            corrections.withdrawn_now(session, conflict.vehicle_id, now),
            {"conflict_id": conflict.id, "kind": conflict.kind, "stored": conflict.stored, "uploaded_figure": conflict.uploaded},
        )
        leaves = effect.pop("leaves_evidence_out")
        entry = decisions.record(
            session,
            owner.id,
            conflict.vehicle_id,
            "row_conflict_decided",
            ("row_conflict", conflict.id, _when(conflict, subject).date()),
            choice,
            note,
            effect,
            leaves,
            now,
        )
        conflict.state = "used" if choice == "used" else "reversed"
        conflict.note = note
        conflict.decided_at = now
        conflict.decision_id = entry.id
        session.commit()
    except HTTPException:
        session.rollback()
        raise
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the decision could not be applied; nothing was changed")
    return conflict


def _clean(note, required):
    return corrections.clean_note(note, required)


def keep(session, owner, conflict_id, note):
    conflict = _get(session, owner, conflict_id)
    if conflict.state != "open":
        raise HTTPException(status_code=409, detail="this conflict is not open")
    note = _clean(note, False)
    now = now_ist()
    subject = _subject(session, conflict)
    try:
        entry = decisions.record(
            session,
            owner.id,
            conflict.vehicle_id,
            "row_conflict_decided",
            ("row_conflict", conflict.id, _when(conflict, subject).date()),
            "kept",
            note,
            {
                "conflict_id": conflict.id,
                "kind": conflict.kind,
                "stored": conflict.stored,
                "uploaded_figure": conflict.uploaded,
                "unit": conflict.unit,
                "change": "no change",
                "text": (
                    f"Kept the stored figure ({phrase(conflict.stored, conflict.unit)}) and did not use the "
                    f"uploaded figure ({phrase(conflict.uploaded, conflict.unit)}): no change"
                ),
            },
            False,
            now,
        )
        conflict.state = "kept"
        conflict.note = note
        conflict.decided_at = now
        conflict.decision_id = entry.id
        session.flush()
        sync_hold_marks(session, owner.id, now.date())
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the decision could not be applied; nothing was changed")
    return conflict


def use(session, owner, conflict_id, note):
    conflict = _get(session, owner, conflict_id)
    if conflict.state != "open":
        raise HTTPException(status_code=409, detail="this conflict is not open")
    if not conflict.actionable:
        raise HTTPException(
            status_code=409, detail="this figure cannot be changed from the page; the stored row stays"
        )
    note = _clean(note, True)
    subject = _subject(session, conflict)
    if conflict.kind == "trip":
        left_out = session.scalars(
            select(TripReview).where(TripReview.gps_trip_id == subject.id, TripReview.status == "excluded")
        ).first()
    elif conflict.kind == "fill":
        left_out = session.scalars(
            select(EnergyEventReview).where(
                EnergyEventReview.energy_event_id == subject.id, EnergyEventReview.status == "excluded"
            )
        ).first()
    else:
        left_out = None
    if left_out is not None:
        raise HTTPException(status_code=409, detail="reverse the earlier decision first")
    head = (
        f"Used the uploaded figure ({phrase(conflict.uploaded, conflict.unit)}) instead of the stored "
        f"figure ({phrase(conflict.stored, conflict.unit)}) for {_when(conflict, subject).isoformat()}"
    )
    if conflict.kind == "fill" and set(conflict.uploaded) == {"amount"}:
        head += "; amount is not read by any rule"
    return _decide(
        session, owner, conflict, "used", note, conflict.uploaded, "corrected", head, conflict.stored, conflict.uploaded
    )


def reverse(session, owner, conflict_id, note):
    conflict = _get(session, owner, conflict_id)
    if conflict.state != "used":
        raise HTTPException(status_code=409, detail="only a conflict that was used can be reversed")
    note = _clean(note, True)
    subject = _subject(session, conflict)
    head = (
        f"Reversed the use of the uploaded figure ({phrase(conflict.uploaded, conflict.unit)}): the stored "
        f"figure ({phrase(conflict.stored, conflict.unit)}) is used again for {_when(conflict, subject).isoformat()}"
    )
    figures = {k: v for k, v in conflict.stored.items()}
    return _decide(
        session, owner, conflict, "reversed", note, figures, "confirmed", head, conflict.uploaded, conflict.stored
    )
