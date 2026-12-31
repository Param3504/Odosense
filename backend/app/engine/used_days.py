from sqlalchemy import func, select

from app.engine.distance import WITHIN_ROUNDING
from app.models import DailyReconciliation


def _used(row):
    if row.interval_id is not None or getattr(row, "settling", False) or row.fleet_hold is not None:
        return False
    return bool(row.counts_for_persistence) or (
        getattr(row, "reason", None) == WITHIN_ROUNDING and row.state in ("ok", "energy_pending")
    )


def count_used_days(rows):
    rows = list(rows)
    intervals = {r.interval_id for r in rows if r.interval_id is not None and r.state == "interval"}
    return sum(1 for r in rows if _used(r)) + len(intervals)


def too_few(used, minimum):
    return 1 <= used < minimum


def too_few_text(used):
    return f"used on {used} days; too few to judge"


def learning_text(days, learning_days):
    return (
        f"{days} of {learning_days} used days; fewer than {learning_days} means the car's own "
        "figures are still being learned."
    )


def days_of_data(session, owner_id):
    rows = session.execute(
        select(DailyReconciliation.vehicle_id, func.count())
        .where(
            DailyReconciliation.owner_id == owner_id,
            DailyReconciliation.state != "no_data",
            DailyReconciliation.interval_id.is_(None),
        )
        .group_by(DailyReconciliation.vehicle_id)
    ).all()
    found = dict(rows)
    for vehicle_id, count in session.execute(
        select(DailyReconciliation.vehicle_id, func.count(func.distinct(DailyReconciliation.interval_id)))
        .where(DailyReconciliation.owner_id == owner_id, DailyReconciliation.interval_id.is_not(None))
        .group_by(DailyReconciliation.vehicle_id)
    ):
        found[vehicle_id] = found.get(vehicle_id, 0) + count
    return found
