from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    UNIT_FOR_EFFICIENCY,
    DailyReconciliation,
    DecisionLog,
    EnergyEvent,
    EnergyEventResult,
    Flag,
)

FACTS = (
    ("capacity", "capacity_qty", "capacity"),
    ("odometer_max", "odometer_max_km", "odometer maximum"),
    ("resolution", "odometer_resolution_km", "odometer resolution"),
)
HELD_REASONS = ("over_capacity", "cluster_over_capacity", "far_above_own_fills")
FILLS_SHOWN = 20


def plain(value) -> str:
    rounded = round(float(value), 2)
    return str(int(rounded)) if rounded == int(rounded) else str(rounded)


def unit_for(vehicle, fact):
    if fact == "capacity":
        return UNIT_FOR_EFFICIENCY.get(vehicle.efficiency_unit)
    return "km"


def loosens(fact, before, after) -> bool:
    if fact == "capacity":
        return before is not None and (after is None or after > before)
    return after is not None and (before is None or after > before)


def figures(session: Session, vehicle) -> dict:
    fills = session.execute(
        select(EnergyEventResult, EnergyEvent)
        .join(EnergyEvent, EnergyEvent.id == EnergyEventResult.energy_event_id)
        .where(
            EnergyEventResult.vehicle_id == vehicle.id,
            EnergyEventResult.held.is_(True),
            EnergyEventResult.held_reason.in_(HELD_REASONS),
            EnergyEventResult.reviewed.is_(None),
        )
        .order_by(EnergyEvent.occurred_at, EnergyEvent.id)
    ).all()
    problem = session.scalar(
        select(func.count())
        .select_from(DailyReconciliation)
        .where(
            DailyReconciliation.vehicle_id == vehicle.id,
            DailyReconciliation.problem == "odometer_backward",
        )
    )
    wrap = session.scalar(
        select(func.count())
        .select_from(DailyReconciliation)
        .where(
            DailyReconciliation.vehicle_id == vehicle.id,
            DailyReconciliation.reason == "odometer_wrap",
        )
    )
    open_flags = session.scalar(
        select(func.count())
        .select_from(Flag)
        .where(Flag.vehicle_id == vehicle.id, Flag.status == "open")
    )
    return {
        "fills": [
            {
                "energy_event_id": e.id,
                "occurred_at": e.occurred_at.isoformat(),
                "quantity": r.quantity_used,
                "unit": r.unit,
            }
            for r, e in fills
        ],
        "odometer_problem_days": problem,
        "odometer_wrap_days": wrap,
        "open_flags": open_flags,
    }


def _fill_group(fills, vehicle):
    unit = fills[0]["unit"] if fills else UNIT_FOR_EFFICIENCY.get(vehicle.efficiency_unit)
    return {
        "fills": fills[:FILLS_SHOWN],
        "fill_count": len(fills),
        "fill_quantity": round(sum(f["quantity"] for f in fills), 2),
        "fill_unit": unit,
    }


def _summary(figs):
    return {
        "held_fill_count": len(figs["fills"]),
        "held_fill_quantity": round(sum(f["quantity"] for f in figs["fills"]), 2),
        "odometer_problem_days": figs["odometer_problem_days"],
        "odometer_wrap_days": figs["odometer_wrap_days"],
        "open_flags": figs["open_flags"],
    }


def withdrawn_by_edit(session: Session, vehicle, now) -> list:
    return list(
        session.scalars(
            select(Flag).where(
                Flag.vehicle_id == vehicle.id,
                Flag.status == "withdrawn",
                Flag.withdrawn_reason == "car_facts_changed",
                Flag.withdrawn_at == now,
            )
        )
    )


def _plural(count, word):
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _head(fact, label, before, after, unit):
    if before is None:
        return f"{label} set to {plain(after)} {unit}"
    if after is None:
        return f"{label} cleared (was {plain(before)} {unit})"
    word = "raised" if after > before else "lowered"
    return f"{label} {word} from {plain(before)} {unit} to {plain(after)} {unit}"


def effect_for(vehicle, fact, label, before, after, before_figs, after_figs, withdrawn, others):
    unit = unit_for(vehicle, fact)
    before_ids = {f["energy_event_id"] for f in before_figs["fills"]}
    after_ids = {f["energy_event_id"] for f in after_figs["fills"]}
    released = _fill_group([f for f in before_figs["fills"] if f["energy_event_id"] not in after_ids], vehicle)
    newly = _fill_group([f for f in after_figs["fills"] if f["energy_event_id"] not in before_ids], vehicle)
    released["problem_days_to_wrap"] = max(
        0, before_figs["odometer_problem_days"] - after_figs["odometer_problem_days"]
    )
    released["wrap_days_to_problem"] = max(
        0, after_figs["odometer_problem_days"] - before_figs["odometer_problem_days"]
    )
    released["flags_withdrawn"] = withdrawn
    released["flags_raised"] = max(0, after_figs["open_flags"] - (before_figs["open_flags"] - withdrawn))
    parts = []
    if released["fill_count"]:
        parts.append(
            f"releases {_plural(released['fill_count'], 'held fill')}, "
            f"{plain(released['fill_quantity'])} {released['fill_unit']}"
        )
    if newly["fill_count"]:
        parts.append(
            f"now holds {_plural(newly['fill_count'], 'fill')}, "
            f"{plain(newly['fill_quantity'])} {newly['fill_unit']}"
        )
    if released["problem_days_to_wrap"]:
        n = released["problem_days_to_wrap"]
        parts.append(f"{_plural(n, 'odometer problem day')} {'becomes' if n == 1 else 'become'} a wrap")
    if released["wrap_days_to_problem"]:
        n = released["wrap_days_to_problem"]
        parts.append(f"{_plural(n, 'odometer wrap day')} {'becomes' if n == 1 else 'become'} a problem")
    if withdrawn:
        parts.append(f"{_plural(withdrawn, 'flag')} withdrawn")
    if released["flags_raised"]:
        parts.append(f"{_plural(released['flags_raised'], 'flag')} raised")
    head = _head(fact, label, before, after, unit)
    tail = "; ".join(parts) if parts else "no held fill, odometer day or flag changed"
    text = f"{head}: {tail}"
    if others:
        text += f" (edited in the same request as {', '.join(others)}, so the figures cover both)"
    return {
        "fact": fact,
        "before": before,
        "after": after,
        "unit": unit,
        "loosens": loosens(fact, before, after),
        "released": released,
        "newly_held": newly,
        "before_figures": _summary(before_figs),
        "after_figures": _summary(after_figs),
        "text": text + ".",
    }


def fact_changes(session: Session, vehicle) -> list:
    rows = []
    for fact, field, label in FACTS:
        kind = "resolution_recorded" if fact == "resolution" else "car_fact_changed"
        query = select(DecisionLog).where(
            DecisionLog.owner_id == vehicle.owner_id,
            DecisionLog.vehicle_id == vehicle.id,
            DecisionLog.kind == kind,
        )
        if fact != "resolution":
            query = query.where(DecisionLog.choice == fact)
        last = session.scalars(query.order_by(DecisionLog.id.desc())).first()
        rows.append(
            {
                "fact": fact,
                "value": getattr(vehicle, field),
                "unit": unit_for(vehicle, fact),
                "changed_on": last.decided_at.date().isoformat() if last else None,
                "note": last.note if last else None,
            }
        )
    return rows
