from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ingest.parsers import EFFICIENCY_UNITS_FOR_TYPE
from app.models import BaselineConfirmation, EnergyEvent, EnergyNotCounted, UNIT_FOR_EFFICIENCY, Vehicle
from app.services.car_facts import plain


def refuse(session: Session, vehicle: Vehicle, energy_type: str, efficiency_unit: str) -> None:
    if vehicle.energy_type == "hybrid" or energy_type == "hybrid":
        raise HTTPException(
            status_code=422, detail="a hybrid car's fuel type cannot be corrected here or set here"
        )
    loaded = session.scalar(select(func.count()).select_from(EnergyEvent).where(EnergyEvent.vehicle_id == vehicle.id))
    loaded += session.scalar(
        select(func.count()).select_from(EnergyNotCounted).where(EnergyNotCounted.vehicle_id == vehicle.id)
    )
    if loaded:
        raise HTTPException(
            status_code=422,
            detail=(
                "this car already has fills loaded, so its type is not a mistake to correct; "
                "if the car was converted, record an energy type change"
            ),
        )
    confirmed = session.scalars(
        select(BaselineConfirmation).where(BaselineConfirmation.vehicle_id == vehicle.id)
    ).first()
    if confirmed is not None:
        raise HTTPException(
            status_code=422,
            detail=(
                "this car has a confirmed own efficiency figure in the old unit; "
                "remove it first (DELETE /vehicles/{id}/baseline)"
            ),
        )
    allowed = EFFICIENCY_UNITS_FOR_TYPE[energy_type]
    if efficiency_unit not in allowed:
        raise HTTPException(
            status_code=422,
            detail=f"efficiency unit {efficiency_unit} does not fit energy type {energy_type}; use {' or '.join(allowed)}",
        )


def snapshot(vehicle: Vehicle) -> dict:
    return {
        "energy_type": vehicle.energy_type,
        "efficiency_unit": vehicle.efficiency_unit,
        "energy_unit": UNIT_FOR_EFFICIENCY.get(vehicle.efficiency_unit),
        "baseline_efficiency": vehicle.baseline_efficiency,
        "capacity_qty": vehicle.capacity_qty,
    }


def effect(before: dict, after: dict, summary: dict, given_capacity: bool) -> dict:
    capacity = (
        f"capacity {plain(after['capacity_qty'])} {after['energy_unit']}"
        if after["capacity_qty"] is not None
        else "capacity cleared (not given)"
    )
    text = (
        f"Corrected the car's fuel type from {before['energy_type']} ({before['efficiency_unit']}, baseline "
        f"{plain(before['baseline_efficiency'])}) to {after['energy_type']} ({after['efficiency_unit']}, "
        f"baseline {plain(after['baseline_efficiency'])}); {capacity}; "
        f"{summary['flags_added']} flags added, {summary['flags_withdrawn']} withdrawn."
    )
    return {
        "before": before,
        "after": after,
        "capacity_given": given_capacity,
        "flags_added": summary["flags_added"],
        "flags_withdrawn": summary["flags_withdrawn"],
        "text": text,
    }
