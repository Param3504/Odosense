from sqlalchemy import select

from app.engine.trips import covered_share
from app.models import TripOverlap
from app.timeutil import now_ist


def _length(trip, parsed):
    start = max(trip.started_at, parsed["started_at"])
    end = min(trip.ended_at, parsed["ended_at"])
    return (end - start).total_seconds()


def record_overlap(session, tally, owner_id, vehicle, parsed, overlapping, line, settings, resolve_device):
    share = covered_share(parsed["started_at"], parsed["ended_at"], overlapping)
    if share < settings.device_overlap_share:
        return
    kept = max(overlapping, key=lambda t: (_length(t, parsed), -t.id))
    device_id = resolve_device()
    if device_id is None and kept.device_id is None:
        return
    if device_id == kept.device_id:
        return
    exists = session.scalars(
        select(TripOverlap).where(
            TripOverlap.vehicle_id == vehicle.id,
            TripOverlap.source == parsed["source"],
            TripOverlap.started_at == parsed["started_at"],
            TripOverlap.ended_at == parsed["ended_at"],
            TripOverlap.device_id == device_id,
        )
    ).first()
    if exists is not None:
        return
    record = TripOverlap(
        owner_id=owner_id,
        vehicle_id=vehicle.id,
        source=parsed["source"],
        upload_id=None,
        row_number=line,
        started_at=parsed["started_at"],
        ended_at=parsed["ended_at"],
        distance_km=parsed["distance_km"],
        device_id=device_id,
        kept_trip_id=kept.id,
        kept_device_id=kept.device_id,
        overlap_share=round(share, 4),
        recorded_at=now_ist(),
    )
    session.add(record)
    session.flush()
    tally.overlap_records.append(record)
    tally.touch(vehicle.id, parsed["started_at"])
