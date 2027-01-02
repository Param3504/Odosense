from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.engine.figures import add_twins
from app.auth import current_owner
from app.config import load_settings
from app.db import get_session
from app.engine.explain import ASSUMED_FULL_REASON, LOW_STATE_LABEL, low_window_text, time_not_stated_label
from app.models import (
    UNIT_FOR_EFFICIENCY,
    BaselineCheck,
    BaselineConfirmation,
    DailyReconciliation,
    DecisionLog,
    DayRevision,
    EnergyEvent,
    EnergyEventResult,
    EnergyNotice,
    EnergyWindow,
    Owner,
    OwnReference,
    ReconciliationInterval,
    SteadyRatio,
    SteadyRatioConfirmation,
    Vehicle,
    VehicleAlias,
)
from app.notes import RequiredNote
from app.registration import registration_key
from app.services import car_facts, decisions, devices, references, registrations, retirement, type_correction
from app.services.action_refusals import refuse
from app.services.rebuild import rebuild, rebuild_with_summary
from app.services.resolution import resolution_effect
from app.timeutil import now_ist

router = APIRouter()

DEFAULT_RANGE_DAYS = 30
REVISIONS_SHOWN = 3


HELD_LABEL = "more than the car can hold"
SETTLING_LABEL = "data may still arrive"


class VehiclePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=500)
    odometer_max_km: float | None = Field(default=None, gt=0)
    capacity_qty: float | None = Field(default=None, gt=0)
    odometer_resolution_km: float | None = Field(default=None, gt=0, le=1000)


class RetireBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retired_on: date
    note: str | None = Field(default=None, max_length=200)


class UnretireBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: RequiredNote | None = None


class IgnoreBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: RequiredNote


class RegistrationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    registration: str = Field(min_length=1, max_length=32)
    effective_on: date
    note: RequiredNote


class RegistrationRemove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: RequiredNote


class SteadyConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: RequiredNote


def shape_steady(session: Session, vehicle: Vehicle) -> dict:
    stored = session.scalars(select(SteadyRatio).where(SteadyRatio.vehicle_id == vehicle.id)).first()
    confirmation = session.scalars(
        select(SteadyRatioConfirmation).where(SteadyRatioConfirmation.vehicle_id == vehicle.id)
    ).first()
    return {
        "status": stored.status if stored else "none",
        "proposed_ratio": stored.proposed_ratio if stored else None,
        "days_used": stored.days_used if stored else 0,
        "stable_share": stored.stable_share if stored else None,
        "computed_on": stored.computed_on.isoformat() if stored and stored.computed_on else None,
        "confirmed_ratio": confirmation.ratio if confirmation else None,
        "confirmed_at": confirmation.confirmed_at.isoformat() if confirmation else None,
        "note": confirmation.note if confirmation else None,
        "proposed_ignored_km_week": stored.proposed_ignored_km_week if stored else None,
        "ignored_km_week": stored.ignored_km_week if stored and confirmation else None,
        "review_state": stored.review_state if stored and confirmation else "none",
        "applying": bool(stored.applying) if stored and confirmation else False,
        "lapses_on": stored.lapses_on.isoformat() if stored and confirmation and stored.lapses_on else None,
        "lapsed_at": confirmation.lapsed_at.isoformat() if confirmation and confirmation.lapsed_at else None,
        "lapse_reason": confirmation.lapse_reason if confirmation else None,
        "reviewed_at": confirmation.reviewed_at.isoformat()
        if confirmation and confirmation.reviewed_at
        else None,
    }


def shape(v: Vehicle) -> dict:
    return {
        "id": v.id,
        "registration": v.registration,
        "model": v.model,
        "energy_type": v.energy_type,
        "energy_unit": UNIT_FOR_EFFICIENCY.get(v.efficiency_unit),
        "baseline_efficiency": v.baseline_efficiency,
        "efficiency_unit": v.efficiency_unit,
        "odometer_max_km": v.odometer_max_km,
        "odometer_resolution_km": v.odometer_resolution_km,
        "capacity_qty": v.capacity_qty,
        "capacity_unit": UNIT_FOR_EFFICIENCY.get(v.efficiency_unit),
        "retired_on": v.retired_on.isoformat() if v.retired_on else None,
    }


def view(session: Session, owner_id: int, v: Vehicle) -> dict:
    body = shape(v)
    body["resolution_effect"] = resolution_effect(
        session, v, load_settings(session, owner_id).resolution_cap_share
    )
    body["fact_changes"] = car_facts.fact_changes(session, v)
    body["formerly"] = registrations.formerly(session, v)
    return body


def owned_vehicle(session: Session, owner: Owner, vehicle_id: int) -> Vehicle:
    vehicle = session.scalars(
        select(Vehicle).where(Vehicle.id == vehicle_id, Vehicle.owner_id == owner.id)
    ).first()
    if vehicle is None:
        raise HTTPException(status_code=404, detail="vehicle not found")
    return vehicle


def shape_revision(r: DayRevision) -> dict:
    return {
        "revised_at": r.revised_at.isoformat(),
        "reason": r.reason,
        "old_state": r.old_state,
        "new_state": r.new_state,
        "old_problem": r.old_problem,
        "new_problem": r.new_problem,
        "old_odo_km": r.old_odo_km,
        "new_odo_km": r.new_odo_km,
        "old_gps_km": r.old_gps_km,
        "new_gps_km": r.new_gps_km,
        "old_unexplained_km": r.old_unexplained_km,
        "new_unexplained_km": r.new_unexplained_km,
        "old_trip_source": r.old_trip_source,
        "new_trip_source": r.new_trip_source,
    }


