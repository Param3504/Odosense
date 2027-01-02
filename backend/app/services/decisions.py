from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.engine.figures import exact, shown
from app.models import DecisionLog
from app.services.holds import _odometer_km

FIGURE_RULE = 2

FAMILY = {
    "ratio_removed": "ratio_confirmed",
    "baseline_removed": "baseline_confirmed",
    "odometer_reset_removed": "odometer_reset_recorded",
    "registration_removed": "registration_recorded",
    "reference_removed": "reference_confirmed",
}
ALSO_REVERSED = {"ratio_removed": ("ratio_reviewed",), "reference_removed": ("reference_reviewed",)}
NEVER_REVERSES = (
    "ratio_reviewed",
    "reference_reviewed",
    "car_fact_changed",
    "source_recorded",
    "setting_changed",
    "car_type_corrected",
    "primary_device",
    "energy_time_meaning",
    "starting_values_reviewed",
)

CORRECTION_KINDS = ("fill_review", "fill_odometer_review", "fill_time_review", "reading_review", "fill_full_review")

DECISION_ENDPOINTS = {
    ("POST", "/trips/{trip_id}/review"): ("trip_review",),
    ("POST", "/energy-events/{event_id}/review"): ("fill_review",),
    ("POST", "/energy-events/{event_id}/odometer"): ("fill_odometer_review",),
    ("POST", "/energy-events/{event_id}/time"): ("fill_time_review",),
    ("POST", "/energy-events/{event_id}/full"): ("fill_full_review",),
    ("POST", "/odometer-readings/{reading_id}/review"): ("reading_review",),
    ("POST", "/registration-matches/{match_id}"): ("registration_match",),
    ("POST", "/registration-matches/decide"): ("registration_match",),
    ("POST", "/flags/{flag_id}/check"): ("flag_checked",),
    ("POST", "/vehicles/{vehicle_id}/steady-ratio"): ("ratio_confirmed",),
    ("POST", "/vehicles/{vehicle_id}/steady-ratio/review"): ("ratio_reviewed",),
    ("DELETE", "/vehicles/{vehicle_id}/steady-ratio"): ("ratio_removed",),
    ("POST", "/vehicles/{vehicle_id}/reference/confirm"): ("reference_confirmed",),
    ("POST", "/vehicles/{vehicle_id}/reference/review"): ("reference_reviewed",),
    ("DELETE", "/vehicles/{vehicle_id}/reference"): ("reference_removed",),
    ("POST", "/vehicles/{vehicle_id}/baseline/confirm"): ("baseline_confirmed",),
    ("DELETE", "/vehicles/{vehicle_id}/baseline"): ("baseline_removed",),
    ("PATCH", "/vehicles/{vehicle_id}"): ("resolution_recorded", "car_fact_changed"),
    ("POST", "/sources"): ("source_recorded",),
    ("POST", "/energy-sources/{source}/time-meaning"): ("energy_time_meaning",),
    ("PUT", "/settings"): ("setting_changed",),
    ("POST", "/settings/starting-values/reviewed"): ("starting_values_reviewed",),
    ("POST", "/vehicles/{vehicle_id}/registration"): ("registration_recorded",),
    ("POST", "/vehicles/{vehicle_id}/type-correction"): ("car_type_corrected",),
    ("POST", "/vehicles/{vehicle_id}/primary-device"): ("primary_device",),
    ("DELETE", "/vehicles/{vehicle_id}/registration/{alias_id}"): ("registration_removed",),
    ("POST", "/row-conflicts/{conflict_id}/keep"): ("row_conflict_decided",),
    ("POST", "/row-conflicts/{conflict_id}/use"): ("row_conflict_decided",),
    ("POST", "/row-conflicts/{conflict_id}/reverse"): ("row_conflict_decided",),
    ("POST", "/row-conflicts/bulk/keep"): ("row_conflict_decided",),
    ("POST", "/row-conflicts/bulk/use"): ("row_conflict_decided",),
    ("POST", "/row-conflicts/bulk/reverse"): ("row_conflict_decided",),
    ("DELETE", "/vehicles/{vehicle_id}/retire"): ("retirement_reopened",),
    ("POST", "/vehicles/{vehicle_id}/retirement-ignore"): ("retirement_ignored",),
    ("POST", "/vehicles/{vehicle_id}/retirement-ignore/reverse"): ("retirement_ignored",),
    ("POST", "/unknown-plates/{plate_id}/add-car"): ("unknown_plate_decided",),
    ("POST", "/unknown-plates/{plate_id}/ignore"): ("unknown_plate_decided",),
    ("POST", "/unknown-plates/{plate_id}/reverse"): ("unknown_plate_decided",),
    ("POST", "/upload-rejections/dismiss"): ("rejections_dismissed",),
    ("POST", "/upload-rejections/dismissals/{dismissal_id}/reverse"): ("rejections_dismissed",),
    ("POST", "/odometer-readings/{reading_id}/reset"): ("odometer_reset_recorded",),
    ("DELETE", "/odometer-readings/{reading_id}/reset"): ("odometer_reset_removed",),
}

