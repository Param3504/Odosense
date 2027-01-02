from datetime import timedelta

from sqlalchemy import delete, select

from app.engine.eras import CHANGE_KIND
from app.engine.figures import shown
from app.models import UNIT_FOR_EFFICIENCY, DecisionLog, EnergyEvent, OwnReference, ReferenceProposal, RowConflict
from app.services.action_refusals import refuse

LEAK_WARNING = (
    "If fills are missing from the records, this figure is too good and a real leak would read as normal: "
    "check the records first."
)


def proposal_text(row) -> str:
    unit = row.energy_unit
    percent = shown(abs(row.median_gap_pct) * 100, "percent")
    return (
        f"{row.windows_used} windows in a row used about {percent} percent less than expected. "
        f"Offered: use {shown(row.proposed_efficiency, 'multiple')} km per {unit} as this car's own reference "
        f"instead of the model's {shown(row.model_efficiency, 'multiple')} km per {unit}. "
        f"Headroom now ignored: about {shown(row.headroom_qty, unit)} {unit} per 100 km against the model. "
        f"{LEAK_WARNING} Nothing is applied until you confirm with a note."
    )


def withheld_text(row) -> str:
    return (
        f"{row.windows_used} windows in a row used less than expected, but a fill is held or in question "
        "inside those windows. No reference is offered until that is settled. Nothing is applied."
    )


def reference_text(reference) -> str:
    unit = UNIT_FOR_EFFICIENCY[reference.efficiency_unit]
    return (
        f"This car's confirmed reference is {shown(reference.efficiency, 'multiple')} km per {unit}, "
        f"instead of the model's {shown(reference.model_efficiency_at_set, 'multiple')} km per {unit}. "
        f"Headroom ignored: about {shown(reference.headroom_qty, unit)} {unit} per 100 km against the model. "
        f"{LEAK_WARNING}"
    )


def held_dates(session, vehicle, results, events):
    by_id = {e.id: e for e in events}
    days = [
        by_id[r["energy_event_id"]].occurred_at.date()
        for r in results
        if r.get("held") and r["energy_event_id"] in by_id
    ]
    conflicts = session.scalars(
        select(RowConflict).where(
            RowConflict.vehicle_id == vehicle.id,
            RowConflict.kind == "fill",
            RowConflict.state == "open",
        )
    )
    for conflict in conflicts:
        event = session.get(EnergyEvent, conflict.subject_id)
        if event is not None:
            days.append(event.occurred_at.date())
    return days


def current(session, vehicle_id):
    return session.scalars(select(OwnReference).where(OwnReference.vehicle_id == vehicle_id)).first()


def stored_proposal(session, vehicle_id):
    return session.scalars(
        select(ReferenceProposal).where(ReferenceProposal.vehicle_id == vehicle_id)
    ).first()


def review_due_at(reference, settings):
    base = max(reference.set_at, reference.reviewed_at) if reference.reviewed_at else reference.set_at
    return base + timedelta(days=int(settings.ratio_review_days))


def lapse_overdue(session, vehicle, reference, events, settings, now):
    if reference is None or reference.lapsed_at is not None:
        return
    changed = any(
        getattr(e, "kind", None) == CHANGE_KIND and e.effective_at > reference.set_at for e in events
    )
    corrected = session.scalars(
        select(DecisionLog.id).where(
            DecisionLog.vehicle_id == vehicle.id,
            DecisionLog.kind == "car_type_corrected",
            DecisionLog.decided_at > reference.set_at,
        )
    ).first()
    if changed or corrected is not None:
        reference.lapsed_at = now
        reference.lapse_reason = "car_changed"
        return
    overdue = review_due_at(reference, settings) + timedelta(days=int(settings.ratio_grace_days))
    if now >= overdue:
        reference.lapsed_at = now
        reference.lapse_reason = "review_overdue"


def store_proposal(session, vehicle, proposal, ids, latest):
    session.execute(delete(ReferenceProposal).where(ReferenceProposal.vehicle_id == vehicle.id))
    if proposal is None:
        return
    values = {k: v for k, v in proposal.items() if k != "window_indexes"}
    session.add(
        ReferenceProposal(
            owner_id=vehicle.owner_id,
            vehicle_id=vehicle.id,
            window_ids=[ids[i] for i in proposal["window_indexes"]],
            computed_on=latest,
            **values,
        )
    )


def state_of(reference, proposal, settings, now):
    if reference is not None:
        if reference.lapsed_at is not None:
            return "lapsed"
        return "due" if now >= review_due_at(reference, settings) else "confirmed"
    if proposal is not None:
        return proposal.state
    return "none"


def proposal_shape(proposal):
    if proposal is None:
        return None
    return {
        "state": proposal.state,
        "reason": proposal.reason,
        "energy_unit": proposal.energy_unit,
        "efficiency_unit": proposal.efficiency_unit,
        "measure_point": proposal.measure_point,
        "efficiency": proposal.proposed_efficiency,
        "model_efficiency": proposal.model_efficiency,
        "headroom_qty": proposal.headroom_qty,
        "headroom_qty_shown": shown(proposal.headroom_qty, proposal.energy_unit),
        "median_gap_pct": proposal.median_gap_pct,
        "window_ids": proposal.window_ids,
        "windows_used": proposal.windows_used,
        "computed_on": proposal.computed_on.isoformat() if proposal.computed_on else None,
        "text": proposal_text(proposal) if proposal.state == "offered" else withheld_text(proposal),
    }


def reference_shape(reference, settings):
    if reference is None:
        return None
    return {
        "efficiency": reference.efficiency,
        "efficiency_unit": reference.efficiency_unit,
        "measure_point": reference.measure_point,
        "model_efficiency_at_set": reference.model_efficiency_at_set,
        "headroom_qty": reference.headroom_qty,
        "window_ids": reference.window_ids,
        "set_at": reference.set_at.isoformat(),
        "note": reference.note,
        "reviewed_at": reference.reviewed_at.isoformat() if reference.reviewed_at else None,
        "lapsed_at": reference.lapsed_at.isoformat() if reference.lapsed_at else None,
        "lapse_reason": reference.lapse_reason,
        "text": reference_text(reference),
    }


def shape(session, vehicle, settings, now):
    reference = current(session, vehicle.id)
    proposal = stored_proposal(session, vehicle.id)
    state = state_of(reference, proposal, settings, now)
    due = review_due_at(reference, settings).date().isoformat() if reference is not None else None
    if reference is not None and state in ("lapsed",):
        text = reference_text(reference) + (
            " It stopped applying because the review was not made in time."
            if reference.lapse_reason == "review_overdue"
            else " It stopped applying because the car's type changed."
        )
    elif reference is not None:
        text = reference_text(reference)
        if state == "due":
            text += " A review is due."
    elif proposal is not None:
        text = proposal_shape(proposal)["text"]
    else:
        text = "No reference is offered for this car."
    return {
        "state": state,
        "proposal": proposal_shape(proposal),
        "reference": reference_shape(reference, settings),
        "review_due_on": due,
        "text": text,
    }


def refuse_confirm(vehicle):
    refuse(
        409,
        f"No reference is on offer for {vehicle.registration}, or the figure on offer has moved; reload and look again.",
        reload=True,
    )
