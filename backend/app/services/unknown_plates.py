from datetime import date

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.action_refusals import failed, item, item_words, not_found, refuse
from app.config import load_settings
from app.ingest.parsers import ParseContext, Rejection, parse_row
from app.models import UnknownPlate, UploadRejection, Vehicle
from app.registration import registration_key
from app.services import decisions
from app.services.holds import sync_hold_marks
from app.services.rejections import plain
from app.timeutil import now_ist

DECIDED_LIMIT = 20


def waiting(plate) -> bool:
    return plate.state == "open" or (plate.state == "ignored" and plate.reopened)


def _quantity(rows) -> dict:
    found = {}
    for row in rows:
        if row.quantity is not None:
            unit = row.unit or "unit not stated"
            found[unit] = found.get(unit, 0) + row.quantity
    return {unit: round(total, 2) for unit, total in found.items()}


def _quantity_text(rows) -> str:
    quantity = _quantity(rows)
    parts = [f"{plain(total)} {unit}" for unit, total in quantity.items()]
    missing = sum(1 for r in rows if r.quantity is None)
    if missing:
        parts.append("quantity not read" if not parts else f"{missing} not read")
    return " and ".join(parts)


def _days(rows):
    days = sorted(r.occurred_on for r in rows if r.occurred_on is not None)
    return (days[0].isoformat(), days[-1].isoformat()) if days else (None, None)


def _text(plate, rows, since) -> str:
    on = plate.decided_at.date().isoformat() if plate.decided_at else None
    first, last = _days(rows)
    span = f", {first} to {last}" if first else ""
    figures = _quantity_text(rows)
    if plate.state == "added":
        text = f"Added as a car on {on}."
        if rows:
            text += (
                f" {len(rows)} rows, {figures}{span}, were not loaded; upload the same file again "
                "and they will be, and the record clears."
            )
        return text
    if plate.state == "ignored" and not plate.reopened:
        return f"You marked this not ours on {on}: {len(rows)} fills, {figures} on {plate.plate}, left unloaded."
    if plate.state == "ignored":
        return (
            f"You marked this not ours on {on}; {len(since)} more rows, {_quantity_text(since)}, have come since."
        )
    return (
        f"Fills on {plate.plate}, which is not a car in your fleet: {len(rows)} rows, {figures}{span}. "
        "They were not loaded. Add it as a car or say it is not yours."
    )


def block(session: Session, owner) -> dict:
    plates = list(
        session.scalars(select(UnknownPlate).where(UnknownPlate.owner_id == owner.id).order_by(UnknownPlate.id))
    )
    open_rows = {}
    for row in session.scalars(
        select(UploadRejection)
        .where(
            UploadRejection.owner_id == owner.id,
            UploadRejection.state == "open",
            UploadRejection.unknown_plate_id.is_not(None),
        )
        .order_by(UploadRejection.id)
    ):
        open_rows.setdefault(row.unknown_plate_id, []).append(row)
    known = {}
    for row in session.scalars(
        select(UploadRejection).where(
            UploadRejection.owner_id == owner.id, UploadRejection.unknown_plate_id.is_not(None)
        )
    ):
        plate = next((p for p in plates if p.id == row.unknown_plate_id), None)
        if plate is not None and plate.decided_at is not None and row.created_at <= plate.decided_at:
            known.setdefault(plate.id, set()).add(row.row_key)
    waiting_plates = [p for p in plates if waiting(p)]
    decided = sorted(
        (p for p in plates if not waiting(p)), key=lambda p: (p.decided_at or p.last_seen_at, p.id), reverse=True
    )[:DECIDED_LIMIT]
    items = []
    for plate in sorted(waiting_plates, key=lambda p: (p.first_seen_at, p.id)) + decided:
        rows = open_rows.get(plate.id, [])
        since = [
            r
            for r in rows
            if plate.decided_at is not None
            and r.created_at > plate.decided_at
            and r.row_key not in known.get(plate.id, ())
        ]
        first, last = _days(rows)
        items.append(
            {
                "id": plate.id,
                "plate": plate.plate,
                "state": plate.state,
                "reopened": plate.reopened,
                "vehicle_id": plate.vehicle_id,
                "rows": len(rows),
                "quantity": _quantity(rows),
                "first_day": first,
                "last_day": last,
                "upload_ids": sorted({r.upload_id for r in rows}),
                "waiting_days": None,
                "text": _text(plate, rows, since),
            }
        )
    return {"items": items, "text": " ".join(i["text"] for i in items if i["state"] == "open" or i["reopened"])}


def _get(session: Session, owner, plate_id: int) -> UnknownPlate:
    plate = session.get(UnknownPlate, plate_id)
    if plate is None or plate.owner_id != owner.id:
        not_found()
    return plate


def _open_rows(session: Session, plate) -> list:
    return list(
        session.scalars(
            select(UploadRejection).where(
                UploadRejection.unknown_plate_id == plate.id, UploadRejection.state == "open"
            )
        )
    )


