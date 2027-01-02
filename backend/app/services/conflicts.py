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
from app.services.action_refusals import failed, item, item_words, not_found, refuse
from app.services.holds import sync_hold_marks
from app.services.rebuild import rebuild
from app.timeutil import now_ist

LISTED_LIMIT = 20
GROUP_MINIMUM = 3
BATCH_LIMIT = 200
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
                "batch_id": conflict.batch_id,
                "waiting_days": None,
                "keeps": None,
                "text": _text(conflict, subject, uploaded_on, registration),
            }
        )
    groups = _groups(items, uploads)
    used = {}
    for batch_id in session.scalars(
        select(RowConflict.batch_id).where(
            RowConflict.owner_id == owner.id, RowConflict.state == "used", RowConflict.batch_id.is_not(None)
        )
    ):
        used[batch_id] = used.get(batch_id, 0) + 1
    batches = [{"batch_id": b, "count": n} for b, n in sorted(used.items(), reverse=True) if n > 1]
    return {
        "items": items,
        "groups": groups,
        "batches": batches,
        "text": " ".join(i["text"] for i in items if i["state"] == "open"),
    }


def group_key(item: dict) -> tuple:
    return (item["kind"], tuple(sorted(item["uploaded"])), item["upload_id"], item["unit"])


def _groups(items: list, uploads: dict) -> list:
    found = {}
    for item in items:
        if item["state"] != "open":
            continue
        found.setdefault(group_key(item), []).append(item)
    groups = []
    for (kind, fields, upload_id, unit), rows in found.items():
        if len(rows) < GROUP_MINIMUM:
            continue
        days = sorted(r["when"][:10] for r in rows)
        cars = {r["vehicle_id"] for r in rows}
        registrations = sorted({r["registration"] for r in rows})[:10]
        on = uploads.get(upload_id)
        groups.append(
            {
                "kind": kind,
                "fields": list(fields),
                "upload_id": upload_id,
                "vehicle_id": next(iter(cars)) if len(cars) == 1 else None,
                "unit": unit,
                "count": len(rows),
                "actionable": all(r["actionable"] for r in rows),
                "first_day": days[0],
                "last_day": days[-1],
                "registrations": registrations,
                "text": (
                    f"{len(rows)} {kind}s from the file of {on} differ from stored figures in "
                    f"{', '.join(fields)}; {days[0]} to {days[-1]}."
                ),
            }
        )
    return sorted(groups, key=lambda g: (-g["count"], g["kind"], g["upload_id"] or 0))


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
        not_found()
    return conflict


def _decided_words(conflict):
    state = {"kept": "kept as stored", "used": "used", "reversed": "reversed"}.get(conflict.state, conflict.state)
    if conflict.decided_at is None:
        return state
    return f"{state} on {conflict.decided_at.date().isoformat()}"


def _already(session, conflict):
    said = _decided_words(conflict)
    refuse(
        409,
        f"{item_words(session, 'conflict', conflict)} was already {said}; nothing was changed; reload.",
        [item(session, "conflict", conflict, said)],
        reload=True,
    )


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


def _prepare(session, conflict):
    subject = _subject(session, conflict)
    days = _days(conflict, subject)
    event_id = subject.id if conflict.kind == "fill" else None
    before = corrections.snapshot(session, conflict.vehicle_id, days, event_id)
    return {
        "subject": subject,
        "days": days,
        "event_id": event_id,
        "before": before,
        "held_before": _held(session, conflict, subject, before),
    }


