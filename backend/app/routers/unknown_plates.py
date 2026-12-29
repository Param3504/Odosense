from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import Owner
from app.notes import RequiredNote
from app.services import unknown_plates

router = APIRouter()


class AddCarBody(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    model: str
    energy_type: str
    baseline_efficiency: float
    efficiency_unit: str
    odometer_max_km: float | None = None
    capacity: float | None = None


class NoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: RequiredNote


def _shape(plate):
    return {
        "id": plate.id,
        "plate": plate.plate,
        "state": plate.state,
        "reopened": plate.reopened,
        "vehicle_id": plate.vehicle_id,
        "note": plate.note,
        "decided_at": plate.decided_at.isoformat() if plate.decided_at else None,
        "decision_id": plate.decision_id,
    }


@router.post("/unknown-plates/{plate_id}/add-car")
def add_car(
    plate_id: int,
    body: AddCarBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return _shape(unknown_plates.add_car(session, owner, plate_id, body.model_dump(exclude_none=True)))


@router.post("/unknown-plates/{plate_id}/ignore")
def ignore(
    plate_id: int,
    body: NoteBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return _shape(unknown_plates.ignore(session, owner, plate_id, body.note))


@router.post("/unknown-plates/{plate_id}/reverse")
def reverse(
    plate_id: int,
    body: NoteBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return _shape(unknown_plates.reverse(session, owner, plate_id, body.note))
