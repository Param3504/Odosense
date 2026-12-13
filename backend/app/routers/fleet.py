from datetime import date, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.engine.explain import HELD_LABEL, SETTLING_LABEL, UNCHECKED, steady_line
from app.models import DailyReconciliation, Flag, Owner, SteadyRatio, SteadyRatioConfirmation, Vehicle
from app.routers.flags import notice_rows
from app.routers.settings import settings_in_force

router = APIRouter()

STATES = ("ok", "gap", "problem", "no_data", "interval", "energy_pending", "calibrating")
ALWAYS_LISTED = (
    "tol_abs_km",
    "tol_pct",
    "persistence_days",
    "window_days",
    "gps_lost_share",
    "settling_days",
    "steady_ratio_days",
    "steady_ratio_min",
    "steady_ratio_max",
    "steady_ratio_band",
    "steady_ratio_stable",
)


def _flag_row(flag: Flag) -> dict:
    return {
        "id": flag.id,
        "kind": flag.kind,
        "first_as_of": flag.first_as_of.isoformat(),
        "last_as_of": flag.last_as_of.isoformat(),
        "unexplained_km": flag.unexplained_km,
        "unexplained_energy": flag.unexplained_energy,
        "energy_unit": flag.energy_unit,
        "explanation": flag.explanation,
        "suppressed_by_notice": flag.suppressed_by_notice,
        "held_label": HELD_LABEL if flag.suppressed_by_notice else None,
    }


def _withdrawn_row(flag: Flag) -> dict:
    return {
        "id": flag.id,
        "kind": flag.kind,
        "first_as_of": flag.first_as_of.isoformat(),
        "last_as_of": flag.last_as_of.isoformat(),
        "withdrawn_at": flag.withdrawn_at.isoformat() if flag.withdrawn_at else None,
        "withdrawn_reason": flag.withdrawn_reason,
        "withdrawn_note": flag.withdrawn_note,
    }


def _energy_total(flags):
    items = [(f.unexplained_energy, f.energy_unit) for f in flags if f.unexplained_energy is not None]
    if not items:
        return None
    unit = items[0][1]
    return {"value": round(sum(v for v, u in items if u == unit), 2), "unit": unit}


def _capacity_check(vehicle: Vehicle) -> dict:
    recorded = vehicle.capacity_qty is not None
    if vehicle.energy_type == "hybrid":
        status = "not_applicable"
    else:
        status = "checked" if recorded else UNCHECKED
    return {
        "vehicle_id": vehicle.id,
        "registration": vehicle.registration,
        "capacity_recorded": recorded,
        "status": status,
    }


def _steady(session: Session, vehicle: Vehicle) -> dict:
    stored = session.scalars(select(SteadyRatio).where(SteadyRatio.vehicle_id == vehicle.id)).first()
    confirmation = session.scalars(
        select(SteadyRatioConfirmation).where(SteadyRatioConfirmation.vehicle_id == vehicle.id)
    ).first()
    status = stored.status if stored else "none"
    percent = round(confirmation.ratio * 100, 1) if confirmation else None
    return {
        "status": status,
        "proposed_ratio": stored.proposed_ratio if stored else None,
        "confirmed_ratio": confirmation.ratio if confirmation else None,
        "applied_text": steady_line(status, percent),
    }


@router.get("/fleet/report")
def fleet_report(
    end: date | None = None,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    if end is None:
        end = session.scalar(
            select(func.max(DailyReconciliation.day)).where(
                DailyReconciliation.owner_id == owner.id, DailyReconciliation.state != "no_data"
            )
        ) or session.scalar(
            select(func.max(DailyReconciliation.day)).where(DailyReconciliation.owner_id == owner.id)
        )
    items = [
        {"key": i["key"], "value": i["value"], "default": i["default"], "overridden": i["overridden"]}
        for i in settings_in_force(session, owner.id)
        if i["overridden"] or i["key"] in ALWAYS_LISTED
    ]
    rebuilt = owner.last_rebuilt_at.isoformat() if owner.last_rebuilt_at else None
    vehicles = list(
        session.scalars(select(Vehicle).where(Vehicle.owner_id == owner.id).order_by(Vehicle.id))
    )
    base = {
        "week_start": None,
        "week_end": None,
        "rebuilt_at": rebuilt,
        "settings_in_force": items,
        "notices": [],
        "checks": {
            "capacity": [_capacity_check(v) for v in vehicles],
            "shared_meters": UNCHECKED,
        },
        "cars": [],
    }
    if end is None:
        return base
    start = end - timedelta(days=6)
    base["week_start"] = start.isoformat()
    base["week_end"] = end.isoformat()
    base["notices"] = [
        {
            "day": n["day"],
            "problem": n["problem"],
            "kind": n["kind"],
            "cars_affected": n["cars_affected"],
            "cars_assessed": n["cars_assessed"],
            "run_days": n["run_days"],
            "standing": n["standing"],
            "message": n["message"],
            "held_flags": n["held_flags"],
        }
        for n in notice_rows(session, owner, start, end)
    ]
    rows = list(
        session.scalars(
            select(DailyReconciliation)
            .where(
                DailyReconciliation.owner_id == owner.id,
                DailyReconciliation.day >= start,
                DailyReconciliation.day <= end,
            )
            .order_by(DailyReconciliation.day)
        )
    )
    flags = list(
        session.scalars(
            select(Flag)
            .where(Flag.owner_id == owner.id, Flag.first_as_of <= end, Flag.last_as_of >= start)
            .order_by(Flag.first_as_of, Flag.id)
        )
    )
    cars = []
    for vehicle in vehicles:
        mine = [r for r in rows if r.vehicle_id == vehicle.id]
        live = [f for f in flags if f.vehicle_id == vehicle.id and f.status != "withdrawn"]
        withdrawn = [f for f in flags if f.vehicle_id == vehicle.id and f.status == "withdrawn"]
        own = [f for f in live if not f.suppressed_by_notice]
        counts = {state: 0 for state in STATES}
        for r in mine:
            counts[r.state] = counts.get(r.state, 0) + 1
        km_items = [f.unexplained_km for f in own if f.unexplained_km is not None]
        coverages = [r.coverage for r in mine if r.coverage != "none"]
        sources = sorted({r.trip_source for r in mine if r.trip_source})
        odometer = next((r.odometer_source for r in reversed(mine) if r.odometer_source), None)
        settling = sum(1 for r in mine if r.settling)
        cars.append(
            {
                "vehicle_id": vehicle.id,
                "registration": vehicle.registration,
                "energy_type": vehicle.energy_type,
                "flagged": bool(own),
                "flags": [_flag_row(f) for f in live],
                "withdrawn": [_withdrawn_row(f) for f in withdrawn],
                "unexplained_km": round(sum(km_items), 1) if km_items else None,
                "unexplained_energy": _energy_total(own),
                "state_counts": counts,
                "coverage": coverages[-1] if coverages else "none",
                "sources": {"trips": sources, "odometer": odometer},
                "revised_days": sum(1 for r in mine if r.revision_count > 0),
                "settling_days": settling,
                "settling_label": SETTLING_LABEL if settling else None,
                "steady_ratio": _steady(session, vehicle),
                "capacity_recorded": vehicle.capacity_qty is not None,
            }
        )
    cars.sort(key=lambda c: (not c["flagged"], not c["flags"], c["registration"]))
    base["cars"] = cars
    return base