def shape_day(row: DailyReconciliation, revisions: list) -> dict:
    return {
        "day": row.day.isoformat(),
        "odo_km": row.odo_km,
        "gps_km": row.gps_km,
        "gps_surplus_km": row.gps_surplus_km,
        "unexplained_km": row.unexplained_km,
        "excess_km": row.excess_km,
        "state": row.state,
        "problem": row.problem,
        "reason": row.reason,
        "coverage": row.coverage,
        "odometer_source": row.odometer_source,
        "trip_source": row.trip_source,
        "crosscheck_km": row.crosscheck_km,
        "interval_id": row.interval_id,
        "counts_for_persistence": row.counts_for_persistence,
        "revised_at": row.revised_at.isoformat() if row.revised_at else None,
        "revision_count": row.revision_count,
        "revisions": [shape_revision(r) for r in revisions],
        "energy_state": row.energy_state,
        "energy_window_id": row.energy_window_id,
        "settling": row.settling,
        "settling_label": SETTLING_LABEL if row.settling else None,
        "steady_ratio": row.steady_ratio,
    }


def shape_window(w: EnergyWindow, fills=None) -> dict:
    assumed = list(w.full_assumed_event_ids or [])
    return {
        "full_assumed_event_ids": assumed,
        "less_certain_reason": ASSUMED_FULL_REASON if assumed else None,
        "full_assumed_fills": [fills[i] for i in assumed if fills and i in fills],
        "id": w.id,
        "energy_type": w.energy_type,
        "unit": w.unit,
        "measure_point": w.measure_point,
        "opened_at": w.opened_at.isoformat() if w.opened_at else None,
        "closed_at": w.closed_at.isoformat() if w.closed_at else None,
        "open_basis": w.open_basis,
        "open_day": w.open_day.isoformat(),
        "close_day": w.close_day.isoformat() if w.close_day else None,
        "event_ids": w.event_ids,
        "held_event_ids": w.held_event_ids,
        "used_qty": w.used_qty,
        "distance_km": w.distance_km,
        "uncertainty_km": w.uncertainty_km,
        "boundary_estimated": w.boundary_estimated,
        "boundary_time_stated": w.boundary_time_stated,
        "time_label": None if w.boundary_time_stated else time_not_stated_label(w.boundary_sources),
        "distance_basis": w.distance_basis,
        "expected_qty": w.expected_qty,
        "expected_uncertainty_qty": w.expected_uncertainty_qty,
        "efficiency": w.efficiency,
        "efficiency_unit": w.efficiency_unit,
        "efficiency_source": w.efficiency_source,
        "gap_qty": w.gap_qty,
        "gap_pct": w.gap_pct,
        "is_estimate": w.is_estimate,
        "state": w.state,
        "reason": w.reason,
        "no_distance": w.no_distance,
        "netted_with_id": w.netted_with_id,
        "net_gap_qty": w.net_gap_qty,
        "net_state": w.net_state,
        "estimate_suspect": w.estimate_suspect,
        "revised_at": w.revised_at.isoformat() if w.revised_at else None,
        "revision_count": w.revision_count,
        "previous_state": w.previous_state,
        "previous_gap_qty": w.previous_gap_qty,
        "state_label": LOW_STATE_LABEL if w.state == "low" else None,
        "text": (
            low_window_text(
                w.unit, w.used_qty, w.expected_qty, w.distance_km, w.open_day.isoformat(), w.close_day.isoformat(), w.gap_pct
            )
            if w.state == "low"
            else None
        ),
    }


def shape_interval(row: ReconciliationInterval) -> dict:
    return {
        "id": row.id,
        "start_at": row.start_at.isoformat(),
        "end_at": row.end_at.isoformat(),
        "start_day": row.start_day.isoformat(),
        "end_day": row.end_day.isoformat(),
        "days": row.days,
        "odo_km": row.odo_km,
        "gps_km": row.gps_km,
        "gps_surplus_km": row.gps_surplus_km,
        "unexplained_km": row.unexplained_km,
        "excess_km": row.excess_km,
        "state": row.state,
        "problem": row.problem,
        "reason": row.reason,
        "coverage": row.coverage,
        "odometer_source": row.odometer_source,
        "trip_source": row.trip_source,
        "crosscheck_km": row.crosscheck_km,
        "steady_ratio": row.steady_ratio,
    }


