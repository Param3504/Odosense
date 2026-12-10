from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import (
    UNIT_FOR_EFFICIENCY,
    DailyReconciliation,
    DayRevision,
    Owner,
    ReconciliationInterval,
    Vehicle,
)
from app.services.rebuild import rebuild
from app.timeutil import now_ist

router = APIRouter()

DEFAULT_RANGE_DAYS = 30
REVISIONS_SHOWN = 3


class VehiclePatch(BaseModel):
    odometer_max_km: float | None = Field(gt=0)


def shape(v: Vehicle) -> dict:
    return {
        "id": v.id,
        "registration": v.registration,
        "model": v.model,
        "energy_type": v.energy_type,
        "energy_unit": UNIT_FOR_EFFICIENCY.get(v.efficiency_unit),
        "baseline_efficiency": v.baseline_efficiency,
        "efficiency_unit": v.efficiency_unit,
        "odometer_max_km": v.odometer_max_km,
    }


def owned_vehicle(session: Session, owner: Owner, vehicle_id: int) -> Vehicle:
    vehicle = session.scalars(
        select(Vehicle).where(Vehicle.id == vehicle_id, Vehicle.owner_id == owner.id)
    ).first()
    if vehicle is None:
        raise HTTPException(status_code=404, detail="vehicle not found")
    return vehicle


def shape_revision(r: DayRevision) -> dict:
    return {
        "revised_at": r.revised_at.isoformat(),
        "reason": r.reason,
        "old_state": r.old_state,
        "new_state": r.new_state,
        "old_problem": r.old_problem,
        "new_problem": r.new_problem,
        "old_odo_km": r.old_odo_km,
        "new_odo_km": r.new_odo_km,
        "old_gps_km": r.old_gps_km,
        "new_gps_km": r.new_gps_km,
        "old_unexplained_km": r.old_unexplained_km,
        "new_unexplained_km": r.new_unexplained_km,
        "old_trip_source": r.old_trip_source,
        "new_trip_source": r.new_trip_source,
    }


def shape_day(row: DailyReconciliation, revisions: list) -> dict:
    return {
        "day": row.day.isoformat(),
        "odo_km": row.odo_km,
        "gps_km": row.gps_km,
        "gps_surplus_km": row.gps_surplus_km,
        "unexplained_km": row.unexplained_km,
        "excess_km": row.excess_km,
        "state": row.state,
        "problem": row.problem,
        "reason": row.reason,
        "coverage": row.coverage,
        "odometer_source": row.odometer_source,
        "trip_source": row.trip_source,
        "crosscheck_km": row.crosscheck_km,
        "interval_id": row.interval_id,
        "counts_for_persistence": row.counts_for_persistence,
        "revised_at": row.revised_at.isoformat() if row.revised_at else None,
        "revision_count": row.revision_count,
        "revisions": [shape_revision(r) for r in revisions],
        "energy_state": row.energy_state,
        "energy_window_id": row.energy_window_id,
    }


def shape_interval(row: ReconciliationInterval) -> dict:
    return {
        "id": row.id,
        "start_at": row.start_at.isoformat(),
        "end_at": row.end_at.isoformat(),
        "start_day": row.start_day.isoformat(),
        "end_day": row.end_day.isoformat(),
        "days": row.days,
        "odo_km": row.odo_km,
        "gps_km": row.gps_km,
        "gps_surplus_km": row.gps_surplus_km,
        "unexplained_km": row.unexplained_km,
        "excess_km": row.excess_km,
        "state": row.state,
        "problem": row.problem,
        "reason": row.reason,
        "coverage": row.coverage,
        "odometer_source": row.odometer_source,
        "trip_source": row.trip_source,
        "crosscheck_km": row.crosscheck_km,
    }


@router.get("/vehicles")
def list_vehicles(owner: Owner = Depends(current_owner), session: Session = Depends(get_session)):
    rows = session.scalars(select(Vehicle).where(Vehicle.owner_id == owner.id).order_by(Vehicle.id))
    return [shape(v) for v in rows]


@router.patch("/vehicles/{vehicle_id}")
def patch_vehicle(
    vehicle_id: int,
    body: VehiclePatch,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    vehicle.odometer_max_km = body.odometer_max_km
    session.commit()
    rebuild(session, owner.id, {vehicle.id}, None, now_ist(), "data_changed")
    return shape(vehicle)


@router.get("/vehicles/{vehicle_id}/days")
def vehicle_days(
    vehicle_id: int,
    from_day: date | None = Query(default=None, alias="from"),
    to_day: date | None = Query(default=None, alias="to"),
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    if to_day is None:
        to_day = session.scalar(
            select(func.max(DailyReconciliation.day)).where(
                DailyReconciliation.vehicle_id == vehicle.id
            )
        )
    if from_day is None and to_day is not None:
        from_day = to_day - timedelta(days=DEFAULT_RANGE_DAYS - 1)
    if to_day is None:
        return {"days": [], "intervals": [], "energy_windows": []}
    rows = list(
        session.scalars(
            select(DailyReconciliation)
            .where(
                DailyReconciliation.vehicle_id == vehicle.id,
                DailyReconciliation.day >= from_day,
                DailyReconciliation.day <= to_day,
            )
            .order_by(DailyReconciliation.day)
        )
    )
    revisions = {}
    for r in session.scalars(
        select(DayRevision)
        .where(
            DayRevision.vehicle_id == vehicle.id,
            DayRevision.day >= from_day,
            DayRevision.day <= to_day,
        )
        .order_by(DayRevision.revised_at.desc(), DayRevision.id.desc())
    ):
        bucket = revisions.setdefault(r.day, [])
        if len(bucket) < REVISIONS_SHOWN:
            bucket.append(r)
    intervals = session.scalars(
        select(ReconciliationInterval)
        .where(
            ReconciliationInterval.vehicle_id == vehicle.id,
            ReconciliationInterval.end_day >= from_day,
            ReconciliationInterval.start_day <= to_day,
        )
        .order_by(ReconciliationInterval.start_day)
    )
    return {
        "days": [shape_day(row, revisions.get(row.day, [])) for row in rows],
        "intervals": [shape_interval(i) for i in intervals],
        "energy_windows": [],
    }