def _finish(session, owner, conflict, prep, choice, note, head, source, target, now, extra=None):
    after = corrections.snapshot(session, conflict.vehicle_id, prep["days"], prep["event_id"])
    held_after = _held(session, conflict, prep["subject"], after)
    effect = corrections.build_effect(
        head,
        source,
        target,
        conflict.unit,
        _moved(source, target),
        prep["held_before"],
        held_after,
        prep["before"],
        after,
        corrections.withdrawn_now(session, conflict.vehicle_id, now),
        {
            "conflict_id": conflict.id,
            "kind": conflict.kind,
            "stored": conflict.stored,
            "uploaded_figure": conflict.uploaded,
            **(extra or {}),
        },
    )
    leaves = effect.pop("leaves_evidence_out")
    entry = decisions.record(
        session,
        owner.id,
        conflict.vehicle_id,
        "row_conflict_decided",
        ("row_conflict", conflict.id, _when(conflict, prep["subject"]).date()),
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
    return entry


def _decide(session, owner, conflict, choice, note, figures, status, head, source, target):
    now = now_ist()
    try:
        prep = _prepare(session, conflict)
        _write_reviews(session, owner.id, conflict, prep["subject"], figures, status, note, now)
        rebuild(session, owner.id, {conflict.vehicle_id}, None, now, "data_changed", commit=False)
        _finish(session, owner, conflict, prep, choice, note, head, source, target, now)
        session.commit()
    except HTTPException:
        session.rollback()
        raise
    except Exception:
        session.rollback()
        failed("The decision could not be applied; nothing was changed.")
    return conflict


def _clean(note, required):
    return corrections.clean_note(note, required)


def _keep_one(session, owner, conflict, note, now, together=None):
    subject = _subject(session, conflict)
    text = (
        f"Kept the stored figure ({phrase(conflict.stored, conflict.unit)}) and did not use the "
        f"uploaded figure ({phrase(conflict.uploaded, conflict.unit)}): no change"
    )
    if together:
        text += f" (decided together with {together} others)"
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
            "text": text,
        },
        False,
        now,
    )
    conflict.state = "kept"
    conflict.note = note
    conflict.decided_at = now
    conflict.decision_id = entry.id
    return entry


def keep(session, owner, conflict_id, note):
    conflict = _get(session, owner, conflict_id)
    if conflict.state != "open":
        _already(session, conflict)
    note = _clean(note, False)
    now = now_ist()
    try:
        _keep_one(session, owner, conflict, note, now)
        session.flush()
        sync_hold_marks(session, owner.id, now.date())
        session.commit()
    except Exception:
        session.rollback()
        failed("The decision could not be applied; nothing was changed.")
    return conflict


def _left_out(session, conflict, subject) -> bool:
    if conflict.kind == "trip":
        return (
            session.scalars(
                select(TripReview).where(TripReview.gps_trip_id == subject.id, TripReview.status == "excluded")
            ).first()
            is not None
        )
    if conflict.kind == "fill":
        return (
            session.scalars(
                select(EnergyEventReview).where(
                    EnergyEventReview.energy_event_id == subject.id, EnergyEventReview.status == "excluded"
                )
            ).first()
            is not None
        )
    return False


def _use_head(conflict, subject) -> str:
    head = (
        f"Used the uploaded figure ({phrase(conflict.uploaded, conflict.unit)}) instead of the stored "
        f"figure ({phrase(conflict.stored, conflict.unit)}) for {_when(conflict, subject).isoformat()}"
    )
    if conflict.kind == "fill" and set(conflict.uploaded) == {"amount"}:
        head += "; amount is not read by any rule"
    return head


def _reverse_head(conflict, subject) -> str:
    return (
        f"Reversed the use of the uploaded figure ({phrase(conflict.uploaded, conflict.unit)}): the stored "
        f"figure ({phrase(conflict.stored, conflict.unit)}) is used again for {_when(conflict, subject).isoformat()}"
    )


