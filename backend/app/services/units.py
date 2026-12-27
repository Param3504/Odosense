from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Flag, FleetNotice

SOURCE_UNIT = "source_unit"


def source_unit_block(session: Session, owner_id: int, registrations: dict) -> dict:
    notices = session.scalars(
        select(FleetNotice)
        .where(FleetNotice.owner_id == owner_id, FleetNotice.problem == SOURCE_UNIT)
        .order_by(FleetNotice.id)
    )
    items = []
    for notice in notices:
        first = notice.car_checks[0]
        items.append(
            {
                "source": first["source"],
                "vehicle_ids": list(notice.vehicle_ids),
                "registrations": [registrations.get(i, "") for i in notice.vehicle_ids],
                "factor": first["factor"],
                "label": first["label"],
                "days": first["window_days"],
                "gps_km": first["source_gps_km"],
                "odo_km": first["source_odo_km"],
                "ratio": first["source_ratio"],
                "per_car": first["per_car"],
                "text": notice.message,
            }
        )
    return {"items": items, "text": " ".join(i["text"] for i in items)}


def withheld_vehicle_ids(session: Session, owner_id: int) -> set:
    flags = session.scalars(
        select(Flag).where(
            Flag.owner_id == owner_id,
            Flag.status != "withdrawn",
            Flag.tier == "flag",
            Flag.suppressed_by_notice.is_(False),
        )
    )
    return {f.vehicle_id for f in flags if (f.facts or {}).get("value_withheld")}


def value_not_estimated(cars: list) -> dict:
    if not cars:
        return {"cars": [], "text": ""}
    count = len(cars)
    text = (
        f"{count} cars are not in this total: the source may report another unit"
        if count != 1
        else "1 car is not in this total: the source may report another unit"
    )
    return {"cars": cars, "text": text}