def energy_extras(session: Session, vehicle: Vehicle, from_day, to_day) -> dict:
    windows = list(
        session.scalars(
            select(EnergyWindow)
            .where(EnergyWindow.vehicle_id == vehicle.id)
            .order_by(EnergyWindow.open_day, EnergyWindow.id)
        )
    )
    held = session.execute(
        select(EnergyEventResult, EnergyEvent)
        .join(EnergyEvent, EnergyEvent.id == EnergyEventResult.energy_event_id)
        .where(EnergyEventResult.vehicle_id == vehicle.id, EnergyEventResult.held.is_(True))
        .order_by(EnergyEvent.occurred_at)
    ).all()
    notices = list(
        session.scalars(
            select(EnergyNotice)
            .where(EnergyNotice.vehicle_id == vehicle.id)
            .order_by(EnergyNotice.as_of_day, EnergyNotice.id)
        )
    )
    if to_day is not None:
        windows = [
            w
            for w in windows
            if w.open_day <= to_day and (w.close_day is None or w.close_day >= from_day)
        ]
        held = [(r, e) for r, e in held if from_day <= e.occurred_at.date() <= to_day]
        notices = [n for n in notices if from_day <= n.as_of_day <= to_day]
    unit = UNIT_FOR_EFFICIENCY.get(vehicle.efficiency_unit)
    assumed_ids = {i for w in windows for i in (w.full_assumed_event_ids or [])}
    fills = {
        e.id: {"event_id": e.id, "occurred_at": e.occurred_at.isoformat(), "quantity": e.quantity, "unit": e.unit}
        for e in session.scalars(select(EnergyEvent).where(EnergyEvent.id.in_(assumed_ids)))
    }
    return {
        "energy_windows": [shape_window(w, fills) for w in windows],
        "held_events": [
            {
                "event_id": e.id,
                "occurred_at": e.occurred_at.isoformat(),
                "quantity": r.quantity_used,
                "unit": r.unit,
                "measure_point": e.measure_point,
                "capacity_qty": vehicle.capacity_qty,
                "capacity_effective_qty": r.capacity_effective_qty,
                "capacity_unit": unit,
                "reason": r.held_reason,
                "label": HELD_LABEL,
            }
            for r, e in held
        ],
        "energy_notices": [
            {
                "kind": n.kind,
                "window_ids": n.window_ids,
                "as_of_day": n.as_of_day.isoformat(),
                "unit": n.unit,
                "net_gap_qty": n.net_gap_qty,
            }
            for n in notices
        ],
        "capacity_recorded": vehicle.capacity_qty is not None,
        "energy_reason": "bifuel_baseline_missing" if vehicle.energy_type == "hybrid" else None,
    }


@router.get("/vehicles")
def list_vehicles(owner: Owner = Depends(current_owner), session: Session = Depends(get_session)):
    rows = session.scalars(select(Vehicle).where(Vehicle.owner_id == owner.id).order_by(Vehicle.id))
    return [view(session, owner.id, v) for v in rows]


