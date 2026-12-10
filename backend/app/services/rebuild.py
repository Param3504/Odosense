from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import load_settings
from app.engine.distance import build_days
from app.models import (
    DailyReconciliation,
    DayRevision,
    DeviceSeen,
    GpsTrip,
    OdometerReading,
    ReconciliationInterval,
    TripSource,
    Vehicle,
    VehicleEvent,
)

TOLERANCE_KM = 0.01


def _same_number(old, new):
    if old is None or new is None:
        return old is None and new is None
    return abs(old - new) <= TOLERANCE_KM


def _unchanged(old, new):
    return (
        old["state"] == new["state"]
        and old["problem"] == new["problem"]
        and _same_number(old["odo_km"], new["odo_km"])
        and _same_number(old["gps_km"], new["gps_km"])
        and _same_number(old["unexplained_km"], new["unexplained_km"])
        and old["trip_source"] == new["trip_source"]
    )


def _owner_latest_day(session, owner_id):
    latest_reading = session.scalar(
        select(func.max(OdometerReading.recorded_at)).where(OdometerReading.owner_id == owner_id)
    )
    latest_trip = session.scalar(
        select(func.max(GpsTrip.started_at)).where(GpsTrip.owner_id == owner_id)
    )
    moments = [m for m in (latest_reading, latest_trip) if m is not None]
    if not moments:
        return None
    return max(moments).date()


def _stale_vehicle_ids(session, owner_id, latest, excluded):
    if latest is None:
        return set()
    rows = session.execute(
        select(DailyReconciliation.vehicle_id, func.max(DailyReconciliation.day))
        .where(DailyReconciliation.owner_id == owner_id)
        .group_by(DailyReconciliation.vehicle_id)
    )
    return {vid for vid, last in rows if last < latest and vid not in excluded}


def _snapshot(row):
    return {
        "state": row.state,
        "problem": row.problem,
        "odo_km": row.odo_km,
        "gps_km": row.gps_km,
        "unexplained_km": row.unexplained_km,
        "trip_source": row.trip_source,
        "revised_at": row.revised_at,
        "revision_count": row.revision_count,
    }


def _rebuild_vehicle(session, vehicle, sources, settings, latest, now, reason):
    owner_id = vehicle.owner_id
    readings = list(
        session.scalars(select(OdometerReading).where(OdometerReading.vehicle_id == vehicle.id))
    )
    trips = list(session.scalars(select(GpsTrip).where(GpsTrip.vehicle_id == vehicle.id)))
    seen = list(session.scalars(select(DeviceSeen).where(DeviceSeen.vehicle_id == vehicle.id)))
    events = list(
        session.scalars(select(VehicleEvent).where(VehicleEvent.vehicle_id == vehicle.id))
    )
    days, intervals = build_days(
        readings, trips, sources, seen, events, vehicle, settings, (None, latest)
    )
    old = {
        row.day: _snapshot(row)
        for row in session.scalars(
            select(DailyReconciliation).where(DailyReconciliation.vehicle_id == vehicle.id)
        )
    }
    session.execute(delete(DailyReconciliation).where(DailyReconciliation.vehicle_id == vehicle.id))
    session.execute(
        delete(ReconciliationInterval).where(ReconciliationInterval.vehicle_id == vehicle.id)
    )
    interval_ids = []
    for interval in intervals:
        record = ReconciliationInterval(owner_id=owner_id, vehicle_id=vehicle.id, **interval)
        session.add(record)
        session.flush()
        interval_ids.append(record.id)
    for row in days:
        values = dict(row)
        index = values.pop("interval_index")
        revised_at = None
        count = 0
        previous = old.get(row["day"])
        if previous is not None:
            revised_at = previous["revised_at"]
            count = previous["revision_count"]
            if previous["state"] != "no_data" and not _unchanged(previous, row):
                session.add(
                    DayRevision(
                        owner_id=owner_id,
                        vehicle_id=vehicle.id,
                        day=row["day"],
                        revised_at=now,
                        reason=reason,
                        old_state=previous["state"],
                        new_state=row["state"],
                        old_problem=previous["problem"],
                        new_problem=row["problem"],
                        old_odo_km=previous["odo_km"],
                        new_odo_km=row["odo_km"],
                        old_gps_km=previous["gps_km"],
                        new_gps_km=row["gps_km"],
                        old_unexplained_km=previous["unexplained_km"],
                        new_unexplained_km=row["unexplained_km"],
                        old_trip_source=previous["trip_source"],
                        new_trip_source=row["trip_source"],
                    )
                )
                revised_at = now
                count += 1
        session.add(
            DailyReconciliation(
                owner_id=owner_id,
                vehicle_id=vehicle.id,
                interval_id=interval_ids[index] if index is not None else None,
                revised_at=revised_at,
                revision_count=count,
                **values,
            )
        )
    session.flush()
    return len(days)


def rebuild(session: Session, owner_id: int, vehicle_ids, from_day, now, reason: str) -> dict:
    settings = load_settings(session, owner_id)
    sources = list(session.scalars(select(TripSource).where(TripSource.owner_id == owner_id)))
    latest = _owner_latest_day(session, owner_id)
    ids = set(vehicle_ids)
    ids |= _stale_vehicle_ids(session, owner_id, latest, ids)
    vehicles = list(
        session.scalars(
            select(Vehicle)
            .where(Vehicle.owner_id == owner_id, Vehicle.id.in_(ids))
            .order_by(Vehicle.id)
        )
    )
    total = 0
    for vehicle in vehicles:
        total += _rebuild_vehicle(session, vehicle, sources, settings, latest, now, reason)
    session.commit()
    return {"vehicles": len(vehicles), "days": total}
