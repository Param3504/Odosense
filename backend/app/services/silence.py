from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.engine.figures import shown
from app.models import OdometerSilence


def _fills_text(fills: list) -> str:
    if not fills:
        return "no fills"
    return "fills of " + " and ".join(f"{shown(f['quantity'], f['unit'])} {f['unit']}" for f in fills)


def _text(registration, row, silent_days, last):
    since = f"last on {last}" if last else "none yet"
    if row.trips:
        trips = f"GPS shows {shown(row.gps_km, 'km')} km in {row.trips} {'trip' if row.trips == 1 else 'trips'}"
    else:
        trips = "no GPS trips"
    return (
        f"{registration}: no odometer reading for {silent_days} days ({since}). In that time {trips} and "
        f"{_fills_text(row.fills)} (through {row.latest_activity_on.isoformat()}). "
        "These days and windows are not judged."
    )


def block(session: Session, owner_id: int, vehicles: list, as_of: date, limit: int) -> dict:
    live = {v.id: v for v in vehicles if v.retired_on is None}
    cars = []
    for row in session.scalars(select(OdometerSilence).where(OdometerSilence.owner_id == owner_id)):
        vehicle = live.get(row.vehicle_id)
        if vehicle is None:
            continue
        since = row.last_reading_on or row.first_activity_on
        silent_days = max(0, (as_of - since).days)
        if silent_days <= limit:
            continue
        last = row.last_reading_on.isoformat() if row.last_reading_on else None
        cars.append(
            {
                "vehicle_id": vehicle.id,
                "registration": vehicle.registration,
                "silent_days": silent_days,
                "last_reading_on": last,
                "trips": row.trips,
                "gps_km": row.gps_km,
                "fills": row.fills,
                "latest_activity_on": row.latest_activity_on.isoformat(),
                "text": _text(vehicle.registration, row, silent_days, last),
            }
        )
    cars.sort(key=lambda c: (c["registration"], c["vehicle_id"]))
    return {"cars": cars, "text": " ".join(c["text"] for c in cars)}


def headline(checks_block: dict) -> dict:
    cars = [
        {"vehicle_id": c["vehicle_id"], "registration": c["registration"], "silent_days": c["silent_days"]}
        for c in checks_block["cars"]
    ]
    if not cars:
        return {"cars": [], "text": ""}
    names = ", ".join(f"{c['registration']} ({c['silent_days']} days)" for c in cars)
    ending = "Its distance and energy are not judged." if len(cars) == 1 else "Their distance and energy are not judged."
    return {"cars": cars, "text": f"No odometer reading for {names}. {ending}"}
