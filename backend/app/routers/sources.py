from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import Owner, TripSource
from app.services import decisions
from app.timeutil import now_ist

router = APIRouter()


class SourceIn(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    coverage: Literal["all_movement", "paid_only"]
    priority: int = 100
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def paid_only_needs_a_note(self):
        if self.coverage == "paid_only" and not (self.note and self.note.strip()):
            raise ValueError("a note is required: say why")
        return self


def shape(source: TripSource) -> dict:
    return {
        "id": source.id,
        "name": source.name,
        "coverage": source.coverage,
        "priority": source.priority,
    }


@router.get("/sources")
def list_sources(owner: Owner = Depends(current_owner), session: Session = Depends(get_session)):
    rows = session.scalars(
        select(TripSource).where(TripSource.owner_id == owner.id).order_by(TripSource.id)
    )
    return [shape(s) for s in rows]


@router.post("/sources", status_code=201)
def create_source(
    body: SourceIn,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    source = TripSource(
        owner_id=owner.id,
        name=body.name.strip(),
        coverage=body.coverage,
        priority=body.priority,
    )
    session.add(source)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="source name already exists")
    text = (
        f"source {source.name} recorded as {source.coverage}, priority {source.priority}; "
        "no trips are read from it until a file uses it"
    )
    decisions.record(
        session,
        owner.id,
        None,
        "source_recorded",
        ("source", source.id, None),
        source.coverage,
        body.note,
        {
            "name": source.name,
            "coverage": source.coverage,
            "priority": source.priority,
            "text": text,
        },
        source.coverage == "paid_only",
        now_ist(),
    )
    session.commit()
    return shape(source)
