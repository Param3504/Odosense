from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.services.action_refusals import item, item_words, not_found, refuse
from app.auth import current_owner
from app.db import get_session
from app.engine.explain import held_check_text, withdrawn_reason_text
from app.models import DailyReconciliation, Flag, FleetNotice, Owner, Vehicle
from app.config import load_settings
from app.services import decisions, flag_history
from app.services.checked import checked_figure, figure_unit, since_check_row
from app.timeutil import now_ist

router = APIRouter()


def shape_flag(flag: Flag, registration: str, detail: bool = False, settings=None, history=None) -> dict:
    energy = None
    if flag.unexplained_energy is not None:
        energy = {"value": flag.unexplained_energy, "unit": flag.energy_unit}
    shaped = {
        "id": flag.id,
        "vehicle_id": flag.vehicle_id,
        "registration": registration,
        "kind": flag.kind,
        "tier": flag.tier,
        "promoted_at": flag.promoted_at.isoformat() if flag.promoted_at else None,
        "promotion_reason": flag.promotion_reason,
        "status": flag.status,
        "first_as_of": flag.first_as_of.isoformat(),
        "last_as_of": flag.last_as_of.isoformat(),
        "unexplained_km": flag.unexplained_km,
        "unexplained_energy": energy,
        "explanation": flag.explanation,
        "suppressed_by_notice": flag.suppressed_by_notice,
        "held_state": flag.held_state,
        "withdrawn_at": flag.withdrawn_at.isoformat() if flag.withdrawn_at else None,
        "withdrawn_reason": flag.withdrawn_reason,
        "withdrawn_reason_text": withdrawn_reason_text(flag.withdrawn_reason),
        "withdrawn_note": flag.withdrawn_note,
        "checked_at": flag.checked_at.isoformat() if flag.checked_at else None,
        "checked_note": flag.checked_note,
    }
    if history is not None:
        shaped.update(history)
    if settings is not None:
        shaped["since_check"] = since_check_row(flag, settings)
    if flag.estimated_value is not None:
        shaped.update(
            estimated_value=flag.estimated_value,
            value_currency=flag.value_currency,
            value_basis=flag.value_basis,
        )
    if detail:
        shaped.update(
            facts=flag.facts,
            evidence_days=flag.evidence_days,
            evidence_windows=flag.evidence_windows,
            evidence_events=flag.evidence_events,
            follows_flag_id=flag.follows_flag_id,
            superseded_by_id=flag.superseded_by_id,
            checked_through=flag.checked_through.isoformat() if flag.checked_through else None,
        )
    return shaped


def _registrations(session, owner_id):
    rows = session.execute(
        select(Vehicle.id, Vehicle.registration).where(Vehicle.owner_id == owner_id)
    )
    return {vehicle_id: registration for vehicle_id, registration in rows}


