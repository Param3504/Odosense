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


NOTHING_HELD = (
    "Nothing is held back while a car is learning: its flags, holds and notes are judged as for any car. "
    "Its own efficiency, usual day and steady ratio need their own minimum, named where they are shown."
)


def learning_text(days, learning_days, recent=None, window=None):
    text = f"{days} of {learning_days} used days. {NOTHING_HELD}"
    if recent is not None and window and recent >= 2 and recent * 4 < window * 3:
        weeks = -(-((learning_days - days) * window) // (recent * 7))
        text += f" At this car's rhythm ({recent} used days in the last {window}) about {weeks} more weeks."
    return text


def recent_used(session, owner_id, window_days):
    units = {}
    for vehicle_id, day in session.execute(
        select(DailyReconciliation.vehicle_id, DailyReconciliation.day).where(
            DailyReconciliation.owner_id == owner_id,
            DailyReconciliation.state != "no_data",
            DailyReconciliation.interval_id.is_(None),
        )
    ):
        units.setdefault(vehicle_id, []).append(day)
    for vehicle_id, day in session.execute(
        select(DailyReconciliation.vehicle_id, func.max(DailyReconciliation.day))
        .where(DailyReconciliation.owner_id == owner_id, DailyReconciliation.interval_id.is_not(None))
        .group_by(DailyReconciliation.vehicle_id, DailyReconciliation.interval_id)
    ):
        units.setdefault(vehicle_id, []).append(day)
    found = {}
    for vehicle_id, days in units.items():
        latest = max(days)
        window = min(int(window_days), (latest - min(days)).days + 1)
        found[vehicle_id] = (sum(1 for d in days if (latest - d).days < window), window)
    return found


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