def use(session, owner, conflict_id, note):
    conflict = _get(session, owner, conflict_id)
    if conflict.state != "open":
        _already(session, conflict)
    if not conflict.actionable:
        why = "this figure cannot be changed from the page"
        refuse(
            409,
            f"{item_words(session, 'conflict', conflict)} cannot be changed from the page; the stored row stays. "
            "Nothing was changed.",
            [item(session, "conflict", conflict, why)],
        )
    note = _clean(note, True)
    subject = _subject(session, conflict)
    if _left_out(session, conflict, subject):
        why = "it was left out earlier; reverse that decision first"
        refuse(
            409,
            f"{item_words(session, 'conflict', conflict)} was left out earlier; reverse that decision first. "
            "Nothing was changed.",
            [item(session, "conflict", conflict, why)],
        )
    return _decide(
        session,
        owner,
        conflict,
        "used",
        note,
        conflict.uploaded,
        "corrected",
        _use_head(conflict, subject),
        conflict.stored,
        conflict.uploaded,
    )


def reverse(session, owner, conflict_id, note):
    conflict = _get(session, owner, conflict_id)
    if conflict.state != "used":
        said = _decided_words(conflict) if conflict.state != "open" else "not decided yet"
        refuse(
            409,
            f"{item_words(session, 'conflict', conflict)} was not used ({said}), so there is nothing to reverse; "
            "nothing was changed; reload.",
            [item(session, "conflict", conflict, said)],
            reload=True,
        )
    note = _clean(note, True)
    subject = _subject(session, conflict)
    figures = {k: v for k, v in conflict.stored.items()}
    return _decide(
        session,
        owner,
        conflict,
        "reversed",
        note,
        figures,
        "confirmed",
        _reverse_head(conflict, subject),
        conflict.uploaded,
        conflict.stored,
    )


def _members(session, owner, body) -> list:
    query = select(RowConflict).where(
        RowConflict.owner_id == owner.id,
        RowConflict.state == "open",
        RowConflict.kind == body.kind,
        RowConflict.upload_id == body.upload_id,
    )
    if body.vehicle_id is not None:
        query = query.where(RowConflict.vehicle_id == body.vehicle_id)
    rows = [c for c in session.scalars(query.order_by(RowConflict.id)) if sorted(c.uploaded) == sorted(body.fields)]
    if body.kind == "fill" or body.unit is not None:
        rows = [c for c in rows if c.unit == body.unit]
    return rows


def _checked_group(session, owner, body) -> list:
    if body.kind == "fill" and body.unit is None:
        refuse(422, "A unit is required for fills; nothing was changed.")
    rows = _members(session, owner, body)
    if len(rows) > BATCH_LIMIT:
        refuse(
            422,
            f"A group holds at most {BATCH_LIMIT} conflicts and this one holds {len(rows)}; "
            "decide the rest in a second group. Nothing was changed.",
        )
    if len(rows) != body.expected:
        refuse(
            409,
            f"{len(rows)} conflicts now, you saw {body.expected}; reload the page. Nothing was changed.",
            reload=True,
        )
    return rows


def _label_batch(entries, conflicts):
    batch_id = entries[0].id
    for conflict, entry in zip(conflicts, entries):
        conflict.batch_id = batch_id
        entry.effect = {**entry.effect, "batch": {"id": batch_id, "size": len(entries)}}
    return batch_id


def _failed(session):
    session.rollback()
    failed("The decision could not be applied; nothing was changed.")


def bulk_keep(session, owner, body):
    rows = _checked_group(session, owner, body)
    note = _clean(body.note, False)
    now = now_ist()
    try:
        entries = [
            _keep_one(session, owner, c, note, now, len(rows) - 1 if len(rows) > 1 else None) for c in rows
        ]
        session.flush()
        batch_id = _label_batch(entries, rows)
        sync_hold_marks(session, owner.id, now.date())
        session.commit()
    except Exception:
        _failed(session)
    return {"batch_id": batch_id, "decided": len(rows), "ids": [c.id for c in rows]}


def _blockers(session, rows, subjects, leave):
    found = []
    for c in rows:
        if c.id in leave:
            continue
        if not c.actionable:
            found.append((c, "this figure cannot be changed from the page"))
        elif _left_out(session, c, subjects[c.id]):
            found.append((c, "it was left out earlier; reverse that decision first"))
    return found


