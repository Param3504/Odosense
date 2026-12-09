from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import UNIT_FOR_EFFICIENCY, Owner, Vehicle

router = APIRouter()


@router.get("/vehicles")
def list_vehicles(owner: Owner = Depends(current_owner), session: Session = Depends(get_session)):
    rows = session.scalars(select(Vehicle).where(Vehicle.owner_id == owner.id).order_by(Vehicle.id))
    return [
        {
            "id": v.id,
            "registration": v.registration,
            "model": v.model,
            "energy_type": v.energy_type,
            "energy_unit": UNIT_FOR_EFFICIENCY.get(v.efficiency_unit),
            "baseline_efficiency": v.baseline_efficiency,
            "efficiency_unit": v.efficiency_unit,
        }
        for v in rows
    ]
