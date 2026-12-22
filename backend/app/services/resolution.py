import statistics
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.engine.distance import effective_resolution, is_compared
from app.models import DailyReconciliation, ReconciliationInterval

USUAL_DAYS = 28


def compared_units(session: Session, vehicle_id: int) -> list:
    units = []
    days = session.execute(
        select(
            DailyReconciliation.day,
            DailyReconciliation.odo_km,
            DailyReconciliation.unexplained_km,
            DailyReconciliation.gps_surplus_km,
            DailyReconciliation.problem,
        ).where(
            DailyReconciliation.vehicle_id == vehicle_id,
            DailyReconciliation.interval_id.is_(None),
        )
    )
    for day, odo, unexplained, surplus, problem in days:
        if odo is not None and is_compared(unexplained, surplus, problem):
            units.append((day, odo))
    intervals = session.execute(
        select(
            ReconciliationInterval.end_day,
            ReconciliationInterval.odo_km,
            ReconciliationInterval.unexplained_km,
            ReconciliationInterval.gps_surplus_km,
            ReconciliationInterval.problem,
        ).where(ReconciliationInterval.vehicle_id == vehicle_id)
    )
    for day, odo, unexplained, surplus, problem in intervals:
        if odo is not None and is_compared(unexplained, surplus, problem):
            units.append((day, odo))
    return units


def usual_figures(session: Session, vehicle_id: int):
    units = compared_units(session, vehicle_id)
    if not units:
        return None, 0
    last = max(day for day, _ in units)
    recent = [odo for day, odo in units if day > last - timedelta(days=USUAL_DAYS)]
    return statistics.median(recent), len(recent)


def _figure(value):
    return f"{round(value, 3):g}"


def resolution_effect(session: Session, vehicle, share: float):
    step = vehicle.odometer_resolution_km
    if step is None:
        return None
    usual, count = usual_figures(session, vehicle.id)
    if usual is None:
        return {
            "step_km": step,
            "usual_unit_odometer_km": None,
            "allowed_km_per_reading": None,
            "readings_per_week": None,
            "ignored_km_per_week": None,
            "text": (
                "no history yet; each reading is allowed at most "
                f"{_figure(share * 100)} percent of its own odometer km"
            ),
        }
    allowed = round(effective_resolution(step, usual, share), 3)
    per_week = count / 4
    ignored = round(allowed * per_week, 3)
    text = (
        f"Recording {_figure(step)} km lets up to {_figure(allowed)} km of difference on each "
        f"reading pass as rounding, about {_figure(ignored)} km a week."
    )
    if step > allowed:
        text += (
            f" Your step of {_figure(step)} km is larger than the allowance; "
            f"only {_figure(allowed)} km is used."
        )
    text += " Larger differences are judged as before."
    return {
        "step_km": step,
        "usual_unit_odometer_km": round(usual, 3),
        "allowed_km_per_reading": allowed,
        "readings_per_week": per_week,
        "ignored_km_per_week": ignored,
        "text": text,
    }