NOT_DECISIONS = {
    ("POST", "/vehicles/{vehicle_id}/retire"),
}


def record(session, owner_id, vehicle_id, kind, item, choice, note, effect, leaves_out, now):
    item_kind, item_id, item_date = item
    family = FAMILY.get(kind, kind)
    kinds = [family] + [k for k, v in FAMILY.items() if v == family] + list(ALSO_REVERSED.get(kind, ()))
    earlier = session.scalars(
        select(DecisionLog)
        .where(
            DecisionLog.owner_id == owner_id,
            DecisionLog.item_kind == item_kind,
            DecisionLog.item_id == item_id,
            DecisionLog.kind.in_(kinds),
        )
        .order_by(DecisionLog.id.desc())
    ).first()
    reverses = (
        earlier.id
        if earlier is not None and earlier.choice != choice and kind not in NEVER_REVERSES
        else None
    )
    entry = DecisionLog(
        owner_id=owner_id,
        vehicle_id=vehicle_id,
        kind=kind,
        item_kind=item_kind,
        item_id=item_id,
        item_date=item_date,
        choice=choice,
        note=note.strip() if note and note.strip() else None,
        effect={**(effect or {}), "figure_rule": FIGURE_RULE},
        leaves_evidence_out=bool(leaves_out),
        reverses_id=reverses,
        decided_at=now,
    )
    session.add(entry)
    session.flush()
    return entry


def legacy(value):
    return f"{round(value, 2):g}"


def typed(effect, key):
    if "figure_rule" not in effect:
        return legacy(effect[key])
    return exact(effect[key])


def figure(effect, key, unit):
    if "figure_rule" not in effect:
        return legacy(effect[key])
    return shown(effect[key], unit)


def _times(effect):
    first = effect["started_at"][11:16]
    last = effect["ended_at"][11:16]
    held = ""
    if effect.get("held_from"):
        if effect.get("held_to") and effect["held_to"] != effect["held_from"]:
            held = f"; held {effect['held_from']} to {effect['held_to']}"
        else:
            held = f"; held {effect['held_from']}"
    return f"trip {first} to {last}{held}"


def _states(counts):
    if not counts:
        return "none"
    return ", ".join(f"{state} {count}" for state, count in sorted(counts.items()))


def _energy(effect):
    if effect.get("unexplained_energy") is not None:
        return f"{figure(effect, 'unexplained_energy', effect['energy_unit'])} {effect['energy_unit']}"
    return "an amount not stated"