@router.patch("/vehicles/{vehicle_id}")
def patch_vehicle(
    vehicle_id: int,
    body: VehiclePatch,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    if "capacity_qty" in body.model_fields_set and body.capacity_qty is not None:
        if vehicle.energy_type == "hybrid":
            raise HTTPException(status_code=422, detail="capacity is not accepted for a hybrid car")
    changes = []
    for fact, field, label in car_facts.FACTS:
        if field not in body.model_fields_set:
            continue
        old, new = getattr(vehicle, field), getattr(body, field)
        if old == new:
            continue
        changes.append((fact, field, label, old, new))
    note = body.note.strip() if body.note and body.note.strip() else None
    if note is None and any(car_facts.loosens(fact, old, new) for fact, _, _, old, new in changes):
        raise HTTPException(status_code=422, detail="a note is required: say why")
    if not changes:
        return view(session, owner.id, vehicle)
    now = now_ist()
    share = load_settings(session, owner.id).resolution_cap_share
    before = car_facts.figures(session, vehicle)
    for _, field, _, _, new in changes:
        setattr(vehicle, field, new)
    session.flush()
    try:
        rebuild(
            session,
            owner.id,
            {vehicle.id},
            None,
            now,
            "car_facts_changed",
            change_note=note,
            commit=False,
        )
        after = car_facts.figures(session, vehicle)
        withdrawn = car_facts.withdrawn_by_edit(session, vehicle, now)
        texts = []
        for fact, field, label, old, new in changes:
            if fact == "resolution":
                choice = "cleared" if new is None else "recorded"
                effect = resolution_effect(session, vehicle, share)
                decisions.record(
                    session,
                    owner.id,
                    vehicle.id,
                    "resolution_recorded",
                    ("resolution", vehicle.id, None),
                    choice,
                    note,
                    effect,
                    car_facts.loosens(fact, old, new),
                    now,
                )
                continue
            others = [c[2] for c in changes if c[0] != fact]
            effect = car_facts.effect_for(
                vehicle, fact, label, old, new, before, after, len(withdrawn), others
            )
            texts.append(effect["text"])
            decisions.record(
                session,
                owner.id,
                vehicle.id,
                "car_fact_changed",
                ("car_fact", vehicle.id, None),
                fact,
                note,
                effect,
                effect["loosens"],
                now,
            )
        for flag in withdrawn:
            flag.withdrawn_note = " ".join(texts) or note
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the edit could not be applied; nothing was changed")
    return view(session, owner.id, vehicle)


class TypeCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    energy_type: Literal["petrol", "diesel", "cng", "ev"]
    efficiency_unit: Literal["km/l", "km/kg", "km/kWh"]
    baseline_efficiency: float = Field(gt=0)
    capacity_qty: float | None = Field(default=None, gt=0)
    note: RequiredNote


@router.post("/vehicles/{vehicle_id}/type-correction")
def correct_type(
    vehicle_id: int,
    body: TypeCorrection,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    type_correction.refuse(session, vehicle, body.energy_type, body.efficiency_unit)
    now = now_ist()
    before = type_correction.snapshot(vehicle)
    try:
        vehicle.energy_type = body.energy_type
        vehicle.efficiency_unit = body.efficiency_unit
        vehicle.baseline_efficiency = body.baseline_efficiency
        vehicle.capacity_qty = body.capacity_qty
        session.flush()
        result = rebuild_with_summary(
            session, owner.id, {vehicle.id}, None, now, "car_facts_changed", change_note=body.note, commit=False
        )
        figures = type_correction.effect(
            before, type_correction.snapshot(vehicle), result["summary"], body.capacity_qty is not None
        )
        decisions.record(
            session,
            owner.id,
            vehicle.id,
            "car_type_corrected",
            ("car_type", vehicle.id, None),
            "corrected",
            body.note,
            figures,
            False,
            now,
        )
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the correction could not be applied; nothing was changed")
    return view(session, owner.id, vehicle)


class PrimaryDevice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1, max_length=32)
    device_serial: str = Field(min_length=1, max_length=64)
    note: RequiredNote


@router.post("/vehicles/{vehicle_id}/primary-device")
def name_primary_device(
    vehicle_id: int,
    body: PrimaryDevice,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    return devices.name_primary(session, owner, vehicle, body.source, body.device_serial, body.note)


@router.post("/vehicles/{vehicle_id}/registration")
def record_registration(
    vehicle_id: int,
    body: RegistrationBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    now = now_ist()
    plate = body.registration.strip()
    key = registration_key(plate)
    if not key:
        raise HTTPException(status_code=422, detail="registration has no letters or digits")
    if body.effective_on > now.date():
        raise HTTPException(status_code=422, detail="effective_on cannot be in the future")
    first_day = session.scalar(
        select(func.min(DailyReconciliation.day)).where(DailyReconciliation.vehicle_id == vehicle.id)
    )
    if first_day is not None and body.effective_on < first_day:
        raise HTTPException(
            status_code=422,
            detail=f"effective_on cannot be before the car's first data day, {first_day.isoformat()}",
        )
    if key == vehicle.registration_key:
        raise HTTPException(status_code=409, detail="that is already this car's registration")
    taken = session.scalars(
        select(Vehicle).where(Vehicle.owner_id == owner.id, Vehicle.registration_key == key)
    ).first()
    if taken is not None:
        raise HTTPException(status_code=409, detail=f"{taken.registration} is another car of this fleet")
    alias = session.scalars(
        select(VehicleAlias).where(
            VehicleAlias.owner_id == owner.id,
            VehicleAlias.alias_key == key,
            VehicleAlias.removed_at.is_(None),
        )
    ).first()
    if alias is not None:
        raise HTTPException(status_code=409, detail="that registration is already an alias of a car")
    old_plate = vehicle.registration
    old_key = vehicle.registration_key
    record = session.scalars(
        select(VehicleAlias).where(VehicleAlias.owner_id == owner.id, VehicleAlias.alias_key == old_key)
    ).first()
    if record is None:
        record = VehicleAlias(owner_id=owner.id, alias_key=old_key, created_at=now)
        session.add(record)
    record.vehicle_id = vehicle.id
    record.kind = "new_registration"
    record.effective_on = body.effective_on
    record.note = body.note
    record.decided_at = now
    record.removed_at = None
    record.typed = old_plate
    vehicle.registration = plate
    vehicle.registration_key = key
    try:
        session.flush()
        text = (
            f"new registration {plate} for the car formerly {old_plate}, from {body.effective_on.isoformat()}"
        )
        decisions.record(
            session,
            owner.id,
            vehicle.id,
            "registration_recorded",
            ("registration", record.id, body.effective_on),
            "recorded",
            body.note,
            {
                "old": old_plate,
                "new": plate,
                "effective_on": body.effective_on.isoformat(),
                "text": text,
            },
            False,
            now,
        )
        rebuild(session, owner.id, {vehicle.id}, None, now, "data_changed", commit=False)
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the registration could not be recorded; nothing was changed")
    return view(session, owner.id, vehicle)


@router.delete("/vehicles/{vehicle_id}/registration/{alias_id}")
def remove_registration(
    vehicle_id: int,
    alias_id: int,
    body: RegistrationRemove,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    record = session.scalars(
        select(VehicleAlias).where(
            VehicleAlias.id == alias_id,
            VehicleAlias.owner_id == owner.id,
            VehicleAlias.vehicle_id == vehicle.id,
            VehicleAlias.kind == "new_registration",
        )
    ).first()
    if record is None:
        refuse(404, f"{vehicle.registration} has no such registration record. Nothing was changed.", reload=True)
    if record.removed_at is not None:
        raise HTTPException(status_code=409, detail="that registration record is already removed")
    later = session.scalars(
        select(VehicleAlias).where(
            VehicleAlias.vehicle_id == vehicle.id,
            VehicleAlias.kind == "new_registration",
            VehicleAlias.removed_at.is_(None),
            VehicleAlias.id != record.id,
            VehicleAlias.decided_at > record.decided_at,
        )
    ).first()
    if later is not None:
        raise HTTPException(
            status_code=409, detail="a later registration record depends on this one: remove that first"
        )
    taken = session.scalars(
        select(Vehicle).where(
            Vehicle.owner_id == owner.id,
            Vehicle.registration_key == record.alias_key,
            Vehicle.id != vehicle.id,
        )
    ).first()
    other_alias = session.scalars(
        select(VehicleAlias).where(
            VehicleAlias.owner_id == owner.id,
            VehicleAlias.alias_key == record.alias_key,
            VehicleAlias.id != record.id,
            VehicleAlias.removed_at.is_(None),
        )
    ).first()
    if taken is not None or other_alias is not None:
        raise HTTPException(status_code=409, detail="the old registration now belongs to another car")
    now = now_ist()
    recorded = session.scalars(
        select(DecisionLog)
        .where(
            DecisionLog.owner_id == owner.id,
            DecisionLog.kind == "registration_recorded",
            DecisionLog.item_id == record.id,
        )
        .order_by(DecisionLog.id.desc())
    ).first()
    old_plate = recorded.effect["old"] if recorded is not None else record.alias_key
    new_plate = vehicle.registration
    record.removed_at = now
    vehicle.registration = old_plate
    vehicle.registration_key = record.alias_key
    try:
        session.flush()
        decisions.record(
            session,
            owner.id,
            vehicle.id,
            "registration_removed",
            ("registration", record.id, record.effective_on),
            "removed",
            body.note,
            {
                "old": old_plate,
                "new": new_plate,
                "effective_on": record.effective_on.isoformat(),
                "text": f"removed the new registration {new_plate}; the car is {old_plate} again",
            },
            False,
            now,
        )
        rebuild(session, owner.id, {vehicle.id}, None, now, "data_changed", commit=False)
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the registration could not be removed; nothing was changed")
    return view(session, owner.id, vehicle)


@router.post("/vehicles/{vehicle_id}/retire")
def retire_vehicle(
    vehicle_id: int,
    body: RetireBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    if body.retired_on > now_ist().date():
        raise HTTPException(status_code=422, detail="retired_on cannot be in the future")
    vehicle.retired_on = body.retired_on
    vehicle.retired_note = body.note
    session.commit()
    rebuild(session, owner.id, {vehicle.id}, None, now_ist(), "data_changed")
    return view(session, owner.id, vehicle)


@router.delete("/vehicles/{vehicle_id}/retire")
def unretire_vehicle(
    vehicle_id: int,
    body: UnretireBody | None = None,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    if vehicle.retired_on is None:
        raise HTTPException(status_code=409, detail="car is not retired")
    now = now_ist()
    found = retirement.after_rows(session, vehicle, now.date())
    note = body.note if body is not None else None
    if found is not None and note is None:
        raise HTTPException(status_code=422, detail="a note is required: say why")
    limit = int(load_settings(session, owner.id).max_vehicles)
    live = session.scalar(
        select(func.count())
        .select_from(Vehicle)
        .where(Vehicle.owner_id == owner.id, Vehicle.retired_on.is_(None))
    )
    if live >= limit:
        raise HTTPException(status_code=409, detail=f"fleet limit of {limit} cars reached")
    try:
        effect = retirement.unretire_effect(vehicle, found)
        retired_on = vehicle.retired_on
        decisions.record(
            session,
            owner.id,
            vehicle.id,
            "retirement_reopened",
            ("retirement", vehicle.id, retired_on),
            "unretired",
            note,
            effect,
            False,
            now,
        )
        vehicle.retired_on = None
        vehicle.retired_note = None
        session.flush()
        rebuild(session, owner.id, {vehicle.id}, None, now, "data_changed", commit=False)
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the car could not be put back; nothing was changed")
    return view(session, owner.id, vehicle)


@router.post("/vehicles/{vehicle_id}/retirement-ignore")
def ignore_retirement_rows(
    vehicle_id: int,
    body: IgnoreBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    notice = retirement.ignore(session, owner, vehicle, body.note, now_ist().date())
    return _notice_view(notice)


@router.post("/vehicles/{vehicle_id}/retirement-ignore/reverse")
def reverse_retirement_ignore(
    vehicle_id: int,
    body: IgnoreBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    notice = retirement.reverse_ignore(session, owner, vehicle, body.note, now_ist().date())
    return _notice_view(notice)


def _notice_view(notice) -> dict:
    return {
        "vehicle_id": notice.vehicle_id,
        "retired_on": notice.retired_on.isoformat(),
        "rows_at_decision": notice.rows_at_decision,
        "note": notice.note,
        "decided_at": notice.decided_at.isoformat(),
        "reversed_at": notice.reversed_at.isoformat() if notice.reversed_at else None,
        "decision_id": notice.decision_id,
    }


@router.get("/vehicles/{vehicle_id}/steady-ratio")
def get_steady_ratio(
    vehicle_id: int,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return shape_steady(session, owned_vehicle(session, owner, vehicle_id))


@router.post("/vehicles/{vehicle_id}/steady-ratio")
def confirm_steady_ratio(
    vehicle_id: int,
    body: SteadyConfirm,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    stored = session.scalars(select(SteadyRatio).where(SteadyRatio.vehicle_id == vehicle.id)).first()
    lapsed = session.scalars(
        select(SteadyRatioConfirmation.lapsed_at).where(SteadyRatioConfirmation.vehicle_id == vehicle.id)
    ).first()
    if stored is None or stored.proposed_ratio is None:
        if lapsed is not None:
            raise HTTPException(
                status_code=409, detail="no proposal to confirm: remove the old figure"
            )
        raise HTTPException(status_code=409, detail="no proposal to confirm")
    if stored.status not in ("proposed", "changed") and lapsed is None:
        raise HTTPException(status_code=409, detail="no proposal to confirm")
    now = now_ist()
    existing = session.scalars(
        select(SteadyRatioConfirmation).where(SteadyRatioConfirmation.vehicle_id == vehicle.id)
    ).first()
    note = body.note
    if existing is None:
        session.add(
            SteadyRatioConfirmation(
                owner_id=owner.id,
                vehicle_id=vehicle.id,
                ratio=stored.proposed_ratio,
                confirmed_at=now,
                note=note,
            )
        )
    else:
        existing.ratio = stored.proposed_ratio
        existing.confirmed_at = now
        existing.note = note
        existing.reviewed_at = None
        existing.lapsed_at = None
        existing.lapse_reason = None
    decisions.record(
        session,
        owner.id,
        vehicle.id,
        "ratio_confirmed",
        ("ratio", vehicle.id, None),
        "confirmed",
        note,
        {
            "ratio": stored.proposed_ratio,
            "ratio_pct": round(stored.proposed_ratio * 100, 1),
            "ignored_km_per_week": stored.proposed_ignored_km_week,
        },
        True,
        now,
    )
    session.commit()
    rebuild(
        session, owner.id, {vehicle.id}, None, now, "data_changed", change_note="steady ratio confirmed"
    )
    return shape_steady(session, vehicle)


def shape_baseline(session: Session, vehicle: Vehicle) -> dict:
    stored = session.scalars(select(BaselineCheck).where(BaselineCheck.vehicle_id == vehicle.id)).first()
    confirmation = session.scalars(
        select(BaselineConfirmation).where(BaselineConfirmation.vehicle_id == vehicle.id)
    ).first()
    return {
        "state": stored.state if stored else "none",
        "own_efficiency": stored.own_efficiency if stored else None,
        "model_efficiency": stored.model_efficiency if stored else None,
        "efficiency_unit": stored.efficiency_unit if stored else vehicle.efficiency_unit,
        "worse_share": stored.worse_share if stored else None,
        "windows_used": stored.windows_used if stored else 0,
        "measure_point": stored.measure_point if stored else None,
        "computed_on": stored.computed_on.isoformat() if stored and stored.computed_on else None,
        "confirmed_efficiency": stored.confirmed_efficiency if stored else None,
        "confirmed_at": confirmation.confirmed_at.isoformat() if confirmation else None,
        "note": confirmation.note if confirmation else None,
    }


@router.get("/vehicles/{vehicle_id}/baseline")
def get_baseline(
    vehicle_id: int,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return shape_baseline(session, owned_vehicle(session, owner, vehicle_id))


@router.post("/vehicles/{vehicle_id}/baseline/confirm")
def confirm_baseline(
    vehicle_id: int,
    body: SteadyConfirm,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    stored = session.scalars(select(BaselineCheck).where(BaselineCheck.vehicle_id == vehicle.id)).first()
    if stored is None or stored.state not in ("worse", "confirmed") or stored.own_efficiency is None:
        refuse(
            409,
            f"There is nothing to confirm for {vehicle.registration}: its own efficiency is not worse than the model figure. Nothing was changed.",
        )
    now = now_ist()
    existing = session.scalars(
        select(BaselineConfirmation).where(BaselineConfirmation.vehicle_id == vehicle.id)
    ).first()
    note = body.note
    if existing is None:
        session.add(
            BaselineConfirmation(
                owner_id=owner.id,
                vehicle_id=vehicle.id,
                own_efficiency=stored.own_efficiency,
                efficiency_unit=stored.efficiency_unit,
                confirmed_at=now,
                note=note,
            )
        )
    else:
        existing.own_efficiency = stored.own_efficiency
        existing.efficiency_unit = stored.efficiency_unit
        existing.confirmed_at = now
        existing.note = note
    decisions.record(
        session,
        owner.id,
        vehicle.id,
        "baseline_confirmed",
        ("baseline", vehicle.id, None),
        "confirmed",
        note,
        {"own_efficiency": stored.own_efficiency, "efficiency_unit": stored.efficiency_unit},
        True,
        now,
    )
    session.commit()
    rebuild(session, owner.id, {vehicle.id}, None, now, "data_changed")
    return shape_baseline(session, vehicle)


@router.delete("/vehicles/{vehicle_id}/baseline")
def remove_baseline(
    vehicle_id: int,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    existing = session.scalars(
        select(BaselineConfirmation).where(BaselineConfirmation.vehicle_id == vehicle.id)
    ).first()
    if existing is None:
        refuse(404, f"{vehicle.registration} has no confirmed own efficiency. Nothing was changed.", reload=True)
    now = now_ist()
    decisions.record(
        session,
        owner.id,
        vehicle.id,
        "baseline_removed",
        ("baseline", vehicle.id, None),
        "removed",
        None,
        {"own_efficiency": existing.own_efficiency, "efficiency_unit": existing.efficiency_unit},
        False,
        now,
    )
    session.delete(existing)
    session.commit()
    rebuild(session, owner.id, {vehicle.id}, None, now, "data_changed")
    return shape_baseline(session, vehicle)


class ReferenceConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    efficiency: float = Field(gt=0)
    note: RequiredNote


def _window_states(session: Session, vehicle_id: int) -> dict:
    counts = {}
    for state in session.scalars(
        select(EnergyWindow.state).where(
            EnergyWindow.vehicle_id == vehicle_id, EnergyWindow.closed_at.is_not(None)
        )
    ):
        counts[state] = counts.get(state, 0) + 1
    return counts


def _reference_view(session: Session, owner: Owner, vehicle: Vehicle) -> dict:
    return references.shape(session, vehicle, load_settings(session, owner.id), now_ist())


@router.get("/vehicles/{vehicle_id}/reference")
def get_reference(
    vehicle_id: int,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return _reference_view(session, owner, owned_vehicle(session, owner, vehicle_id))


@router.post("/vehicles/{vehicle_id}/reference/confirm")
def confirm_reference(
    vehicle_id: int,
    body: ReferenceConfirm,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    proposal = references.stored_proposal(session, vehicle.id)
    if proposal is None or proposal.state != "offered" or abs(proposal.proposed_efficiency - body.efficiency) > 1e-6:
        references.refuse_confirm(vehicle)
    now = now_ist()
    existing = references.current(session, vehicle.id)
    before_figure = existing.efficiency if existing is not None else proposal.model_efficiency
    before_source = "previous reference" if existing is not None else "model figure"
    windows_before = _window_states(session, vehicle.id)
    try:
        if existing is None:
            session.add(
                OwnReference(
                    owner_id=owner.id,
                    vehicle_id=vehicle.id,
                    efficiency=proposal.proposed_efficiency,
                    efficiency_unit=proposal.efficiency_unit,
                    measure_point=proposal.measure_point,
                    model_efficiency_at_set=proposal.model_efficiency,
                    headroom_qty=proposal.headroom_qty,
                    window_ids=proposal.window_ids,
                    set_at=now,
                    note=body.note,
                )
            )
        else:
            existing.efficiency = proposal.proposed_efficiency
            existing.efficiency_unit = proposal.efficiency_unit
            existing.measure_point = proposal.measure_point
            existing.model_efficiency_at_set = proposal.model_efficiency
            existing.headroom_qty = proposal.headroom_qty
            existing.window_ids = proposal.window_ids
            existing.set_at = now
            existing.note = body.note
            existing.reviewed_at = None
            existing.lapsed_at = None
            existing.lapse_reason = None
        session.flush()
        result = rebuild_with_summary(
            session, owner.id, {vehicle.id}, None, now, "data_changed", change_note="own reference confirmed", commit=False
        )
        decisions.record(
            session,
            owner.id,
            vehicle.id,
            "reference_confirmed",
            ("reference", vehicle.id, None),
            "confirmed",
            body.note,
            {
                "efficiency": proposal.proposed_efficiency,
                "efficiency_unit": proposal.efficiency_unit,
                "energy_unit": proposal.energy_unit,
                "before_efficiency": before_figure,
                "before_source": before_source,
                "headroom_qty": proposal.headroom_qty,
                "windows_before": windows_before,
                "windows_after": _window_states(session, vehicle.id),
                "flags_added": result["summary"]["flags_added"],
                "flags_withdrawn": result["summary"]["flags_withdrawn"],
            },
            True,
            now,
        )
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the reference could not be applied; nothing was changed")
    return _reference_view(session, owner, vehicle)


@router.post("/vehicles/{vehicle_id}/reference/review")
def review_reference(
    vehicle_id: int,
    body: SteadyConfirm,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    reference = references.current(session, vehicle.id)
    shown_state = references.shape(session, vehicle, load_settings(session, owner.id), now_ist())["state"]
    if reference is None:
        refuse(409, f"{vehicle.registration} has no confirmed reference to review. Nothing was changed.")
    if shown_state == "lapsed":
        refuse(
            409,
            f"The reference of {vehicle.registration} has lapsed; confirm a fresh offer or remove it. Nothing was changed.",
        )
    if shown_state != "due":
        refuse(409, f"The review of the reference of {vehicle.registration} is not due. Nothing was changed.")
    now = now_ist()
    reference.reviewed_at = now
    decisions.record(
        session,
        owner.id,
        vehicle.id,
        "reference_reviewed",
        ("reference", vehicle.id, None),
        "reviewed",
        body.note,
        {
            "efficiency": reference.efficiency,
            "efficiency_unit": reference.efficiency_unit,
            "energy_unit": references_unit(reference),
            "headroom_qty": reference.headroom_qty,
        },
        True,
        now,
    )
    session.commit()
    rebuild(session, owner.id, {vehicle.id}, None, now, "data_changed", change_note="own reference reviewed")
    return _reference_view(session, owner, vehicle)


def references_unit(reference) -> str:
    return UNIT_FOR_EFFICIENCY[reference.efficiency_unit]


@router.delete("/vehicles/{vehicle_id}/reference")
def remove_reference(
    vehicle_id: int,
    body: SteadyConfirm,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    existing = references.current(session, vehicle.id)
    if existing is None:
        refuse(404, f"{vehicle.registration} has no confirmed reference. Nothing was changed.", reload=True)
    now = now_ist()
    windows_before = _window_states(session, vehicle.id)
    try:
        decisions.record(
            session,
            owner.id,
            vehicle.id,
            "reference_removed",
            ("reference", vehicle.id, None),
            "removed",
            body.note,
            {
                "efficiency": existing.efficiency,
                "efficiency_unit": existing.efficiency_unit,
                "energy_unit": references_unit(existing),
                "headroom_qty": existing.headroom_qty,
                "windows_before": windows_before,
            },
            False,
            now,
        )
        session.delete(existing)
        session.flush()
        rebuild_with_summary(
            session, owner.id, {vehicle.id}, None, now, "data_changed", change_note="own reference removed", commit=False
        )
        session.commit()
    except Exception:
        session.rollback()
        raise HTTPException(status_code=500, detail="the reference could not be removed; nothing was changed")
    return _reference_view(session, owner, vehicle)


@router.post("/vehicles/{vehicle_id}/steady-ratio/review")
def review_steady_ratio(
    vehicle_id: int,
    body: SteadyConfirm,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    stored = session.scalars(select(SteadyRatio).where(SteadyRatio.vehicle_id == vehicle.id)).first()
    confirmation = session.scalars(
        select(SteadyRatioConfirmation).where(SteadyRatioConfirmation.vehicle_id == vehicle.id)
    ).first()
    if confirmation is None or stored is None:
        refuse(409, f"{vehicle.registration} has no confirmed steady ratio to review. Nothing was changed.")
    if stored.review_state == "outside_band":
        refuse(
            409,
            f"The steady ratio of {vehicle.registration} moved: confirm the new figure or remove the old one. Nothing was changed.",
        )
    if stored.review_state not in ("due", "overdue"):
        refuse(409, f"The review of the steady ratio of {vehicle.registration} is not due. Nothing was changed.")
    now = now_ist()
    confirmation.reviewed_at = now
    confirmation.lapsed_at = None
    confirmation.lapse_reason = None
    decisions.record(
        session,
        owner.id,
        vehicle.id,
        "ratio_reviewed",
        ("ratio", vehicle.id, None),
        "reviewed",
        body.note,
        {
            "ratio": confirmation.ratio,
            "ratio_pct": round(confirmation.ratio * 100, 1),
            "ignored_km_per_week": stored.ignored_km_week,
        },
        True,
        now,
    )
    session.commit()
    rebuild(
        session, owner.id, {vehicle.id}, None, now, "data_changed", change_note="steady ratio reviewed"
    )
    return shape_steady(session, vehicle)


@router.delete("/vehicles/{vehicle_id}/steady-ratio")
def remove_steady_ratio(
    vehicle_id: int,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    existing = session.scalars(
        select(SteadyRatioConfirmation).where(SteadyRatioConfirmation.vehicle_id == vehicle.id)
    ).first()
    if existing is None:
        refuse(404, f"{vehicle.registration} has no confirmed steady ratio. Nothing was changed.", reload=True)
    now = now_ist()
    stored = session.scalars(select(SteadyRatio).where(SteadyRatio.vehicle_id == vehicle.id)).first()
    decisions.record(
        session,
        owner.id,
        vehicle.id,
        "ratio_removed",
        ("ratio", vehicle.id, None),
        "removed",
        None,
        {
            "ratio": existing.ratio,
            "ratio_pct": round(existing.ratio * 100, 1),
            "ignored_km_per_week": stored.ignored_km_week if stored else None,
        },
        False,
        now,
    )
    session.delete(existing)
    session.commit()
    rebuild(
        session,
        owner.id,
        {vehicle.id},
        None,
        now,
        "data_changed",
        change_note="steady ratio removed",
    )
    return shape_steady(session, vehicle)


@router.get("/vehicles/{vehicle_id}/days")
def vehicle_days(
    vehicle_id: int,
    from_day: date | None = Query(default=None, alias="from"),
    to_day: date | None = Query(default=None, alias="to"),
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    vehicle = owned_vehicle(session, owner, vehicle_id)
    if to_day is None:
        to_day = session.scalar(
            select(func.max(DailyReconciliation.day)).where(
                DailyReconciliation.vehicle_id == vehicle.id
            )
        )
    if from_day is None and to_day is not None:
        from_day = to_day - timedelta(days=DEFAULT_RANGE_DAYS - 1)
    extras = energy_extras(session, vehicle, from_day, to_day)
    if to_day is None:
        return add_twins({"days": [], "intervals": [], **extras})
    rows = list(
        session.scalars(
            select(DailyReconciliation)
            .where(
                DailyReconciliation.vehicle_id == vehicle.id,
                DailyReconciliation.day >= from_day,
                DailyReconciliation.day <= to_day,
            )
            .order_by(DailyReconciliation.day)
        )
    )
    revisions = {}
    for r in session.scalars(
        select(DayRevision)
        .where(
            DayRevision.vehicle_id == vehicle.id,
            DayRevision.day >= from_day,
            DayRevision.day <= to_day,
        )
        .order_by(DayRevision.revised_at.desc(), DayRevision.id.desc())
    ):
        bucket = revisions.setdefault(r.day, [])
        if len(bucket) < REVISIONS_SHOWN:
            bucket.append(r)
    intervals = session.scalars(
        select(ReconciliationInterval)
        .where(
            ReconciliationInterval.vehicle_id == vehicle.id,
            ReconciliationInterval.end_day >= from_day,
            ReconciliationInterval.start_day <= to_day,
        )
        .order_by(ReconciliationInterval.start_day)
    )
    return add_twins(
        {
            "days": [shape_day(row, revisions.get(row.day, [])) for row in rows],
            "intervals": [shape_interval(i) for i in intervals],
            **extras,
        }
    )
