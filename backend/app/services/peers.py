from sqlalchemy import select
from sqlalchemy.orm import Session

from app.engine.fleet import peer_section_text, peer_text
from app.models import PeerComparison, Vehicle


def peer_entry(row, registration) -> dict:
    entry = {
        "vehicle_id": row.vehicle_id,
        "registration": registration,
        "state": row.state,
        "days": row.days,
        "window_start": row.window_start.isoformat(),
        "window_end": row.window_end.isoformat(),
        "unexplained_km": row.unexplained_km,
        "paid_km": row.paid_km,
        "ratio": row.ratio,
        "peer_count": row.peer_count,
        "peer_median_ratio": row.peer_median_ratio,
        "floor_ratio": row.floor_ratio,
        "multiple": row.multiple,
        "text": "",
    }
    if row.state == "noted":
        entry["text"] = peer_text(entry, registration)
    return entry


def peers_for_owner(session: Session, owner_id: int, settings) -> dict:
    live = {
        v.id: v.registration
        for v in session.scalars(
            select(Vehicle).where(Vehicle.owner_id == owner_id, Vehicle.retired_on.is_(None))
        )
    }
    rows = [
        r
        for r in session.scalars(
            select(PeerComparison).where(PeerComparison.owner_id == owner_id).order_by(PeerComparison.vehicle_id)
        )
        if r.vehicle_id in live
    ]
    cars = [peer_entry(r, live[r.vehicle_id]) for r in rows]
    enough = sum(1 for r in rows if r.state in ("compared", "noted", "too_few_cars"))
    text = ""
    if rows and any(r.state == "too_few_cars" for r in rows):
        text = peer_section_text(enough, int(settings.peer_min_cars))
    return {"cars": cars, "text": text}