def decision_text(entry) -> str:
    e = entry.effect or {}
    kind, choice = entry.kind, entry.choice
    when = entry.item_date.isoformat() if entry.item_date else None
    if kind == "rejections_dismissed" and choice == "dismissed":
        return f"{e['text']}: {entry.note}"
    if kind == "trip_review":
        if choice == "excluded":
            body = f"Left out {typed(e, 'distance_km')} km of trips on {when} ({_times(e)})."
        else:
            body = f"Kept a {typed(e, 'distance_km')} km trip on {when} ({_times(e)})."
    elif choice == "corrected" and e.get("text") and kind in CORRECTION_KINDS:
        body = e["text"]
    elif kind == "fill_review":
        if choice == "excluded":
            body = f"Left out a fill of {typed(e, 'quantity')} {e['unit']} on {when} from the energy check."
        elif choice == "corrected":
            body = (
                f"Corrected a fill of {typed(e, 'quantity')} {e['unit']} on {when} to "
                f"{typed(e, 'corrected_quantity')} {e['unit']}."
            )
        else:
            body = f"Kept a fill of {typed(e, 'quantity')} {e['unit']} on {when} as entered."
    elif kind == "fill_odometer_review":
        if choice == "corrected":
            body = (
                f"Corrected the odometer figure on the fill of {when} from {typed(e, 'stated_km')} km "
                f"to {typed(e, 'corrected_km')} km."
            )
        else:
            body = f"Kept the odometer figure of {typed(e, 'stated_km')} km on the fill of {when}."
    elif kind == "fill_full_review":
        body = f"Stated that the fill of {typed(e, 'quantity')} {e['fill_unit']} on {when} is a full fill."
    elif kind == "fill_time_review":
        if choice == "corrected":
            body = f"Corrected the time of a fill from {e['occurred_at']} to {e['corrected_at']}."
        else:
            body = f"Kept the time {e['occurred_at']} on a fill."
    elif kind == "reading_review":
        if choice == "corrected":
            body = (
                f"Corrected the odometer reading of {e['recorded_at']} from {typed(e, 'reading_km')} km "
                f"to {typed(e, 'corrected_km')} km."
            )
        else:
            body = f"Kept the odometer reading of {typed(e, 'reading_km')} km recorded {e['recorded_at']}."
    elif kind == "odometer_reset_recorded":
        body = (
            f"Recorded the odometer drop from {typed(e, 'from_km')} km to {typed(e, 'to_km')} km "
            f"on {when} as a reset."
        )
    elif kind == "odometer_reset_removed":
        body = (
            f"Removed the recorded reset for the odometer drop from {typed(e, 'from_km')} km "
            f"to {typed(e, 'to_km')} km on {when}."
        )
    elif kind == "registration_match":
        same = "the same car as" if choice == "same_car" else "a different car from"
        body = (
            f"Said {e['registration']} is {same} {e['candidate']}; {e['rows_held']} rows had been held."
        )
    elif kind == "flag_checked":
        amount = f"{figure(e, 'unexplained_km', 'km')} km" if e.get("unexplained_km") is not None else _energy(e)
        body = f"Marked a flag checked: {amount} unexplained through {e['checked_through']}."
    elif kind == "ratio_confirmed":
        body = f"Confirmed a steady ratio of {figure(e, 'ratio_pct', 'percent')} percent"
        if e.get("ignored_km_per_week") is not None:
            body += f", which takes off about {figure(e, 'ignored_km_per_week', 'km')} km a week"
        body += "."
    elif kind == "ratio_reviewed":
        body = f"Reviewed the confirmed steady ratio of {figure(e, 'ratio_pct', 'percent')} percent and kept it"
        if e.get("ignored_km_per_week") is not None:
            body += f", which keeps taking off about {figure(e, 'ignored_km_per_week', 'km')} km a week"
        body += "."
    elif kind == "ratio_removed":
        body = f"Removed the confirmed steady ratio of {figure(e, 'ratio_pct', 'percent')} percent."
    elif kind == "baseline_confirmed":
        body = f"Confirmed the car's own efficiency of {figure(e, 'own_efficiency', 'multiple')} {e['efficiency_unit']}."
    elif kind == "baseline_removed":
        body = f"Removed the confirmed own efficiency of {figure(e, 'own_efficiency', 'multiple')} {e['efficiency_unit']}."
    elif kind == "reference_confirmed":
        body = (
            f"Confirmed {figure(e, 'efficiency', 'multiple')} km per {e['energy_unit']} as the car's own reference "
            f"instead of the {e['before_source']} of {figure(e, 'before_efficiency', 'multiple')} km per {e['energy_unit']}; "
            f"closed windows by state before {_states(e['windows_before'])}, after {_states(e['windows_after'])}."
        )
    elif kind == "reference_reviewed":
        body = (
            f"Reviewed the car's own reference of {figure(e, 'efficiency', 'multiple')} km per {e['energy_unit']} and kept it."
        )
    elif kind == "reference_removed":
        body = (
            f"Removed the car's own reference of {figure(e, 'efficiency', 'multiple')} km per {e['energy_unit']}; "
            "the model figure applies again."
        )
    elif kind == "resolution_recorded":
        if choice == "recorded":
            body = f"Recorded an odometer step of {figure(e, 'step_km', 'km')} km. {e['text']}"
        else:
            body = f"Cleared the recorded odometer step of {figure(e, 'step_km', 'km')} km."
    elif kind in (
        "car_fact_changed",
        "source_recorded",
        "energy_time_meaning",
        "starting_values_reviewed",
        "setting_changed",
        "registration_recorded",
        "registration_removed",
        "car_type_corrected",
        "row_conflict_decided",
        "primary_device",
        "unknown_plate_decided",
        "rejections_dismissed",
        "retirement_reopened",
        "retirement_ignored",
    ):
        body = e["text"]
    else:
        body = "Decision recorded."
    if entry.item_date is not None and entry.item_date != entry.decided_at.date():
        body += f" Decided on {entry.decided_at.date().isoformat()}; the item is dated {when}."
    body += f" Note: {entry.note}" if entry.note else " No note given."
    return body


