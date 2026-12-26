from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import VehicleAlias


def formerly(session: Session, vehicle) -> list:
    rows = session.scalars(
        select(VehicleAlias)
        .where(
            VehicleAlias.vehicle_id == vehicle.id,
            VehicleAlias.kind == "new_registration",
            VehicleAlias.removed_at.is_(None),
        )
        .order_by(VehicleAlias.decided_at.desc(), VehicleAlias.id.desc())
    )
    return [{"alias_id": a.id, "registration": a.typed or a.alias_key, "until": a.effective_on.isoformat()} for a in rows]
