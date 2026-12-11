from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import load_settings
from app.engine.distance import build_days
from app.engine.energy import apply_overlay, build_energy
from app.models import (
    DailyReconciliation,
    DayRevision,
    DeviceSeen,
    EnergyEvent,
    EnergyEventResult,
    EnergyEventReview,
    EnergyNotice,
    EnergyWindow,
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


def _distance_view(state, problem):
    if state == "energy_pending" or (state == "problem" and problem == "energy_unverifiable"):
        return "ok", "none"
    return state, problem


def _snapshot(row):
    state, problem = _distance_view(row.state, row.problem)
    return {
        "state": state,
        "problem": problem,
        "odo_km": row.odo_km,
        "gps_km": row.gps_km,
        "unexplained_km": row.unexplained_km,
        "trip_source": row.trip_source,
        "revised_at": row.revised_at,
        "revision_count": row.revision_count,
    }


def _window_snapshot(session, vehicle_id):
    snapshot = {}
    for window in session.scalars(select(EnergyWindow).where(EnergyWindow.vehicle_id == vehicle_id)):
        if window.closed_at is not None:
            snapshot[(window.energy_type, window.opened_at)] = window
    return {
        key: {
            "state": w.state,
            "used_qty": w.used_qty,
            "distance_km": w.distance_km,
            "gap_qty": w.gap_qty,
            "revised_at": w.revised_at,
            "revision_count": w.revision_count,
            "previous_state": w.previous_state,
            "previous_gap_qty": w.previous_gap_qty,
        }
        for key, w in snapshot.items()
    }


def _window_revision(old, window, now):
    values = {
        "revised_at": old["revised_at"],
        "revision_count": old["revision_count"],
        "previous_state": old["previous_state"],
        "previous_gap_qty": old["previous_gap_qty"],
    }
    changed = (
        old["state"] != window["state"]
        or not _same_number(old["used_qty"], window["used_qty"])
        or not _same_number(old["distance_km"], window["distance_km"])
        or not _same_number(old["gap_qty"], window["gap_qty"])
    )
    if changed:
        values = {
            "revised_at": now,
            "revision_count": old["revision_count"] + 1,
            "previous_state": old["state"],
            "previous_gap_qty": old["gap_qty"],
        }
    return values


def _store_energy(session, vehicle, windows, results, notices, old_windows, now):
    owner_id = vehicle.owner_id
    ids = {}
    for window in windows:
        values = {k: v for k, v in window.items() if k not in ("index", "netted_with_index")}
        if window["closed_at"] is not None:
            old = old_windows.get((window["energy_type"], window["opened_at"]))
            if old is not None:
                values.update(_window_revision(old, window, now))
        record = EnergyWindow(owner_id=owner_id, vehicle_id=vehicle.id, **values)
        session.add(record)
        session.flush()
        ids[window["index"]] = record.id
        window["_record"] = record
    for window in windows:
        if window["netted_with_index"] is not None:
            window["_record"].netted_with_id = ids[window["netted_with_index"]]
    for result in results:
        values = {k: v for k, v in result.items() if k != "window_index"}
        session.add(
            EnergyEventResult(
                owner_id=owner_id,
                vehicle_id=vehicle.id,
                window_id=ids.get(result["window_index"]),
                **values,
            )
        )
    for notice in notices:
        values = {k: v for k, v in notice.items() if k != "window_indexes"}
        session.add(
            EnergyNotice(
                owner_id=owner_id,
                vehicle_id=vehicle.id,
                window_ids=[ids[i] for i in notice["window_indexes"]],
                **values,
            )
        )
    return ids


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
    energy_events = list(
        session.scalars(select(EnergyEvent).where(EnergyEvent.vehicle_id == vehicle.id))
    )
    reviews = list(
        session.scalars(
            select(EnergyEventReview).where(EnergyEventReview.vehicle_id == vehicle.id)
        )
    )
    windows, results, notices = build_energy(
        energy_events, reviews, readings, events, vehicle, settings, latest
    )
    days = apply_overlay(days, windows, settings, hybrid=vehicle.energy_type == "hybrid")
    old_windows = _window_snapshot(session, vehicle.id)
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
    session.execute(delete(EnergyEventResult).where(EnergyEventResult.vehicle_id == vehicle.id))
    session.execute(delete(EnergyNotice).where(EnergyNotice.vehicle_id == vehicle.id))
    session.execute(delete(EnergyWindow).where(EnergyWindow.vehicle_id == vehicle.id))
    window_ids = _store_energy(session, vehicle, windows, results, notices, old_windows, now)
    interval_ids = []
    for interval in intervals:
        record = ReconciliationInterval(owner_id=owner_id, vehicle_id=vehicle.id, **interval)
        session.add(record)
        session.flush()
        interval_ids.append(record.id)
    for row in days:
        values = dict(row)
        index = values.pop("interval_index")
        window_index = values.pop("energy_window_index")
        view_state, view_problem = _distance_view(row["state"], row["problem"])
        current = {**row, "state": view_state, "problem": view_problem}
        revised_at = None
        count = 0
        previous = old.get(row["day"])
        if previous is not None:
            revised_at = previous["revised_at"]
            count = previous["revision_count"]
            if previous["state"] != "no_data" and not _unchanged(previous, current):
                session.add(
                    DayRevision(
                        owner_id=owner_id,
                        vehicle_id=vehicle.id,
                        day=row["day"],
                        revised_at=now,
                        reason=reason,
                        old_state=previous["state"],
                        new_state=view_state,
                        old_problem=previous["problem"],
                        new_problem=view_problem,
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
                energy_window_id=window_ids.get(window_index),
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
