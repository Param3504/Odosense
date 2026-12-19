from datetime import date, datetime

from sqlalchemy import and_, func, or_, select

from app.models import EnergyEvent, GpsTrip, OdometerReading, Vehicle
from app.timeutil import ist_day

COUNTED_ROWS = (
    (GpsTrip, GpsTrip.started_at),
    (OdometerReading, OdometerReading.recorded_at),
    (EnergyEvent, EnergyEvent.occurred_at),
)


def counted(moment, retired_on, today: date) -> bool:
    day = ist_day(moment) if isinstance(moment, datetime) else moment
    return day <= today and (retired_on is None or day <= retired_on)


def counted_clause(column, today: date):
    day = func.date(column)
    return and_(
        day <= today.isoformat(),
        or_(Vehicle.retired_on.is_(None), day <= Vehicle.retired_on),
    )


def latest_counted(session, owner_id: int, model, column, today: date):
    return session.scalar(
        select(func.max(column))
        .join(Vehicle, Vehicle.id == model.vehicle_id)
        .where(model.owner_id == owner_id, counted_clause(column, today))
    )


def counted_by_source(session, owner_id: int, model, column, today: date):
    return session.execute(
        select(model.source, func.max(column))
        .join(Vehicle, Vehicle.id == model.vehicle_id)
        .where(model.owner_id == owner_id, counted_clause(column, today))
        .group_by(model.source)
        .order_by(model.source)
    )


def ignored_counts(session, owner_id: int, today: date) -> tuple[int, int]:
    future = 0
    after_retirement = 0
    for model, column in COUNTED_ROWS:
        day = func.date(column)
        future += session.scalar(
            select(func.count())
            .select_from(model)
            .where(model.owner_id == owner_id, day > today.isoformat())
        )
        after_retirement += session.scalar(
            select(func.count())
            .select_from(model)
            .join(Vehicle, Vehicle.id == model.vehicle_id)
            .where(
                model.owner_id == owner_id,
                day <= today.isoformat(),
                Vehicle.retired_on.is_not(None),
                day > Vehicle.retired_on,
            )
        )
    return future, after_retirement