@router.get("/flags")
def list_flags(
    vehicle_id: int | None = None,
    kind: str | None = None,
    status: str | None = None,
    held: bool | None = None,
    tier: str | None = None,
    from_: date | None = Query(default=None, alias="from"),
    to: date | None = None,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    query = select(Flag).where(Flag.owner_id == owner.id)
    if vehicle_id is not None:
        query = query.where(Flag.vehicle_id == vehicle_id)
    if kind is not None:
        query = query.where(Flag.kind == kind)
    if status is not None:
        query = query.where(Flag.status == status)
    if held is not None:
        query = query.where(Flag.suppressed_by_notice.is_(held))
    if tier is not None:
        query = query.where(Flag.tier == tier)
    if from_ is not None:
        query = query.where(Flag.last_as_of >= from_)
    if to is not None:
        query = query.where(Flag.first_as_of <= to)
    query = query.order_by(Flag.last_as_of.desc(), Flag.id.desc())
    registrations = _registrations(session, owner.id)
    settings = load_settings(session, owner.id)
    flags = list(session.scalars(query))
    histories = flag_history.summaries(session, flags)
    return [
        shape_flag(f, registrations.get(f.vehicle_id, ""), settings=settings, history=histories[f.id])
        for f in flags
    ]


def owned_flag(session: Session, owner: Owner, flag_id: int) -> Flag:
    flag = session.scalars(
        select(Flag).where(Flag.id == flag_id, Flag.owner_id == owner.id)
    ).first()
    if flag is None:
        not_found()
    return flag


@router.get("/flags/{flag_id}")
def get_flag(
    flag_id: int,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    flag = owned_flag(session, owner, flag_id)
    registrations = _registrations(session, owner.id)
    return shape_flag(
        flag,
        registrations.get(flag.vehicle_id, ""),
        detail=True,
        settings=load_settings(session, owner.id),
        history=flag_history.summaries(session, [flag])[flag.id],
    )


class CheckBody(BaseModel):
    note: str = Field(min_length=1, max_length=500)


@router.post("/flags/{flag_id}/check")
def check_flag(
    flag_id: int,
    body: CheckBody,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    flag = owned_flag(session, owner, flag_id)
    if not body.note.strip():
        raise HTTPException(status_code=422, detail="note must not be empty")
    if flag.status == "withdrawn":
        refuse(
            409,
            f"{item_words(session, 'flag', flag)} was already withdrawn, so it cannot be checked; "
            "nothing was changed; reload.",
            [item(session, "flag", flag, "already withdrawn")],
            reload=True,
        )
    now = now_ist()
    flag.checked_at = now
    flag.checked_note = body.note
    flag.checked_through = flag.last_as_of
    flag.checked_unexplained_km = flag.unexplained_km
    flag.checked_unexplained_energy = flag.unexplained_energy
    flag.since_check_value = 0.0 if checked_figure(flag) is not None else None
    flag.since_check_unit = figure_unit(flag) if checked_figure(flag) is not None else None
    decisions.record(
        session,
        owner.id,
        flag.vehicle_id,
        "flag_checked",
        ("flag", flag.id, flag.last_as_of),
        "checked",
        body.note,
        {
            "flag_kind": flag.kind,
            "unexplained_km": flag.unexplained_km,
            "unexplained_energy": flag.unexplained_energy,
            "energy_unit": flag.energy_unit,
            "checked_through": flag.last_as_of.isoformat(),
        },
        True,
        now,
    )
    session.commit()
    registrations = _registrations(session, owner.id)
    return shape_flag(
        flag, registrations.get(flag.vehicle_id, ""), detail=True, settings=load_settings(session, owner.id)
    )


def _car_checks(notice: FleetNotice, registrations: dict) -> list:
    checks = []
    for entry in notice.car_checks or []:
        checks.append(
            {
                "vehicle_id": entry["vehicle_id"],
                "registration": registrations.get(entry["vehicle_id"], ""),
                "odo_km": entry["odo_km"],
                "usual_day_km": entry["usual_day_km"],
                "multiple": entry["multiple"],
                "high": entry["high"],
                "text": held_check_text(entry),
            }
        )
    checks.sort(key=lambda c: (c["high"] is not True, c["vehicle_id"]))
    return checks


def notice_rows(session: Session, owner: Owner, from_: date | None, to: date | None) -> list:
    query = select(FleetNotice).where(FleetNotice.owner_id == owner.id, FleetNotice.problem != "source_unit")
    if from_ is not None:
        query = query.where(FleetNotice.day >= from_)
    if to is not None:
        query = query.where(FleetNotice.day <= to)
    notices = list(session.scalars(query.order_by(FleetNotice.day, FleetNotice.id)))
    latest = session.scalar(
        select(func.max(DailyReconciliation.day)).where(DailyReconciliation.owner_id == owner.id)
    )
    all_notices = list(
        session.scalars(
            select(FleetNotice).where(FleetNotice.owner_id == owner.id, FleetNotice.problem != "source_unit")
        )
    )
    run_end = {}
    for n in all_notices:
        key = (n.kind, n.problem, n.run_start)
        run_end[key] = max(run_end.get(key, n.day), n.day)
    held = list(
        session.scalars(
            select(Flag).where(Flag.owner_id == owner.id, Flag.suppressed_by_notice.is_(True))
        )
    )
    registrations = _registrations(session, owner.id)
    result = []
    for n in notices:
        flags = []
        if n.kind == "notice":
            flags = [
                f.id
                for f in held
                if f.vehicle_id in n.vehicle_ids
                and f.window_start <= n.day <= max(f.window_end, f.last_as_of)
            ]
        result.append(
            {
                "day": n.day.isoformat(),
                "problem": n.problem,
                "kind": n.kind,
                "vehicle_ids": n.vehicle_ids,
                "cars_affected": n.cars_affected,
                "cars_assessed": n.cars_assessed,
                "run_start": n.run_start.isoformat(),
                "run_days": n.run_days,
                "standing": n.standing,
                "open": run_end[(n.kind, n.problem, n.run_start)] == n.day and n.day == latest,
                "message": n.message,
                "held_flags": flags,
                "car_checks": _car_checks(n, registrations),
            }
        )
    return result


@router.get("/fleet/notices")
def list_notices(
    from_: date | None = Query(default=None, alias="from"),
    to: date | None = None,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return notice_rows(session, owner, from_, to)
