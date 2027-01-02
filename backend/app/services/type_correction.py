from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ingest.parsers import EFFICIENCY_UNITS_FOR_TYPE
from app.models import BaselineConfirmation, EnergyEvent, EnergyNotCounted, UNIT_FOR_EFFICIENCY, Vehicle
from app.engine.figures import exact
from app.services.action_refusals import refuse as refused


def refuse(session: Session, vehicle: Vehicle, energy_type: str, efficiency_unit: str) -> None:
    if vehicle.energy_type == "hybrid" or energy_type == "hybrid":
        refused(
            422,
            f"The fuel type of {vehicle.registration} cannot be corrected here or set here: a hybrid car's fuel type is not handled by this form. Nothing was changed.",
        )
    loaded = session.scalar(select(func.count()).select_from(EnergyEvent).where(EnergyEvent.vehicle_id == vehicle.id))
    loaded += session.scalar(
        select(func.count()).select_from(EnergyNotCounted).where(EnergyNotCounted.vehicle_id == vehicle.id)
    )
    if loaded:
        refused(
            422,
            f"{vehicle.registration} already has fills loaded, so its type is not a mistake to correct; "
            "if the car was converted, record an energy type change. Nothing was changed.",
        )
    confirmed = session.scalars(
        select(BaselineConfirmation).where(BaselineConfirmation.vehicle_id == vehicle.id)
    ).first()
    if confirmed is not None:
        refused(
            422,
            f"{vehicle.registration} has a confirmed own efficiency figure in the old unit; "
            "remove it first. Nothing was changed.",
        )
    allowed = EFFICIENCY_UNITS_FOR_TYPE[energy_type]
    if efficiency_unit not in allowed:
        refused(
            422,
            f"The efficiency unit {efficiency_unit} does not fit energy type {energy_type} for {vehicle.registration}; "
            f"use {' or '.join(allowed)}. Nothing was changed.",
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
        f"capacity {exact(after['capacity_qty'])} {after['energy_unit']}"
        if after["capacity_qty"] is not None
        else "capacity cleared (not given)"
    )
    text = (
        f"Corrected the car's fuel type from {before['energy_type']} ({before['efficiency_unit']}, baseline "
        f"{exact(before['baseline_efficiency'])}) to {after['energy_type']} ({after['efficiency_unit']}, "
        f"baseline {exact(after['baseline_efficiency'])}); {capacity}; "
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
