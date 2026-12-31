from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.engine.figures import shown
from app.models import DailyReconciliation, Device, DeviceOverlapNote, TripPrimaryDevice
from app.services import decisions
from app.services.rebuild import rebuild
from app.timeutil import now_ist


def _figure(value) -> str:
    return shown(value, "km")


def _text(registration, note, serials, primary):
    a, b = serials[note.device_a_id], serials[note.device_b_id]
    text = (
        f"{registration}, source {note.source}: devices {a} and {b} report overlapping trips: "
        f"{note.trips} trips, {_figure(note.km_once)} km counted once, {_figure(note.km_twice)} km if both "
        "were counted. "
    )
    if primary is None:
        text += f"The figure used is device {a}'s (the first loaded)."
    else:
        text += f"The figure used is device {serials[primary.device_id]}'s, named on {primary.decided_at.date().isoformat()}."
        if note.skipped_fast:
            noun = "trip was" if note.skipped_fast == 1 else "trips were"
            text += f" {note.skipped_fast} overlapping {noun} over the speed limit and not added."
    return text


def block(session: Session, owner_id: int, vehicles: list) -> dict:
    registrations = {v.id: v.registration for v in vehicles}
    serials = {d.id: d.serial for d in session.scalars(select(Device).where(Device.owner_id == owner_id))}
    primaries = {
        (p.vehicle_id, p.source): p
        for p in session.scalars(select(TripPrimaryDevice).where(TripPrimaryDevice.owner_id == owner_id))
    }
    cars = []
    for note in session.scalars(
        select(DeviceOverlapNote)
        .where(DeviceOverlapNote.owner_id == owner_id)
        .order_by(DeviceOverlapNote.vehicle_id, DeviceOverlapNote.source, DeviceOverlapNote.id)
    ):
        if note.vehicle_id not in registrations:
            continue
        primary = primaries.get((note.vehicle_id, note.source))
        if primary is not None and primary.device_id not in (note.device_a_id, note.device_b_id):
            primary = None
        registration = registrations[note.vehicle_id]
        cars.append(
            {
                "vehicle_id": note.vehicle_id,
                "registration": registration,
                "source": note.source,
                "device_a": serials[note.device_a_id],
                "device_b": serials[note.device_b_id],
                "trips": note.trips,
                "km_once": note.km_once,
                "km_twice": note.km_twice,
                "first_day": note.first_day.isoformat(),
                "last_day": note.last_day.isoformat(),
                "primary_device": serials[primary.device_id] if primary is not None else None,
                "named_on": primary.decided_at.date().isoformat() if primary is not None else None,
                "text": _text(registration, note, serials, primary),
            }
        )
    return {"cars": cars, "text": " ".join(c["text"] for c in cars)}


def car_lines(rows: list) -> dict:
    lines = {}
    for row in rows:
        lines.setdefault(row["vehicle_id"], []).append(row["text"])
    return lines


def _gps_km(session, vehicle_id, first, last):
    rows = session.scalars(
        select(DailyReconciliation.gps_km).where(
            DailyReconciliation.vehicle_id == vehicle_id,
            DailyReconciliation.day >= first,
            DailyReconciliation.day <= last,
        )
    )
    return round(sum(v for v in rows if v is not None), 2)


def name_primary(session: Session, owner, vehicle, source: str, serial: str, note: str):
    device = session.scalars(
        select(Device).where(Device.owner_id == owner.id, Device.serial == serial)
    ).first()
    found = None
    if device is not None:
        found = session.scalars(
            select(DeviceOverlapNote).where(
                DeviceOverlapNote.vehicle_id == vehicle.id,
                DeviceOverlapNote.source == source,
                (DeviceOverlapNote.device_a_id == device.id) | (DeviceOverlapNote.device_b_id == device.id),
            )
        ).first()
    if found is None:
        raise HTTPException(
            status_code=422,
            detail="device_serial is not one of the two devices of a recorded overlap for this car and source",
        )
    serials = {d.id: d.serial for d in session.scalars(select(Device).where(Device.owner_id == owner.id))}
    now = now_ist()
    try:
        before = _gps_km(session, vehicle.id, found.first_day, found.last_day)
        row = session.scalars(
            select(TripPrimaryDevice).where(
                TripPrimaryDevice.vehicle_id == vehicle.id, TripPrimaryDevice.source == source
            )
        ).first()
        used_before = (
            serials[row.device_id]
            if row is not None and row.device_id in (found.device_a_id, found.device_b_id)
            else serials[found.device_a_id]
        )
        if row is None:
            row = TripPrimaryDevice(owner_id=owner.id, vehicle_id=vehicle.id, source=source)
            session.add(row)
        row.device_id = device.id
        row.note = note
        row.decided_at = now
        session.flush()
        rebuild(session, owner.id, {vehicle.id}, None, now, "data_changed", commit=False)
        after = _gps_km(session, vehicle.id, found.first_day, found.last_day)
        effect = {
            "source": source,
            "device": serial,
            "previous_device": used_before,
            "first_day": found.first_day.isoformat(),
            "last_day": found.last_day.isoformat(),
            "gps_km_before": before,
            "gps_km_after": after,
            "text": (
                f"Named device {serial} as the one to use for source {source}, instead of device "
                f"{used_before}: GPS km from {found.first_day.isoformat()} to {found.last_day.isoformat()} "
                f"went from {_figure(before)} km to {_figure(after)} km"
            ),
        }
        decisions.record(
            session,
            owner.id,
            vehicle.id,
            "primary_device",
            ("primary_device", row.id, None),
            "named",
            note,
            effect,
            True,
            now,
        )
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the device could not be named; nothing was changed")
    return effect
