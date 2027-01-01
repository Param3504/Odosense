from fastapi import APIRouter, Depends
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import Owner
from app.notes import RequiredNote
from app.services import conflicts

router = APIRouter()


class KeepBody(BaseModel):
    note: str | None = None


class NoteBody(BaseModel):
    note: RequiredNote


class GroupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["reading", "trip", "fill"]
    fields: list[str] = Field(min_length=1)
    upload_id: int
    vehicle_id: int | None = None
    unit: str | None = None
    expected: int


class BulkKeepBody(GroupBody):
    note: str | None = None


class BulkUseBody(GroupBody):
    note: RequiredNote
    leave_out: list[int] = Field(default_factory=list)


class BulkReverseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batch_id: int
    expected: int
    note: RequiredNote


def _shape(conflict):
    return {
        "id": conflict.id,
        "state": conflict.state,
        "note": conflict.note,
        "decided_at": conflict.decided_at.isoformat() if conflict.decided_at else None,
        "decision_id": conflict.decision_id,
    }


@router.post("/row-conflicts/bulk/keep")
def bulk_keep(
    body: BulkKeepBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return conflicts.bulk_keep(session, owner, body)


@router.post("/row-conflicts/bulk/use")
def bulk_use(
    body: BulkUseBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return conflicts.bulk_use(session, owner, body)


@router.post("/row-conflicts/bulk/reverse")
def bulk_reverse(
    body: BulkReverseBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return conflicts.bulk_reverse(session, owner, body)


@router.post("/row-conflicts/{conflict_id}/keep")
def keep(
    conflict_id: int,
    body: KeepBody | None = None,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return _shape(conflicts.keep(session, owner, conflict_id, body.note if body else None))


@router.post("/row-conflicts/{conflict_id}/use")
def use(
    conflict_id: int,
    body: NoteBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return _shape(conflicts.use(session, owner, conflict_id, body.note))


@router.post("/row-conflicts/{conflict_id}/reverse")
def reverse(
    conflict_id: int,
    body: NoteBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return _shape(conflicts.reverse(session, owner, conflict_id, body.note))
