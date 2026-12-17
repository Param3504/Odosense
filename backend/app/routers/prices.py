from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.db import get_session
from app.models import UNIT_FOR_ENERGY_TYPE, EnergyPrice, Owner, Vehicle
from app.services.rebuild import rebuild
from app.timeutil import now_ist

router = APIRouter()


class PriceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    energy_type: Literal["petrol", "diesel", "cng", "ev"]
    price_per_unit: float = Field(gt=0)
    currency: str = Field(min_length=1, max_length=8)
    effective_from: date
    note: str | None = Field(default=None, max_length=200)


def shape(price: EnergyPrice) -> dict:
    return {
        "id": price.id,
        "energy_type": price.energy_type,
        "unit": price.unit,
        "price_per_unit": price.price_per_unit,
        "currency": price.currency,
        "effective_from": price.effective_from.isoformat(),
        "note": price.note,
        "created_at": price.created_at.isoformat(),
    }


def _rebuild(session: Session, owner: Owner) -> None:
    ids = set(session.scalars(select(Vehicle.id).where(Vehicle.owner_id == owner.id)))
    rebuild(session, owner.id, ids, None, now_ist(), "data_changed", change_note="price changed")


@router.post("/prices", status_code=201)
def add_price(
    body: PriceBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    first = session.scalars(
        select(EnergyPrice).where(EnergyPrice.owner_id == owner.id).order_by(EnergyPrice.id)
    ).first()
    if first is not None and first.currency != body.currency:
        raise HTTPException(
            status_code=422,
            detail=f"one currency per owner: prices are recorded in {first.currency}, not {body.currency}",
        )
    same = session.scalars(
        select(EnergyPrice).where(
            EnergyPrice.owner_id == owner.id,
            EnergyPrice.energy_type == body.energy_type,
            EnergyPrice.effective_from == body.effective_from,
        )
    ).first()
    if same is not None:
        raise HTTPException(
            status_code=409,
            detail=f"a {body.energy_type} price from {body.effective_from.isoformat()} already exists",
        )
    price = EnergyPrice(
        owner_id=owner.id,
        energy_type=body.energy_type,
        unit=UNIT_FOR_ENERGY_TYPE[body.energy_type],
        price_per_unit=body.price_per_unit,
        currency=body.currency,
        effective_from=body.effective_from,
        note=body.note,
        created_at=datetime.now(),
    )
    session.add(price)
    session.commit()
    created = shape(price)
    _rebuild(session, owner)
    return created


@router.get("/prices")
def list_prices(owner: Owner = Depends(current_owner), session: Session = Depends(get_session)):
    rows = session.scalars(
        select(EnergyPrice)
        .where(EnergyPrice.owner_id == owner.id)
        .order_by(EnergyPrice.energy_type, EnergyPrice.effective_from)
    )
    return [shape(p) for p in rows]


@router.delete("/prices/{price_id}", status_code=204)
def delete_price(
    price_id: int,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    price = session.scalars(
        select(EnergyPrice).where(EnergyPrice.id == price_id, EnergyPrice.owner_id == owner.id)
    ).first()
    if price is None:
        raise HTTPException(status_code=404, detail="price not found")
    session.delete(price)
    session.commit()
    _rebuild(session, owner)
    return Response(status_code=204)
