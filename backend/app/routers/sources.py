from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import Owner, TripSource

router = APIRouter()


class SourceIn(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    coverage: Literal["all_movement", "paid_only"]
    priority: int = 100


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
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="source name already exists")
    return shape(source)