def entries_between(session: Session, owner_id: int, first: date, last: date, vehicle_id=None):
    query = select(DecisionLog).where(
        DecisionLog.owner_id == owner_id,
        DecisionLog.decided_at >= datetime(first.year, first.month, first.day),
        DecisionLog.decided_at < datetime(last.year, last.month, last.day) + timedelta(days=1),
    )
    if vehicle_id is not None:
        query = query.where(DecisionLog.vehicle_id == vehicle_id)
    return list(session.scalars(query.order_by(DecisionLog.decided_at.desc(), DecisionLog.id.desc())))


def reversed_by(session: Session, owner_id: int) -> dict:
    return {
        r.reverses_id: (r.id, r.decided_at.date())
        for r in session.scalars(
            select(DecisionLog)
            .where(DecisionLog.owner_id == owner_id, DecisionLog.reverses_id.is_not(None))
            .order_by(DecisionLog.id)
        )
    }


def counts(entries) -> dict:
    return {
        "count": len(entries),
        "leaving_evidence_out": sum(1 for e in entries if e.leaves_evidence_out),
        "without_note": sum(1 for e in entries if not e.note),
    }


def shape(entry, reversed_map) -> dict:
    return {
        "id": entry.id,
        "decided_at": entry.decided_at.isoformat(),
        "kind": entry.kind,
        "choice": entry.choice,
        "note": entry.note,
        "item_date": entry.item_date.isoformat() if entry.item_date else None,
        "effect": entry.effect,
        "text": decision_text(entry),
        "leaves_evidence_out": entry.leaves_evidence_out,
        "reverses_id": entry.reverses_id,
        "reversed_by_id": reversed_map[entry.id][0] if entry.id in reversed_map else None,
        "reversed_on": reversed_map[entry.id][1].isoformat() if entry.id in reversed_map else None,
    }


def by_car(entries):
    grouped = defaultdict(list)
    for entry in entries:
        grouped[entry.vehicle_id].append(entry)
    return grouped


def trip_effect(session: Session, owner_id: int, trip, result) -> dict:
    held_from = result.held_from if result is not None else None
    held_to = result.held_to if result is not None else None
    held_days = result.held_days if result is not None else None
    odometer = None
    if held_from is not None and held_to is not None:
        odometer = _odometer_km(session, owner_id, trip.vehicle_id, held_from, held_to)
    return {
        "distance_km": trip.distance_km,
        "started_at": trip.started_at.isoformat(),
        "ended_at": trip.ended_at.isoformat(),
        "held_from": held_from.isoformat() if held_from else None,
        "held_to": held_to.isoformat() if held_to else None,
        "held_days": held_days,
        "odometer_km": odometer,
    }