def bulk_use(session, owner, body):
    rows = _checked_group(session, owner, body)
    note = _clean(body.note, True)
    subjects = {c.id: _subject(session, c) for c in rows}
    leave = set(body.leave_out)
    if leave - {c.id for c in rows}:
        refuse(
            422,
            "Some of the conflicts you left out are not in this group; reload the page. Nothing was changed.",
            reload=True,
        )
    blocked = _blockers(session, rows, subjects, leave)
    if blocked:
        lines = "; ".join(f"{item_words(session, 'conflict', c)}: {why}" for c, why in blocked)
        refuse(
            409,
            f"{len(blocked)} of the {len(rows)} cannot be used: {lines}. Nothing was changed. "
            f"You can decide the other {len(rows) - len(blocked)} now.",
            [item(session, "conflict", c, why) for c, why in blocked],
            others=len(rows) - len(blocked),
        )
    deciding = [c for c in rows if c.id not in leave]
    if not deciding:
        refuse(422, "Every conflict of the group was left out, so nothing was decided. Nothing was changed.")
    together = f"decided together with {len(deciding) - 1} others"
    if leave:
        together += f"; {len(leave)} left undecided"
    now = now_ist()
    try:
        preps = {c.id: _prepare(session, c) for c in deciding}
        for c in deciding:
            _write_reviews(session, owner.id, c, preps[c.id]["subject"], c.uploaded, "corrected", note, now)
        rebuild(session, owner.id, {c.vehicle_id for c in deciding}, None, now, "data_changed", commit=False)
        entries = [
            _finish(
                session,
                owner,
                c,
                preps[c.id],
                "used",
                note,
                _use_head(c, subjects[c.id]) + f" ({together})",
                c.stored,
                c.uploaded,
                now,
            )
            for c in deciding
        ]
        session.flush()
        batch_id = _label_batch(entries, deciding)
        session.commit()
    except HTTPException:
        session.rollback()
        raise
    except Exception:
        _failed(session)
    return {
        "batch_id": batch_id,
        "decided": len(deciding),
        "ids": [c.id for c in deciding],
        "left_undecided": sorted(leave),
    }


def bulk_reverse(session, owner, body):
    batch = list(
        session.scalars(
            select(RowConflict)
            .where(RowConflict.owner_id == owner.id, RowConflict.batch_id == body.batch_id)
            .order_by(RowConflict.id)
        )
    )
    if not batch:
        not_found()
    rows = [c for c in batch if c.state == "used"]
    skipped = [{"id": c.id, "state": c.state} for c in batch if c.state != "used"]
    if len(rows) > BATCH_LIMIT:
        refuse(
            422,
            f"A batch holds at most {BATCH_LIMIT} conflicts and this one holds {len(rows)}; "
            "decide the rest in a second group. Nothing was changed.",
        )
    if len(rows) != body.expected:
        refuse(
            409,
            f"{len(rows)} used conflicts in that batch now, you saw {body.expected}; reload the page. "
            "Nothing was changed.",
            reload=True,
        )
    note = _clean(body.note, True)
    now = now_ist()
    try:
        subjects = {c.id: _subject(session, c) for c in rows}
        preps = {c.id: _prepare(session, c) for c in rows}
        for c in rows:
            _write_reviews(session, owner.id, c, subjects[c.id], dict(c.stored), "confirmed", note, now)
        rebuild(session, owner.id, {c.vehicle_id for c in rows}, None, now, "data_changed", commit=False)
        for c in rows:
            _finish(
                session,
                owner,
                c,
                preps[c.id],
                "reversed",
                note,
                _reverse_head(c, subjects[c.id]) + f" (decided together with {len(rows) - 1} others)",
                c.uploaded,
                c.stored,
                now,
                {"batch": {"id": body.batch_id, "size": len(rows)}},
            )
        session.commit()
    except HTTPException:
        session.rollback()
        raise
    except Exception:
        _failed(session)
    return {"batch_id": body.batch_id, "reversed": len(rows), "ids": [c.id for c in rows], "skipped": skipped}
