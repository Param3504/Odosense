from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import Owner
from app.notes import RequiredNote
from app.services import rejection_dismissals

router = APIRouter()


class DismissBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    code: str
    vehicle_id: int | None = None
    plate_key: str | None = None
    expected_rows: int
    note: RequiredNote


class NoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: RequiredNote


def _shape(dismissal):
    return {
        "id": dismissal.id,
        "kind": dismissal.kind,
        "code": dismissal.code,
        "vehicle_id": dismissal.vehicle_id,
        "plate_key": dismissal.plate_key,
        "rows_at_decision": dismissal.rows_at_decision,
        "quantity": dismissal.quantity,
        "km": dismissal.km,
        "note": dismissal.note,
        "decided_at": dismissal.decided_at.isoformat(),
        "reversed_at": dismissal.reversed_at.isoformat() if dismissal.reversed_at else None,
        "decision_id": dismissal.decision_id,
    }


@router.post("/upload-rejections/dismiss")
def dismiss(
    body: DismissBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return _shape(rejection_dismissals.dismiss(session, owner, body))


@router.post("/upload-rejections/dismissals/{dismissal_id}/reverse")
def reverse(
    dismissal_id: int,
    body: NoteBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return _shape(rejection_dismissals.reverse(session, owner, dismissal_id, body.note))
