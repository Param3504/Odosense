from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import Owner, Vehicle
from app.routers.fleet import report_end
from app.routers.summary import _resolve, reference_date
from app.services import decisions

router = APIRouter()

FLEET_GROUP = "Fleet and sources"
SIGNED_LINE = "Decisions are recorded with the token that made them; the product cannot tell who used it."


@router.get("/fleet/decisions")
def fleet_decisions(
    period: str | None = None,
    start: date | None = None,
    end: date | None = None,
    as_of: date | None = None,
    vehicle_id: int | None = None,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicles = list(
        session.scalars(select(Vehicle).where(Vehicle.owner_id == owner.id).order_by(Vehicle.registration, Vehicle.id))
    )
    if vehicle_id is not None and vehicle_id not in {v.id for v in vehicles}:
        raise HTTPException(status_code=404, detail="vehicle not found")
    reference = reference_date(as_of)
    latest = report_end(session, owner)
    resolved = _resolve(period, start, end, reference, latest, latest)
    name, first, last = resolved["name"], resolved["start"], resolved["end"]
    body = {
        "start": first.isoformat() if first else None,
        "end": last.isoformat() if last else None,
        "period": name,
        "note": SIGNED_LINE,
        "cars": [],
        "totals": {"count": 0, "leaving_evidence_out": 0, "without_note": 0},
    }
    if first is None:
        return body
    entries = decisions.entries_between(session, owner.id, first, last, vehicle_id)
    reversed_map = decisions.reversed_by(session, owner.id)
    grouped = decisions.by_car(entries)
    registrations = {v.id: v.registration for v in vehicles}
    for car_id in sorted((i for i in grouped if i is not None), key=lambda i: (registrations.get(i, ""), i)):
        rows = grouped[car_id]
        body["cars"].append(
            {
                "vehicle_id": car_id,
                "registration": registrations.get(car_id, ""),
                **decisions.counts(rows),
                "decisions": [decisions.shape(e, reversed_map) for e in rows],
            }
        )
    if grouped.get(None):
        rows = grouped[None]
        body["cars"].append(
            {
                "vehicle_id": None,
                "registration": FLEET_GROUP,
                **decisions.counts(rows),
                "decisions": [decisions.shape(e, reversed_map) for e in rows],
            }
        )
    body["totals"] = decisions.counts(entries)
    return body