def _item_date(rows):
    first, _ = _days(rows)
    return None if first is None else date.fromisoformat(first)


def _finish(session, owner, plate, entry, now):
    plate.decision_id = entry.id
    session.flush()
    sync_hold_marks(session, owner.id, now.date())
    session.commit()


def _fail(session):
    session.rollback()
    failed("The decision could not be applied; nothing was changed.")


def add_car(session: Session, owner, plate_id: int, body: dict):
    plate = _get(session, owner, plate_id)
    if plate.state == "added":
        refuse(
            409,
            f"{item_words(session, 'plate', plate)} was already added as a car; nothing was changed; reload.",
            [item(session, "plate", plate, "already added as a car")],
            reload=True,
        )
    row = {"registration": plate.plate, **{k: ("" if v is None else str(v)) for k, v in body.items()}}
    parsed = parse_row("vehicles", row, ParseContext())
    if isinstance(parsed, Rejection):
        raise HTTPException(status_code=422, detail=parsed.reason)
    settings = load_settings(session, owner.id)
    limit = int(settings.max_vehicles)
    vehicles = list(session.scalars(select(Vehicle).where(Vehicle.owner_id == owner.id)))
    if sum(1 for v in vehicles if v.retired_on is None) >= limit:
        raise HTTPException(status_code=409, detail=f"fleet limit of {limit} cars reached")
    key = registration_key(parsed["registration"])
    if any(v.registration_key == key or v.registration == parsed["registration"] for v in vehicles):
        raise HTTPException(status_code=409, detail=f"{parsed['registration']} is already a car of this fleet")
    rows = _open_rows(session, plate)
    now = now_ist()
    try:
        vehicle = Vehicle(owner_id=owner.id, registration_key=key, **parsed)
        session.add(vehicle)
        session.flush()
        plate.state = "added"
        plate.reopened = False
        plate.vehicle_id = vehicle.id
        plate.decided_at = now
        plate.note = None
        entry = decisions.record(
            session,
            owner.id,
            vehicle.id,
            "unknown_plate_decided",
            ("unknown_plate", plate.id, _item_date(rows)),
            "added",
            None,
            {
                "plate": plate.plate,
                "rows": len(rows),
                "quantity": _quantity(rows),
                "vehicle_id": vehicle.id,
                "text": (
                    f"Added {plate.plate} as a car ({parsed['model']}, {parsed['energy_type']}). The rows were "
                    "not loaded; upload the same file again and they will be, and the record clears."
                ),
            },
            False,
            now,
        )
        _finish(session, owner, plate, entry, now)
    except HTTPException:
        raise
    except Exception:
        _fail(session)
    return plate


def ignore(session: Session, owner, plate_id: int, note: str):
    plate = _get(session, owner, plate_id)
    if not waiting(plate):
        refuse(
            409,
            f"{item_words(session, 'plate', plate)} is not waiting for a decision ({plate.state}); "
            "nothing was changed; reload.",
            [item(session, "plate", plate, f"it is {plate.state}")],
            reload=True,
        )
    rows = _open_rows(session, plate)
    now = now_ist()
    try:
        plate.state = "ignored"
        plate.reopened = False
        plate.note = note
        plate.decided_at = now
        figures = _quantity_text(rows)
        entry = decisions.record(
            session,
            owner.id,
            None,
            "unknown_plate_decided",
            ("unknown_plate", plate.id, _item_date(rows)),
            "ignored",
            note,
            {
                "plate": plate.plate,
                "rows": len(rows),
                "quantity": _quantity(rows),
                "text": f"{len(rows)} fills, {figures} on {plate.plate}, not in the fleet, left unloaded",
            },
            True,
            now,
        )
        _finish(session, owner, plate, entry, now)
    except Exception:
        _fail(session)
    return plate


def reverse(session: Session, owner, plate_id: int, note: str):
    plate = _get(session, owner, plate_id)
    if plate.state != "ignored":
        refuse(
            409,
            f"{item_words(session, 'plate', plate)} is not marked as not ours ({plate.state}); "
            "nothing was changed; reload.",
            [item(session, "plate", plate, f"it is {plate.state}")],
            reload=True,
        )
    rows = _open_rows(session, plate)
    now = now_ist()
    try:
        plate.state = "open"
        plate.reopened = False
        plate.note = note
        plate.decided_at = now
        entry = decisions.record(
            session,
            owner.id,
            None,
            "unknown_plate_decided",
            ("unknown_plate", plate.id, _item_date(rows)),
            "reversed",
            note,
            {
                "plate": plate.plate,
                "rows": len(rows),
                "quantity": _quantity(rows),
                "text": f"Took back the decision that {plate.plate} is not ours; its rows are waiting again",
            },
            False,
            now,
        )
        _finish(session, owner, plate, entry, now)
    except Exception:
        _fail(session)
    return plate
