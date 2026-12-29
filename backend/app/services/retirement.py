from datetime import date

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import EnergyEvent, GpsTrip, OdometerReading, RetirementNotice, Vehicle
from app.services import decisions
from app.services.rejections import plain
from app.timeutil import now_ist


def _after(model, column, vehicle, today: date):
    day = func.date(column)
    return (
        model.owner_id == vehicle.owner_id,
        model.vehicle_id == vehicle.id,
        day > vehicle.retired_on.isoformat(),
        day <= today.isoformat(),
    )


def rows_after(session: Session, vehicle, today: date) -> dict:
    fills = list(session.scalars(select(EnergyEvent).where(*_after(EnergyEvent, EnergyEvent.occurred_at, vehicle, today))))
    trips = list(session.scalars(select(GpsTrip).where(*_after(GpsTrip, GpsTrip.started_at, vehicle, today))))
    readings = list(
        session.scalars(select(OdometerReading).where(*_after(OdometerReading, OdometerReading.recorded_at, vehicle, today)))
    )
    days = sorted(
        [e.occurred_at.date() for e in fills]
        + [t.started_at.date() for t in trips]
        + [r.recorded_at.date() for r in readings]
    )
    quantity = {}
    for event in fills:
        quantity[event.unit] = round(quantity.get(event.unit, 0) + event.quantity, 2)
    return {
        "fills": len(fills),
        "fill_quantity": quantity,
        "trips": len(trips),
        "trip_km": round(sum(t.distance_km for t in trips), 2),
        "readings": len(readings),
        "rows": len(fills) + len(trips) + len(readings),
        "first_day": days[0] if days else None,
        "last_day": days[-1] if days else None,
    }


def _fills_phrase(found: dict) -> str:
    if not found["fills"]:
        return "0 fills"
    figures = " and ".join(f"{plain(total)} {unit}" for unit, total in found["fill_quantity"].items())
    return f"{found['fills']} fills ({figures})"


def _trips_phrase(found: dict) -> str:
    return f"{found['trips']} trips ({plain(found['trip_km'])} km)" if found["trips"] else "0 trips"


def counts_text(found: dict) -> str:
    return f"{_fills_phrase(found)}, {_trips_phrase(found)} and {found['readings']} readings"


def _notice(session: Session, vehicle):
    return session.scalars(
        select(RetirementNotice).where(
            RetirementNotice.owner_id == vehicle.owner_id,
            RetirementNotice.vehicle_id == vehicle.id,
            RetirementNotice.retired_on == vehicle.retired_on,
        )
    ).first()


def block(session: Session, owner, vehicles: list, today: date) -> dict:
    cars = []
    for vehicle in sorted(vehicles, key=lambda v: (v.registration, v.id)):
        if vehicle.retired_on is None:
            continue
        found = rows_after(session, vehicle, today)
        if not found["rows"]:
            continue
        notice = _notice(session, vehicle)
        active = notice is not None and notice.reversed_at is None
        if active and found["rows"] <= notice.rows_at_decision:
            continue
        text = (
            f"{vehicle.registration} was retired on {vehicle.retired_on.isoformat()}; since then "
            f"{counts_text(found)} dated {found['first_day'].isoformat()} to {found['last_day'].isoformat()} "
            "were loaded and are not judged. If the car is still on the road, record that it is not retired."
        )
        new = None
        if active:
            new = found["rows"] - notice.rows_at_decision
            text += f" {new} new rows since you ignored it on {notice.decided_at.date().isoformat()}."
        cars.append(
            {
                "vehicle_id": vehicle.id,
                "registration": vehicle.registration,
                "retired_on": vehicle.retired_on.isoformat(),
                "fills": found["fills"],
                "fill_quantity": found["fill_quantity"],
                "trips": found["trips"],
                "trip_km": found["trip_km"],
                "readings": found["readings"],
                "first_day": found["first_day"].isoformat(),
                "last_day": found["last_day"].isoformat(),
                "ignored": active,
                "new_rows_since_ignore": new,
                "text": text,
            }
        )
    return {"cars": cars, "text": " ".join(c["text"] for c in cars)}


def headline(checks: dict) -> dict:
    names = [c["registration"] for c in checks["cars"]]
    if not names:
        return {"cars": [], "text": ""}
    return {
        "cars": names,
        "text": f"Rows dated after the retirement date were loaded for {', '.join(names)} and are not judged.",
    }


def after_rows(session: Session, vehicle, today: date) -> dict | None:
    if vehicle.retired_on is None:
        return None
    found = rows_after(session, vehicle, today)
    return found if found["rows"] else None


def unretire_effect(vehicle, found) -> dict:
    if found is None:
        text = f"Took {vehicle.registration} off the retired list; no rows were dated after {vehicle.retired_on.isoformat()}"
        return {"rows": 0, "text": text}
    return {
        "rows": found["rows"],
        "fills": found["fills"],
        "fill_quantity": found["fill_quantity"],
        "trips": found["trips"],
        "readings": found["readings"],
        "text": (
            f"{_fills_phrase(found)}, {found['trips']} trips and {found['readings']} readings dated after "
            f"{vehicle.retired_on.isoformat()} are now judged"
        ),
    }


def ignore(session: Session, owner, vehicle, note: str, today: date):
    if vehicle.retired_on is None:
        raise HTTPException(status_code=409, detail="car is not retired")
    found = rows_after(session, vehicle, today)
    if not found["rows"]:
        raise HTTPException(status_code=409, detail="no rows are dated after the retirement date")
    notice = _notice(session, vehicle)
    if notice is not None and notice.reversed_at is None and found["rows"] <= notice.rows_at_decision:
        raise HTTPException(status_code=409, detail="these rows are already ignored")
    now = now_ist()
    try:
        if notice is None:
            notice = RetirementNotice(
                owner_id=owner.id,
                vehicle_id=vehicle.id,
                retired_on=vehicle.retired_on,
                rows_at_decision=found["rows"],
                note=note,
                decided_at=now,
            )
            session.add(notice)
        else:
            notice.rows_at_decision = found["rows"]
            notice.note = note
            notice.decided_at = now
            notice.reversed_at = None
        entry = decisions.record(
            session,
            owner.id,
            vehicle.id,
            "retirement_ignored",
            ("retirement", vehicle.id, vehicle.retired_on),
            "ignored",
            note,
            {
                "rows": found["rows"],
                "text": (
                    f"Chose to ignore {counts_text(found)} dated after {vehicle.retired_on.isoformat()} on "
                    f"{vehicle.registration}; they stay unjudged"
                ),
            },
            True,
            now,
        )
        session.flush()
        notice.decision_id = entry.id
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the decision could not be applied; nothing was changed")
    return notice


def reverse_ignore(session: Session, owner, vehicle, note: str, today: date):
    notice = _notice(session, vehicle) if vehicle.retired_on is not None else None
    if notice is None or notice.reversed_at is not None:
        raise HTTPException(status_code=409, detail="there is no ignore to reverse")
    found = rows_after(session, vehicle, today)
    now = now_ist()
    try:
        notice.reversed_at = now
        entry = decisions.record(
            session,
            owner.id,
            vehicle.id,
            "retirement_ignored",
            ("retirement", vehicle.id, vehicle.retired_on),
            "reversed",
            note,
            {
                "rows": found["rows"],
                "text": f"Took back the decision to ignore rows dated after {vehicle.retired_on.isoformat()} on {vehicle.registration}",
            },
            False,
            now,
        )
        session.flush()
        notice.decision_id = entry.id
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the decision could not be applied; nothing was changed")
    return notice
