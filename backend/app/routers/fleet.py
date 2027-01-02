import json
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.engine.figures import add_twins, shown
from app.engine import used_days
from app.engine.used_days import count_used_days, learning_text, too_few, too_few_text
from app.auth import current_owner
from app.db import get_session
from app.engine.duplicates import LEFT_OUT, POSSIBLE_DUPLICATE
from app.engine.flagging import STANDBY_BY_UNIT
from app.engine.explain import (
    ASSUMED_FULL_REASON,
    EV_LEVELS_MISSING,
    HELD_LABEL,
    LOW_CAUSES,
    SETTLING_LABEL,
    UNCHECKED,
    baseline_text,
    fill_held_text,
    fill_inside_trip_text,
    implausible_trip_text,
    reading_held_text,
    trip_meter_reading_text,
    trip_meter_text,
    registration_match_text,
    standby_note_text,
    steady_line,
    withdrawn_reason_text,
)
from app.config import load_settings
from app.freshness import counted, counted_by_source, ignored_counts
from app.models import (
    BaselineCheck,
    DailyReconciliation,
    EnergyEvent,
    EnergyEventResult,
    EnergyEventReview,
    OwnReference,
    ReferenceProposal,
    EnergyNotCounted,
    EnergyNotice,
    EnergyPrice,
    EnergyWindow,
    Flag,
    GpsTrip,
    OdometerReading,
    OdometerReadingResult,
    OdometerStepReset,
    OdometerStepResult,
    Owner,
    RegistrationMatch,
    StandbyNote,
    TripResult,
    SteadyRatio,
    SteadyRatioConfirmation,
    Upload,
    Vehicle,
)
from app.routers.flags import notice_rows
from app.routers.settings import settings_in_force
from app.services.rebuild import _owner_latest_day
from app.services import car_facts, conflicts, flag_history, time_meaning, devices, references, silence, starting_values, waiting, corrections, decisions, refusals, registrations, rejection_dismissals, rejections, retirement, settings_log, unknown_plates, units
from app.services.peers import peers_for_owner
from app.services.checked import (
    building_rows,
    checked_times,
    energy_status_message,
    not_counted_text,
    open_checked_flags,
    since_check_row,
)
from app.services.holds import add_waiting, not_fully_checked
from app.services.resolution import resolution_effect, usual_figures
from app.timeutil import ist_day, now_ist

router = APIRouter()

STATES = ("ok", "gap", "problem", "no_data", "interval", "energy_pending", "calibrating")
ALWAYS_LISTED = (
    "tol_abs_km",
    "tol_pct",
    "persistence_days",
    "window_days",
    "gps_lost_share",
    "settling_days",
    "steady_ratio_days",
    "steady_ratio_min",
    "steady_ratio_max",
    "steady_ratio_band",
    "steady_ratio_stable",
)


EVIDENCE_DAYS = 60


def _evidence(session: Session, flag: Flag) -> dict:
    keys = sorted(flag.evidence_days or [], reverse=True)
    days = []
    if keys:
        wanted = [date.fromisoformat(k) for k in keys[:EVIDENCE_DAYS]]
        found = {
            r.day: r
            for r in session.scalars(
                select(DailyReconciliation).where(
                    DailyReconciliation.vehicle_id == flag.vehicle_id,
                    DailyReconciliation.day.in_(wanted),
                )
            )
        }
        days = [
            {
                "day": d.isoformat(),
                "odo_km": found[d].odo_km,
                "gps_km": found[d].gps_km,
                "unexplained_km": found[d].unexplained_km,
                "excess_km": found[d].excess_km,
                "state": found[d].state,
                "problem": found[d].problem,
                "reason": found[d].reason,
            }
            for d in sorted(wanted, reverse=True)
            if d in found
        ]
    windows = []
    if flag.evidence_windows:
        windows = [
            {
                "id": w.id,
                "energy_type": w.energy_type,
                "unit": w.unit,
                "opened_at": w.opened_at.isoformat() if w.opened_at else None,
                "closed_at": w.closed_at.isoformat() if w.closed_at else None,
                "used_qty": w.used_qty,
                "expected_qty": w.expected_qty,
                "gap_qty": w.gap_qty,
                "gap_pct": w.gap_pct,
                "distance_km": w.distance_km,
                "uncertainty_km": w.uncertainty_km,
                "state": w.state,
                "reason": w.reason,
                "is_estimate": w.is_estimate,
                "less_certain_reason": ASSUMED_FULL_REASON if w.full_assumed_event_ids else None,
            }
            for w in session.scalars(
                select(EnergyWindow)
                .where(EnergyWindow.id.in_(flag.evidence_windows))
                .order_by(EnergyWindow.open_day, EnergyWindow.id)
            )
        ]
    events = []
    if flag.evidence_events:
        events = [
            {
                "id": event.id,
                "occurred_at": event.occurred_at.isoformat(),
                "quantity": result.quantity_used,
                "unit": result.unit,
                "reason": result.held_reason,
            }
            for result, event in session.execute(
                select(EnergyEventResult, EnergyEvent)
                .join(EnergyEvent, EnergyEvent.id == EnergyEventResult.energy_event_id)
                .where(EnergyEvent.id.in_(flag.evidence_events))
                .order_by(EnergyEvent.occurred_at, EnergyEvent.id)
            )
        ]
    return {
        "days": days,
        "windows": windows,
        "events": events,
        "total_days": len(keys),
        "truncated": len(keys) > EVIDENCE_DAYS,
    }


def _flag_row(session: Session, flag: Flag, priced: bool = False, settings=None) -> dict:
    row = {
        **flag_history.summaries(session, [flag])[flag.id],
        "id": flag.id,
        "kind": flag.kind,
        "tier": flag.tier,
        "first_as_of": flag.first_as_of.isoformat(),
        "last_as_of": flag.last_as_of.isoformat(),
        "unexplained_km": flag.unexplained_km,
        "unexplained_energy": flag.unexplained_energy,
        "energy_unit": flag.energy_unit,
        "evidence_days": flag.evidence_days,
        "explanation": flag.explanation,
        "suppressed_by_notice": flag.suppressed_by_notice,
        "held_label": HELD_LABEL if flag.suppressed_by_notice else None,
        "evidence": _evidence(session, flag),
        "status": flag.status,
        "checked_at": flag.checked_at.isoformat() if flag.checked_at else None,
        "checked_note": flag.checked_note,
        "checked_through": flag.checked_through.isoformat() if flag.checked_through else None,
    }
    row["since_check"] = since_check_row(flag, settings) if flag.checked_at is not None else None
    row["value_withheld"] = bool((flag.facts or {}).get("value_withheld"))
    if priced:
        row["estimated_value"] = flag.estimated_value
        row["value_currency"] = flag.value_currency
    if flag.tier == "watch":
        facts = flag.facts or {}
        row["building_days"] = facts.get("watch_days")
        row["paused_days"] = facts.get("paused_days")
        row["running_km"] = facts.get("running_km")
        row["weeks_building"] = facts.get("weeks_building")
        row["long_running"] = bool(facts.get("long_running"))
    return row


def _withdrawn_row(session: Session, flag: Flag) -> dict:
    return {
        "id": flag.id,
        "kind": flag.kind,
        "first_as_of": flag.first_as_of.isoformat(),
        "last_as_of": flag.last_as_of.isoformat(),
        "withdrawn_at": flag.withdrawn_at.isoformat() if flag.withdrawn_at else None,
        "withdrawn_reason": flag.withdrawn_reason,
        "withdrawn_reason_text": withdrawn_reason_text(flag.withdrawn_reason),
        "withdrawn_note": flag.withdrawn_note,
        "evidence": _evidence(session, flag),
    }


def _named(cars):
    return {
        "count": len(cars),
        "cars": [{"vehicle_id": c["vehicle_id"], "registration": c["registration"]} for c in cars],
    }


WEEK_TEXT = "this week"
ALL_DATES_TEXT = "all dates, as of now"

PERIOD_TEXTS = {
    "cars_flagged": WEEK_TEXT,
    "cars_watched": WEEK_TEXT,
    "cars_held": WEEK_TEXT,
    "held_odometer_high": WEEK_TEXT,
    "standby_notes": WEEK_TEXT,
    "cars_energy_low": ALL_DATES_TEXT,
    "flags_on_starting_values": ALL_DATES_TEXT,
    "trips_undecided": WEEK_TEXT,
    "value_not_estimated": WEEK_TEXT,
    "waiting_for_you": ALL_DATES_TEXT,
    "readings_held": ALL_DATES_TEXT,
    "learning_cars": ALL_DATES_TEXT,
    "odometer_trip_meter": ALL_DATES_TEXT,
    "not_fully_checked": ALL_DATES_TEXT,
    "odometer_silent": ALL_DATES_TEXT,
    "refused_files": ALL_DATES_TEXT,
    "rejected_rows": ALL_DATES_TEXT,
    "after_retirement": ALL_DATES_TEXT,
    "source_unit": ALL_DATES_TEXT,
    "checked_building": ALL_DATES_TEXT,
}

PERIOD_EXEMPT = ("freshness", "report_lag", "period")


def _period_block(owner: Owner, lag: dict, reference: str, start, end, data_through) -> dict:
    built = owner.last_rebuilt_at.isoformat() if owner.last_rebuilt_at else None
    built_words = f"Figures built {built[:16].replace('T', ' ')}." if built else "No figures have been built yet."
    if end is None:
        text = f"No data yet. {built_words}"
    else:
        text = f"Week {start.isoformat()} to {end.isoformat()} (latest data day {data_through.isoformat()}). {built_words}"
    if lag["lagging"] and lag["latest_upload_at"]:
        text += f" The upload of {lag['latest_upload_at']} is not in them."
    return {
        "start": start.isoformat() if start else None,
        "end": end.isoformat() if end else None,
        "basis": "the week ending the latest data day",
        "data_through": data_through.isoformat() if data_through else None,
        "built_at": built,
        "reference": reference,
        "lagging": lag["lagging"],
        "text": text,
    }


def _add_period(headline: dict, period: dict, start) -> None:
    headline["period"] = period
    for key, text in PERIOD_TEXTS.items():
        if key in headline:
            headline[key] = {**headline[key], "period_text": text}
    block = headline["decisions"]
    headline["decisions"] = {**block, "period_text": f"from {block['from']} to {block['to']}"}
    before = start.isoformat() if start else "the report week"
    headline["earlier_flags"] = {**headline["earlier_flags"], "period_text": f"before {before}"}


def _energy_total(flags):
    items = [(f.unexplained_energy, f.energy_unit) for f in flags if f.unexplained_energy is not None]
    if not items:
        return None
    unit = items[0][1]
    return {"value": round(sum(v for v, u in items if u == unit), 2), "unit": unit}


def _capacity_check(vehicle: Vehicle) -> dict:
    recorded = vehicle.capacity_qty is not None
    if vehicle.energy_type == "hybrid":
        status = "not_applicable"
    else:
        status = "checked" if recorded else UNCHECKED
    return {
        "vehicle_id": vehicle.id,
        "registration": vehicle.registration,
        "capacity_recorded": recorded,
        "status": status,
    }


def _steady(session: Session, vehicle: Vehicle) -> dict:
    stored = session.scalars(select(SteadyRatio).where(SteadyRatio.vehicle_id == vehicle.id)).first()
    confirmation = session.scalars(
        select(SteadyRatioConfirmation).where(SteadyRatioConfirmation.vehicle_id == vehicle.id)
    ).first()
    status = stored.status if stored else "none"
    percent = round(confirmation.ratio * 100, 1) if confirmation else None
    return {
        "status": status,
        "proposed_ratio": stored.proposed_ratio if stored else None,
        "confirmed_ratio": confirmation.ratio if confirmation else None,
        "applied_text": steady_line(
            status,
            percent,
            bool(stored.applying) if stored else True,
            stored.review_state if stored else None,
        ),
        "review_state": stored.review_state if stored and confirmation else "none",
        "applying": bool(stored.applying) if stored and confirmation else False,
        "lapses_on": stored.lapses_on.isoformat() if stored and confirmation and stored.lapses_on else None,
        "ignored_km_week": stored.ignored_km_week if stored and confirmation else None,
        "proposed_ignored_km_week": stored.proposed_ignored_km_week if stored else None,
        "confirmed_at": confirmation.confirmed_at.isoformat() if confirmation else None,
    }


def _baseline_note(session: Session, vehicle: Vehicle):
    stored = session.scalars(select(BaselineCheck).where(BaselineCheck.vehicle_id == vehicle.id)).first()
    if stored is None or stored.state not in ("worse", "confirmed"):
        return None
    return {
        "state": stored.state,
        "text": baseline_text(
            {
                "state": stored.state,
                "worse_share": stored.worse_share,
                "own_efficiency": stored.own_efficiency,
                "model_efficiency": stored.model_efficiency,
                "efficiency_unit": stored.efficiency_unit,
                "measure_point": stored.measure_point,
                "confirmed_at": stored.confirmed_at.date().isoformat() if stored.confirmed_at else None,
            }
        ),
    }


def _ev_levels_missing(session: Session, owner: Owner, vehicles: list) -> list:
    missing = {
        vehicle_id
        for vehicle_id in session.scalars(
            select(EnergyWindow.vehicle_id)
            .where(
                EnergyWindow.owner_id == owner.id,
                EnergyWindow.energy_type == "ev",
                EnergyWindow.closed_at.is_not(None),
                or_(EnergyWindow.level_start_pct.is_(None), EnergyWindow.level_end_pct.is_(None)),
            )
            .distinct()
        )
    }
    return [
        {"vehicle_id": v.id, "registration": v.registration, "text": EV_LEVELS_MISSING}
        for v in vehicles
        if v.id in missing and v.energy_type == "ev"
    ]


def _fill_inside_trip(session: Session, owner: Owner, vehicles: list) -> list:
    registrations = {v.id: v.registration for v in vehicles}
    meanings = time_meaning.meanings(session, owner.id)
    rows = session.execute(
        select(EnergyEventResult, EnergyEvent)
        .join(EnergyEvent, EnergyEvent.id == EnergyEventResult.energy_event_id)
        .where(EnergyEventResult.owner_id == owner.id, EnergyEventResult.time_note.is_(True))
        .order_by(EnergyEvent.occurred_at, EnergyEvent.id)
    )
    found = []
    for result, event in rows:
        row = {
            "vehicle_id": result.vehicle_id,
            "registration": registrations.get(result.vehicle_id, ""),
            "event_id": event.id,
            "occurred_at": (result.time_used_at or event.occurred_at).isoformat(),
            "trip_started_at": result.time_trip_started_at.isoformat(),
            "trip_ended_at": result.time_trip_ended_at.isoformat(),
            "trip_source": result.time_trip_source,
            "state": result.time_state,
            "unit": event.unit,
            "session_started_at": event.session_started_at.isoformat() if event.session_started_at else None,
            "time_meaning": meanings.get(event.source),
        }
        row["text"] = fill_inside_trip_text(row)
        found.append(row)
    return found


def shown_moment(event) -> str:
    return event.occurred_at.isoformat() if event.time_stated else event.occurred_at.date().isoformat()


def _event_odometer(session: Session, owner: Owner) -> list:
    rows = session.execute(
        select(EnergyEventResult, EnergyEvent)
        .join(EnergyEvent, EnergyEvent.id == EnergyEventResult.energy_event_id)
        .where(EnergyEventResult.owner_id == owner.id, EnergyEventResult.odometer_state == "conflict")
        .order_by(EnergyEvent.occurred_at, EnergyEvent.id)
    )
    return [
        {
            "vehicle_id": result.vehicle_id,
            "event_id": event.id,
            "occurred_at": shown_moment(event),
            "time_stated": event.time_stated,
            "entered_km": event.odometer_km,
            "before_km": result.odometer_before_km,
            "after_km": result.odometer_after_km,
            "label": "odometer on this fill looks wrong",
        }
        for result, event in rows
    ]


def _fuel_type_unchecked(session: Session, owner: Owner, vehicles: list) -> list:
    counts = {
        vehicle_id: (total, unchecked or 0)
        for vehicle_id, total, unchecked in session.execute(
            select(
                EnergyEvent.vehicle_id,
                func.count(),
                func.sum(case((EnergyEvent.type_stated.is_(False), 1), else_=0)),
            )
            .where(EnergyEvent.owner_id == owner.id)
            .group_by(EnergyEvent.vehicle_id)
        )
    }
    found = []
    for vehicle in vehicles:
        total, unchecked = counts.get(vehicle.id, (0, 0))
        if unchecked == 0 or vehicle.energy_type == "hybrid":
            continue
        found.append(
            {
                "vehicle_id": vehicle.id,
                "registration": vehicle.registration,
                "events_total": total,
                "events_unchecked": unchecked,
                "text": (
                    f"{unchecked} of {total} fills for this car had no fuel type in the file, so the "
                    f"fuel type was not checked. A fill of a different fuel would count as this car's "
                    f"{vehicle.energy_type}."
                ),
            }
        )
    return found


def _readings_held(session: Session, owner: Owner, vehicles: list) -> list:
    registrations = {v.id: v.registration for v in vehicles}
    rows = session.scalars(
        select(OdometerReadingResult)
        .where(OdometerReadingResult.owner_id == owner.id, OdometerReadingResult.state == "held")
        .order_by(OdometerReadingResult.recorded_at, OdometerReadingResult.id)
    )
    held = []
    for r in rows:
        row = {
            "vehicle_id": r.vehicle_id,
            "registration": registrations.get(r.vehicle_id, ""),
            "reading_id": r.odometer_reading_id,
            "recorded_at": r.recorded_at.isoformat(),
            "reading_km": r.reading_km,
            "previous_km": r.previous_km,
            "next_km": r.next_km,
            "previous_recorded_at": r.previous_recorded_at.isoformat() if r.previous_recorded_at else None,
            "next_recorded_at": r.next_recorded_at.isoformat() if r.next_recorded_at else None,
            "previous_gps_km": r.previous_gps_km,
            "next_gps_km": r.next_gps_km,
            "hold_reason": r.hold_reason or "wrong_reading",
            "level_km": r.level_km,
        }
        row["text"] = (
            trip_meter_reading_text(row) if row["hold_reason"] == "trip_meter" else reading_held_text(row)
        )
        held.append(row)
    return held


def _trip_meter(readings_held: list) -> list:
    grouped = {}
    for r in readings_held:
        if r["hold_reason"] == "trip_meter":
            grouped.setdefault(r["vehicle_id"], []).append(r)
    notes = []
    for vehicle_id, rows in sorted(grouped.items()):
        waits = [r["waiting_days"] for r in rows if r.get("waiting_days") is not None]
        note = {
            "vehicle_id": vehicle_id,
            "registration": rows[0]["registration"],
            "count": len(rows),
            "level_km": rows[0]["level_km"],
            "dates": [r["recorded_at"][:10] for r in rows],
            "readings": [
                {
                    "odometer_reading_id": r["reading_id"],
                    "reading_km": r["reading_km"],
                    "recorded_at": r["recorded_at"],
                }
                for r in rows
            ],
            "waiting_days": max(waits) if waits else None,
        }
        note["text"] = trip_meter_text(
            {
                **note,
                "low_km": min(r["reading_km"] for r in rows),
                "high_km": max(r["reading_km"] for r in rows),
            }
        )
        notes.append(note)
    return notes


RESOLUTION_STEPS_KM = (100, 10, 5)
RESOLUTION_MIN_READINGS = 8


def _odometer_resolution(session: Session, owner: Owner, vehicles: list, as_of: date, share: float) -> list:
    readings = {}
    retired = {v.id: v.retired_on for v in vehicles}
    for vehicle_id, recorded_at, km in session.execute(
        select(OdometerReading.vehicle_id, OdometerReading.recorded_at, OdometerReading.reading_km).where(
            OdometerReading.owner_id == owner.id
        )
    ):
        if counted(recorded_at, retired.get(vehicle_id), as_of):
            readings.setdefault(vehicle_id, []).append(km)
    found = []
    for vehicle in vehicles:
        mine = readings.get(vehicle.id, [])
        if vehicle.odometer_resolution_km is not None:
            effect = resolution_effect(session, vehicle, share)
            found.append(
                {
                    "vehicle_id": vehicle.id,
                    "registration": vehicle.registration,
                    "text": effect["text"],
                    "suggested_step_km": None,
                    "suggestion": None,
                    "resolution_effect": effect,
                }
            )
            continue
        if not mine:
            continue
        step = None
        if len(mine) >= RESOLUTION_MIN_READINGS:
            step = next((s for s in RESOLUTION_STEPS_KM if all(km % s == 0 for km in mine)), None)
        suggestion = None
        offered = None
        if step is not None:
            usual, _ = usual_figures(session, vehicle.id)
            if usual is not None and step <= share * usual:
                offered = step
                suggestion = (
                    f"readings of {vehicle.registration} are all multiples of {step} km; record the "
                    "resolution to allow for rounding"
                )
            elif usual is not None:
                suggestion = (
                    f"readings of {vehicle.registration} are all multiples of {step} km; this is more "
                    f"than can be allowed as rounding on a usual {usual:g} km reading, so no resolution "
                    "is offered; the watch row is how a small leak is seen"
                )
        found.append(
            {
                "vehicle_id": vehicle.id,
                "registration": vehicle.registration,
                "text": "odometer readings assumed exact",
                "suggested_step_km": offered,
                "suggestion": suggestion,
                "resolution_effect": None,
            }
        )
    return found


def _standby_notes(session: Session, owner: Owner, vehicles: list, settings, start, end) -> list:
    registrations = {v.id: v.registration for v in vehicles}
    rows = session.scalars(
        select(StandbyNote)
        .where(
            StandbyNote.owner_id == owner.id,
            StandbyNote.last_day >= start,
            StandbyNote.last_day <= end,
        )
        .order_by(StandbyNote.last_day, StandbyNote.id)
    )
    found = []
    for r in rows:
        row = {
            "vehicle_id": r.vehicle_id,
            "registration": registrations.get(r.vehicle_id, ""),
            "first_day": r.first_day.isoformat(),
            "last_day": r.last_day.isoformat(),
            "event_count": r.event_count,
            "quantity": r.quantity,
            "unit": r.unit,
            "minimum": getattr(settings, STANDBY_BY_UNIT[r.unit]),
        }
        row["text"] = standby_note_text(row)
        found.append(row)
    return found


def _implausible_trips(session: Session, owner: Owner, vehicles: list) -> list:
    registrations = {v.id: v.registration for v in vehicles}
    limit = load_settings(session, owner.id).trip_max_speed_kmh
    rows = session.scalars(
        select(TripResult)
        .where(TripResult.owner_id == owner.id, TripResult.state == "undecided")
        .order_by(TripResult.started_at, TripResult.id)
    )
    found = []
    for r in rows:
        row = {
            "vehicle_id": r.vehicle_id,
            "registration": registrations.get(r.vehicle_id, ""),
            "trip_id": r.gps_trip_id,
            "source": r.source,
            "started_at": r.started_at.isoformat(),
            "ended_at": r.ended_at.isoformat(),
            "distance_km": r.distance_km,
            "speed_kmh": r.speed_kmh,
            "limit_kmh": limit,
            "state": r.state,
            "day_figures": r.day_figures or [],
            "held_from": r.held_from.isoformat() if r.held_from else None,
            "held_to": r.held_to.isoformat() if r.held_to else None,
            "held_days": r.held_days,
        }
        row["text"] = implausible_trip_text(row)
        found.append(row)
    return found


def _duplicate_of(session: Session, owner: Owner, result: EnergyEventResult):
    if result.held_reason != POSSIBLE_DUPLICATE:
        return None
    other, used = session.execute(
        select(EnergyEvent, EnergyEventResult.quantity_used)
        .join(EnergyEventResult, EnergyEventResult.energy_event_id == EnergyEvent.id)
        .where(EnergyEvent.owner_id == owner.id, EnergyEvent.id == result.duplicate_of_id)
    ).one()
    return {
        "event_id": other.id,
        "occurred_at": other.occurred_at.isoformat(),
        "quantity": used,
        "unit": other.unit,
        "source": other.source,
    }


def _far(result: EnergyEventResult):
    if result.held_reason != "far_above_own_fills":
        return None
    return {
        "multiple": result.far_multiple,
        "reference_qty": result.far_reference_qty,
        "earlier_fills": result.far_earlier_fills,
        "unit": result.unit,
        "capacity_at_least_qty": result.far_reference_qty,
    }


def _fills_held(session: Session, owner: Owner, vehicles: list) -> list:
    registrations = {v.id: v.registration for v in vehicles}
    rows = session.execute(
        select(EnergyEventResult, EnergyEvent)
        .join(EnergyEvent, EnergyEvent.id == EnergyEventResult.energy_event_id)
        .where(
            EnergyEventResult.owner_id == owner.id,
            EnergyEventResult.held.is_(True),
            EnergyEventResult.held_reason != LEFT_OUT,
        )
        .order_by(EnergyEvent.occurred_at, EnergyEvent.id)
    )
    corrections = {
        review.energy_event_id: review.corrected_quantity
        for review in session.scalars(
            select(EnergyEventReview).where(
                EnergyEventReview.owner_id == owner.id, EnergyEventReview.status == "corrected"
            )
        )
    }
    found = []
    for result, event in rows:
        row = {
            "vehicle_id": result.vehicle_id,
            "registration": registrations.get(result.vehicle_id, ""),
            "event_id": event.id,
            "occurred_at": shown_moment(event),
            "time_stated": event.time_stated,
            "quantity": result.quantity_used,
            "uploaded_quantity": event.quantity,
            "corrected_quantity": corrections.get(event.id),
            "unit": result.unit,
            "energy_type": event.energy_type,
            "reason": result.held_reason,
            "capacity_qty": result.capacity_effective_qty,
            "far": _far(result),
            "source": event.source,
            "duplicate_of": _duplicate_of(session, owner, result),
        }
        row["text"] = fill_held_text(row)
        found.append(row)
    return found


def _registration_matches_held(session: Session, owner: Owner) -> list:
    rows = session.execute(
        select(RegistrationMatch, Vehicle)
        .join(Vehicle, Vehicle.id == RegistrationMatch.candidate_vehicle_id)
        .where(RegistrationMatch.owner_id == owner.id, RegistrationMatch.status == "pending")
        .order_by(RegistrationMatch.id)
    )
    found = []
    for match, candidate in rows:
        row = {
            "match_id": match.id,
            "incoming_registration": match.raw_registration,
            "candidate_vehicle_id": match.candidate_vehicle_id,
            "candidate_registration": candidate.registration,
            "rows_held": match.rows_held,
            "created_at": match.created_at.isoformat(),
        }
        row["text"] = registration_match_text(row)
        found.append(row)
    return found


def _num_text(value, unit="km") -> str:
    return shown(value, unit)


def _odometer_steps(session: Session, owner: Owner, vehicles: list) -> list:
    registrations = {v.id: v.registration for v in vehicles}
    resets = {
        r.odometer_reading_id: r
        for r in session.scalars(
            select(OdometerStepReset).where(
                OdometerStepReset.owner_id == owner.id, OdometerStepReset.removed_at.is_(None)
            )
        )
    }
    found = []
    for step in session.scalars(
        select(OdometerStepResult)
        .where(OdometerStepResult.owner_id == owner.id)
        .order_by(OdometerStepResult.recorded_at, OdometerStepResult.id)
    ):
        registration = registrations.get(step.vehicle_id, "")
        lead = (
            f"{registration}: the odometer dropped from {_num_text(step.from_km)} km to "
            f"{_num_text(step.to_km)} km on {step.recorded_at.date().isoformat()}"
        )
        if step.continues:
            text = f"{lead} and continues from {_num_text(step.to_km)} km. The data cannot say why. Check the car."
        else:
            text = (
                f"{lead}, and no later reading continues from {_num_text(step.to_km)} km yet. "
                "The data cannot say why. Check the car."
            )
        reset = resets.get(step.odometer_reading_id)
        found.append(
            {
                "odometer_reading_id": step.odometer_reading_id,
                "vehicle_id": step.vehicle_id,
                "registration": registration,
                "from_km": step.from_km,
                "to_km": step.to_km,
                "recorded_at": step.recorded_at.isoformat(),
                "previous_recorded_at": step.previous_recorded_at.isoformat(),
                "continues": step.continues,
                "readings_since": step.readings_since,
                "state": step.state,
                "recorded_note": reset.note if reset is not None else None,
                "recorded_on": reset.decided_at.date().isoformat() if reset is not None else None,
                "recorded_text": (
                    f"Recorded as a reset on {reset.decided_at.date().isoformat()}: {reset.note}"
                    if reset is not None
                    else None
                ),
                "text": text,
            }
        )
    return found


def _energy_reported_cancelled(session: Session, owner: Owner, vehicles: list) -> list:
    registrations = {v.id: v.registration for v in vehicles}
    linked = session.scalars(
        select(EnergyNotCounted)
        .where(EnergyNotCounted.owner_id == owner.id, EnergyNotCounted.counted_event_id.is_not(None))
        .order_by(EnergyNotCounted.id)
    )
    grouped = {}
    for row in linked:
        grouped.setdefault(row.counted_event_id, []).append(row)
    if not grouped:
        return []
    closed = {
        r.energy_event_id
        for r in session.scalars(
            select(EnergyEventReview).where(
                EnergyEventReview.owner_id == owner.id,
                EnergyEventReview.status.in_(("excluded", "confirmed")),
            )
        )
    }
    windows = list(session.scalars(select(EnergyWindow).where(EnergyWindow.owner_id == owner.id)))
    found = []
    for event_id in sorted(grouped):
        if event_id in closed:
            continue
        event = session.get(EnergyEvent, event_id)
        if event is None or event.owner_id != owner.id:
            continue
        reports = grouped[event_id]
        window = next(
            (w for w in windows if w.vehicle_id == event.vehicle_id and event_id in (w.event_ids or [])),
            None,
        )
        row = {
            "energy_event_id": event.id,
            "vehicle_id": event.vehicle_id,
            "registration": registrations.get(event.vehicle_id, ""),
            "fill": {
                "occurred_at": shown_moment(event),
                "time_stated": event.time_stated,
                "quantity": event.quantity,
                "unit": event.unit,
                "energy_type": event.energy_type,
                "source": event.source,
            },
            "reports": [
                {
                    "not_counted_id": r.id,
                    "status": r.status,
                    "quantity": r.quantity,
                    "unit": r.unit,
                    "source": r.source,
                    "upload_id": r.upload_id,
                }
                for r in reports
            ],
            "window": (
                {
                    "start": window.open_day.isoformat(),
                    "end": window.close_day.isoformat() if window.close_day else None,
                    "state": window.state,
                }
                if window is not None
                else None
            ),
        }
        statuses = " and ".join(dict.fromkeys(r.status for r in reports))
        text = (
            f"{row['registration']}: a fill of {_num_text(event.quantity, event.unit)} {event.unit} on "
            f"{event.occurred_at.date().isoformat()} is counted, and a later file reported it {statuses}."
        )
        if window is not None and window.close_day is not None:
            text += f" The window {row['window']['start']} to {row['window']['end']} uses it."
        row["text"] = text + " Nothing was changed."
        found.append(row)
    return found


WAITING_KINDS = (
    ("readings_held", "odometer_readings_held"),
    ("odometer_steps", "odometer_steps"),
    ("fills_held", "fills_held"),
    ("fills_reported_cancelled", "energy_reported_cancelled"),
    ("fill_time", "fill_inside_trip"),
    ("fill_odometer", "event_odometer"),
    ("registration_matches", "registration_matches_held"),
    ("trips_undecided", "implausible_trips"),
    ("car_type_refused", "car_type_refused"),
    ("row_conflicts", "row_conflicts"),
    ("unknown_plates", "unknown_plates"),
    ("after_retirement", "after_retirement"),
    ("reference_review", "own_references"),
)


def _energy_status(session: Session, owner: Owner, vehicles: list) -> dict:
    seen, message = energy_status_message(session, owner.id)
    registrations = {v.id: v.registration for v in vehicles}
    rows = session.scalars(
        select(EnergyNotCounted)
        .where(EnergyNotCounted.owner_id == owner.id)
        .order_by(EnergyNotCounted.occurred_at.desc(), EnergyNotCounted.id.desc())
    )
    return {
        "status_column_seen": seen,
        "message": message,
        "not_counted": [
            {
                "id": r.id,
                "vehicle_id": r.vehicle_id,
                "registration": registrations.get(r.vehicle_id, ""),
                "occurred_at": r.occurred_at.isoformat(),
                "event_type": r.event_type,
                "quantity": r.quantity,
                "unit": r.unit,
                "status": r.status,
                "source": r.source,
                "text": not_counted_text(r),
            }
            for r in rows
        ],
    }


def _own_references(session: Session, owner: Owner, vehicles: list, settings) -> list:
    registrations = {v.id: v.registration for v in vehicles}
    now = now_ist()
    found = []
    for row in session.scalars(
        select(OwnReference).where(OwnReference.owner_id == owner.id).order_by(OwnReference.vehicle_id)
    ):
        if row.vehicle_id not in registrations:
            continue
        state = references.state_of(row, None, settings, now)
        found.append(
            {
                "vehicle_id": row.vehicle_id,
                "registration": registrations[row.vehicle_id],
                "state": state,
                "review_due_on": references.review_due_at(row, settings).date().isoformat(),
                "reference": references.reference_shape(row, settings),
                "text": registrations[row.vehicle_id] + ": " + references.reference_text(row),
            }
        )
    return found


def _energy_low(session: Session, owner: Owner, vehicles: list) -> list:
    registrations = {v.id: v.registration for v in vehicles}
    offers = {
        p.vehicle_id: p
        for p in session.scalars(select(ReferenceProposal).where(ReferenceProposal.owner_id == owner.id))
    }
    rows = list(
        session.scalars(
            select(EnergyNotice)
            .where(EnergyNotice.owner_id == owner.id, EnergyNotice.kind == "energy_low")
            .order_by(EnergyNotice.vehicle_id, EnergyNotice.as_of_day, EnergyNotice.id)
        )
    )
    items = []
    for n in rows:
        if n.vehicle_id not in registrations:
            continue
        shortfall = -n.net_gap_qty
        items.append(
            {
                "kind": "energy_low",
                "vehicle_id": n.vehicle_id,
                "registration": registrations[n.vehicle_id],
                "window_ids": n.window_ids,
                "as_of_day": n.as_of_day.isoformat(),
                "unit": n.unit,
                "shortfall_qty": shortfall,
                "proposal": references.proposal_shape(offers.get(n.vehicle_id)),
                "text": (
                    f"{registrations[n.vehicle_id]}: the last two windows in a row used less energy than expected, "
                    f"{shown(shortfall, n.unit)} {n.unit} in all, up to {n.as_of_day.isoformat()}. "
                    "This is not a gap and is not counted toward a flag. "
                    f"Possible causes, none of them assumed: {LOW_CAUSES}."
                ),
            }
        )
    return items + _other_car_rows(session, owner, registrations)


def _other_car_rows(session: Session, owner: Owner, registrations: dict) -> list:
    notices = list(
        session.scalars(
            select(EnergyNotice)
            .where(EnergyNotice.owner_id == owner.id, EnergyNotice.kind == "fill_other_car")
            .order_by(EnergyNotice.vehicle_id, EnergyNotice.as_of_day, EnergyNotice.id)
        )
    )
    window_ids = {i for n in notices for i in n.window_ids}
    windows = {
        w.id: w for w in session.scalars(select(EnergyWindow).where(EnergyWindow.id.in_(window_ids)))
    }
    rows = []
    for n in notices:
        if n.vehicle_id not in registrations:
            continue
        low = windows.get(n.window_ids[0])
        partners = [windows[i] for i in n.window_ids[1:] if i in windows][:3]
        if low is None or not partners:
            continue
        names = [registrations.get(p.vehicle_id, "") for p in partners]
        first = low.open_day.isoformat()
        last = low.close_day.isoformat()
        shortfall = -n.net_gap_qty
        others = "; ".join(
            f"{registrations.get(p.vehicle_id, '')} {shown(p.gap_qty, n.unit)} {n.unit} more" for p in partners
        )
        rows.append(
            {
                "kind": "fill_other_car",
                "code": n.code,
                "vehicle_id": n.vehicle_id,
                "registration": registrations[n.vehicle_id],
                "window_ids": n.window_ids,
                "as_of_day": n.as_of_day.isoformat(),
                "unit": n.unit,
                "shortfall_qty": shortfall,
                "partners": [
                    {"vehicle_id": p.vehicle_id, "registration": registrations.get(p.vehicle_id, ""), "surplus_qty": p.gap_qty}
                    for p in partners
                ],
                "text": (
                    f"A fill may have been recorded against {', '.join(names)} that belongs to "
                    f"{registrations[n.vehicle_id]}: {registrations[n.vehicle_id]} used {shown(shortfall, n.unit)} "
                    f"{n.unit} less than expected and {others}, {first} to {last}. "
                    "This is a guess from two figures, not a finding; check the fill records of both cars."
                ),
            }
        )
    return rows


def _plain(value) -> str:
    return str(int(value)) if value == int(value) else str(value)


def _numbers_text(entries) -> str | None:
    if entries is None:
        return None
    if not entries:
        return "no numbers read"
    parts = []
    for entry in entries:
        unit = entry["unit"] if entry["unit"] else "unit not stated"
        count = entry["rows"]
        parts.append(
            f"{entry['column']} {_plain(entry['min'])} to {_plain(entry['max'])} {unit} "
            f"({count} {'value' if count == 1 else 'values'})"
        )
    return "; ".join(parts)


def _conflicts_text(count):
    if not count:
        return None
    noun = "row" if count == 1 else "rows"
    verb = "differed" if count == 1 else "differed"
    return (
        f"{count} {noun} {verb} from stored figures; the stored figures were kept. "
        "See Rows that differ from stored figures."
    )


def _fills_text(fills):
    if fills is None:
        return None
    return f"{fills['full']} full, {fills['partial']} partial, {fills['not_stated']} not stated"


def _fills_no_full(session: Session, owner: Owner, vehicles: list, settings) -> dict:
    latest = _owner_latest_day(session, owner.id, now_ist().date())
    cars = []
    if latest is not None:
        days = int(settings.energy_open_days)
        start = datetime.combine(latest - timedelta(days=days), datetime.min.time())
        stop = datetime.combine(latest + timedelta(days=1), datetime.min.time())
        for vehicle in vehicles:
            if vehicle.retired_on is not None:
                continue
            events = list(
                session.scalars(
                    select(EnergyEvent).where(
                        EnergyEvent.owner_id == owner.id,
                        EnergyEvent.vehicle_id == vehicle.id,
                        EnergyEvent.occurred_at >= start,
                        EnergyEvent.occurred_at < stop,
                    )
                )
            )
            for unit in sorted({e.unit for e in events}):
                mine = [e for e in events if e.unit == unit]
                if any(e.is_full for e in mine):
                    continue
                quantity = round(sum(e.quantity for e in mine), 2)
                cars.append(
                    {
                        "vehicle_id": vehicle.id,
                        "registration": vehicle.registration,
                        "fills": len(mine),
                        "quantity": quantity,
                        "unit": unit,
                        "days": days,
                        "text": (
                            f"{vehicle.registration}: {len(mine)} fills in the last {days} days "
                            f"({shown(quantity, unit)} {unit}) and none is marked full, so energy "
                            "cannot be judged until one is."
                        ),
                    }
                )
    return {"cars": cars, "text": " ".join(c["text"] for c in cars)}


def _full_assumed(session: Session, owner: Owner, vehicles: list, settings) -> dict:
    latest = _owner_latest_day(session, owner.id, now_ist().date())
    cars = []
    if latest is not None:
        days = int(settings.energy_open_days)
        start = latest - timedelta(days=days)
        for vehicle in vehicles:
            if vehicle.retired_on is not None:
                continue
            windows = [
                w
                for w in session.scalars(
                    select(EnergyWindow).where(
                        EnergyWindow.owner_id == owner.id, EnergyWindow.vehicle_id == vehicle.id
                    )
                )
                if w.full_assumed_event_ids and (w.close_day or w.open_day) >= start
            ]
            if not windows:
                continue
            ids = sorted({i for w in windows for i in w.full_assumed_event_ids})
            fills = len(ids)
            events = [
                {
                    "event_id": e.id,
                    "occurred_at": e.occurred_at.isoformat(),
                    "quantity": e.quantity,
                    "unit": e.unit,
                }
                for e in session.scalars(
                    select(EnergyEvent).where(EnergyEvent.id.in_(ids)).order_by(EnergyEvent.occurred_at)
                )
            ]
            cars.append(
                {
                    "vehicle_id": vehicle.id,
                    "registration": vehicle.registration,
                    "windows": len(windows),
                    "fills": fills,
                    "events": events,
                    "text": (
                        f"{vehicle.registration}: {len(windows)} windows rest on {fills} fills whose full "
                        "flag was not stated; they are less certain."
                    ),
                }
            )
    return {"cars": cars, "text": " ".join(c["text"] for c in cars)}


def _car_type_refused(session: Session, owner: Owner, vehicles: list) -> dict:
    loaded = set(
        session.scalars(select(EnergyEvent.vehicle_id).where(EnergyEvent.owner_id == owner.id).distinct())
    )
    known = {v.id: v for v in vehicles}
    cars = {}
    uploads = session.scalars(
        select(Upload)
        .where(Upload.owner_id == owner.id, Upload.kind == "energy")
        .order_by(Upload.id.desc())
        .limit(20)
    )
    for upload in uploads:
        for entry in upload.car_refusals or []:
            vehicle_id = entry["vehicle_id"]
            if vehicle_id in cars or vehicle_id in loaded or vehicle_id not in known:
                continue
            cars[vehicle_id] = {
                "vehicle_id": vehicle_id,
                "registration": known[vehicle_id].registration,
                "rows": entry["rows"],
                "upload_id": upload.id,
                "uploaded_at": upload.uploaded_at.isoformat(),
                "text": entry["text"],
            }
    rows = sorted(cars.values(), key=lambda c: (c["registration"], c["vehicle_id"]))
    return {"cars": rows, "text": " ".join(c["text"] for c in rows)}


def _plain_number(value):
    return str(int(value)) if value == int(value) else str(value)


def _recent_uploads(session: Session, owner: Owner, share: float) -> list:
    out = []
    items = refusals.recent_items(session, owner.id)
    registrations = {
        v.id: v.registration for v in session.scalars(select(Vehicle).where(Vehicle.owner_id == owner.id))
    }
    blocks = rejections.blocks_for(
        session, owner.id, [row.id for how, row in items if how == "upload"], registrations
    )
    for how, row in items:
        if how == "refusal":
            out.append(
                {
                    "upload_id": None,
                    "refusal_id": row.id,
                    "kind": row.kind,
                    "filename": row.filename,
                    "uploaded_at": row.refused_at.isoformat(),
                    "rows_loaded": 0,
                    "rows_rejected": 0,
                    "dates_first": None,
                    "dates_last": None,
                    "text": refusals.refusal_text(row),
                    "numbers_read": None,
                    "numbers_text": None,
                    "fills_text": None,
                    "refused": True,
                    "rejections": None,
                    "mostly_rejected": False,
                    "reason": row.reason,
                    "column": row.column,
                    "line": row.line,
                    "value": row.value,
                    "accepted": row.accepted,
                }
            )
            continue
        upload = row
        first = upload.dates_first.isoformat() if upload.dates_first else None
        last = upload.dates_last.isoformat() if upload.dates_last else None
        if first is None:
            text = f"{upload.filename} ({upload.kind}) has no dates"
        else:
            text = f"{upload.filename} ({upload.kind}) read {first} to {last}"
        rejected = refusals.mostly_rejected(upload, share)
        if rejected:
            text = refusals.rejected_text(upload)
        numbers = json.loads(upload.numbers_read) if upload.numbers_read is not None else None
        out.append(
            {
                "upload_id": upload.id,
                "refusal_id": None,
                "kind": upload.kind,
                "filename": upload.filename,
                "uploaded_at": upload.uploaded_at.isoformat(),
                "rows_loaded": upload.rows_loaded,
                "rows_rejected": upload.rows_rejected,
                "dates_first": first,
                "dates_last": last,
                "text": text,
                "numbers_read": numbers,
                "numbers_text": _numbers_text(numbers),
                "fills_text": _fills_text(upload.fills_read),
                "rows_conflict": upload.rows_conflict,
                "conflicts_text": _conflicts_text(upload.rows_conflict),
                "rejections": blocks[upload.id],
                "refused": False,
                "mostly_rejected": rejected,
                "reason": None,
                "column": None,
                "line": None,
                "value": None,
                "accepted": None,
            }
        )
    return out


def _waiting_rows(checks: dict) -> list:
    found = []
    for kind, key in WAITING_KINDS:
        rows = checks[key]
        if key == "car_type_refused":
            rows = rows["cars"]
        if key == "row_conflicts":
            rows = [r for r in rows["items"] if r["state"] == "open"]
        if key == "unknown_plates":
            rows = [r for r in rows["items"] if r["state"] == "open" or r["reopened"]]
        if key == "after_retirement":
            rows = rows["cars"]
        if key == "fill_inside_trip":
            rows = [r for r in rows if r["state"] == "noted"]
        if key == "odometer_steps":
            rows = [r for r in rows if r["continues"] and r["state"] == "open"]
        if key == "own_references":
            rows = [r for r in rows if r["state"] in ("due", "lapsed")]
        if rows:
            found.append((kind, rows))
    return found


def _waiting_for_you(checks: dict, session: Session | None = None, owner: Owner | None = None) -> dict:
    found = _waiting_rows(checks)
    items = [{"kind": kind, "count": len(rows)} for kind, rows in found]
    total = sum(i["count"] for i in items)
    result = {"total": total, "items": items}
    if session is not None:
        ordered = waiting.order(session, owner.id, found)
        result["decisions"] = len(ordered)
        result["text"] = waiting.count_text(total, len(ordered))
        result["ordered"] = ordered
    else:
        result.update(decisions=0, text=waiting.count_text(0, 0), ordered=[])
    return result


def _priced_order(c):
    if c["flagged"]:
        valued = c["estimated_value"] is not None and not c["value_withheld"]
        figure = c["estimated_value"] if valued else (c["unexplained_km"] or 0)
        return (0, 0 if valued else 1, -figure, c["registration"])
    return (1 if c["held"] else 2, 0, 0, c["registration"])


def _since(as_of: date, day: date | None):
    return None if day is None else max(0, (as_of - day).days)


def _rhythm(session: Session, owner: Owner, as_of: date, min_uploads: int, days_since_upload, stale_days: int):
    uploaded = session.scalars(
        select(Upload.uploaded_at).where(Upload.owner_id == owner.id, Upload.rows_loaded > 0)
    )
    days = sorted({u.date() for u in uploaded if u.date() <= as_of})[-12:]
    if len(days) < min_uploads:
        return None
    gaps = sorted((b - a).days for a, b in zip(days, days[1:]))
    middle = len(gaps) // 2
    median = gaps[middle] if len(gaps) % 2 else (gaps[middle - 1] + gaps[middle]) / 2
    every = max(1, int(median + 0.5))
    text = f"You usually upload about every {every} days; the last upload was {days_since_upload} days ago."
    if every > stale_days:
        text += f" With {every} days between uploads, a leak can run that long before it is seen."
    return {"days": every, "uploads": len(days), "text": text}


def _freshness(
    session: Session, owner: Owner, as_of: date, stale_days: int, rhythm_min_uploads: int = 4
) -> dict:
    found = []
    for kind, model, column in (
        ("trips", GpsTrip, GpsTrip.started_at),
        ("odometer", OdometerReading, OdometerReading.recorded_at),
        ("energy", EnergyEvent, EnergyEvent.occurred_at),
    ):
        for source, latest in counted_by_source(session, owner.id, model, column, as_of):
            day = ist_day(latest)
            days_since = _since(as_of, day)
            found.append(
                {
                    "kind": kind,
                    "source": source,
                    "latest_day": day,
                    "days_since": days_since,
                    "lagging": kind != "odometer" and days_since > stale_days,
                }
            )
    latest_day = max((f["latest_day"] for f in found), default=None)
    uploaded = session.scalar(select(func.max(Upload.uploaded_at)).where(Upload.owner_id == owner.id))
    since_data = _since(as_of, latest_day)
    stale = latest_day is not None and since_data > stale_days
    future_rows, after_retirement_rows = ignored_counts(session, owner.id, as_of)
    ignored_text = None
    if future_rows or after_retirement_rows:
        ignored_text = (
            f"{future_rows} rows dated after {as_of.isoformat()} and {after_retirement_rows} rows dated "
            "after a car's retirement were stored but not counted as checked data."
        )
    message = None
    if stale:
        message = (
            f"Nothing has been checked since {latest_day.isoformat()}. "
            f"The latest data is {since_data} days old. "
            "Cars flagged 0 does not mean the fleet is clean."
        )
    days_since_upload = _since(as_of, uploaded.date()) if uploaded else None
    rhythm = (
        _rhythm(session, owner, as_of, rhythm_min_uploads, days_since_upload, stale_days) if stale else None
    )
    return {
        "as_of": as_of.isoformat(),
        "last_upload_at": uploaded.isoformat() if uploaded else None,
        "days_since_upload": days_since_upload,
        "latest_data_day": latest_day.isoformat() if latest_day else None,
        "days_since_data": since_data,
        "stale_days": stale_days,
        "stale": stale,
        "message": message,
        "rhythm": rhythm,
        "sources": [{**f, "latest_day": f["latest_day"].isoformat()} for f in found],
        "ignored": {
            "future_rows": future_rows,
            "after_retirement_rows": after_retirement_rows,
            "text": ignored_text,
        },
    }


def _report_lag(session: Session, owner: Owner) -> dict:
    rebuilt = owner.last_rebuilt_at.isoformat() if owner.last_rebuilt_at else None
    open_uploads = list(
        session.scalars(
            select(Upload)
            .where(Upload.owner_id == owner.id, Upload.rebuild_state.in_(("pending", "failed")))
            .order_by(Upload.uploaded_at.desc(), Upload.id.desc())
        )
    )
    pending = sum(1 for u in open_uploads if u.rebuild_state == "pending")
    failed = sum(1 for u in open_uploads if u.rebuild_state == "failed")
    latest = open_uploads[0].uploaded_at.isoformat() if open_uploads else None
    message = None
    if open_uploads:
        figures = f"Figures are as of {rebuilt}." if rebuilt else "No figures have been built yet."
        if failed:
            message = (
                f"The rebuild after the upload of {latest} failed, so this report does not include it. "
                f"{figures} Run a rebuild; the file is stored."
            )
        else:
            message = (
                f"The latest upload ({latest}) is not in this report yet. {figures} "
                "Cars flagged 0 does not mean the fleet is clean."
            )
    return {
        "rebuilt_at": rebuilt,
        "pending_uploads": pending,
        "failed_uploads": failed,
        "latest_upload_at": latest,
        "lagging": bool(open_uploads),
        "message": message,
        "uploads": [
            {
                "upload_id": u.id,
                "kind": u.kind,
                "filename": u.filename,
                "uploaded_at": u.uploaded_at.isoformat(),
                "state": u.rebuild_state,
                "error": u.rebuild_error,
            }
            for u in open_uploads[:5]
        ],
    }


def _decisions_headline(session: Session, owner: Owner, vehicles: list, today: date) -> dict:
    start = today - timedelta(days=6)
    end = today
    registrations = {v.id: v.registration for v in vehicles}
    grouped = decisions.by_car(decisions.entries_between(session, owner.id, start, end))
    cars = [
        {"vehicle_id": i, "registration": registrations.get(i, ""), "count": len(rows)}
        for i, rows in sorted(grouped.items(), key=lambda kv: (registrations.get(kv[0], ""), kv[0]))
    ]
    total = decisions.counts([e for rows in grouped.values() for e in rows])
    return {
        "week_count": total["count"],
        "leaving_evidence_out": total["leaving_evidence_out"],
        "from": start.isoformat(),
        "to": end.isoformat(),
        "cars": cars,
    }


def report_end(session: Session, owner: Owner):
    return session.scalar(
        select(func.max(DailyReconciliation.day)).where(
            DailyReconciliation.owner_id == owner.id, DailyReconciliation.state != "no_data"
        )
    ) or session.scalar(
        select(func.max(DailyReconciliation.day)).where(DailyReconciliation.owner_id == owner.id)
    )


@router.get("/fleet/report")
def fleet_report(
    end: date | None = None,
    as_of: date | None = None,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    if end is None:
        end = report_end(session, owner)
    settings = load_settings(session, owner.id)
    freshness = _freshness(
        session,
        owner,
        as_of if as_of is not None else now_ist().date(),
        int(settings.stale_days),
        int(settings.rhythm_min_uploads),
    )
    items = [
        {"key": i["key"], "value": i["value"], "default": i["default"], "overridden": i["overridden"]}
        for i in settings_in_force(session, owner.id)
        if i["overridden"] or i["key"] in ALWAYS_LISTED
    ]
    rebuilt = owner.last_rebuilt_at.isoformat() if owner.last_rebuilt_at else None
    vehicles = list(
        session.scalars(select(Vehicle).where(Vehicle.owner_id == owner.id).order_by(Vehicle.id))
    )
    base = {
        "week_start": None,
        "week_end": None,
        "rebuilt_at": rebuilt,
        "settings_in_force": items,
        "notices": [],
        "checks": {
            "capacity": [_capacity_check(v) for v in vehicles],
            "peer_empty_running": peers_for_owner(session, owner.id, settings),
            "settings_changed": settings_log.checks_block(session, owner.id),
            "source_unit": units.source_unit_block(session, owner.id, {v.id: v.registration for v in vehicles}),
            "fills_no_full": _fills_no_full(session, owner, vehicles, settings),
            "full_assumed": _full_assumed(session, owner, vehicles, settings),
            "car_type_refused": _car_type_refused(session, owner, vehicles),
            "row_conflicts": conflicts.block(session, owner, vehicles),
            "unknown_plates": unknown_plates.block(session, owner),
            "rejection_dismissals": rejection_dismissals.block(
                session, owner, {v.id: v.registration for v in vehicles}
            ),
            "after_retirement": {"cars": [], "text": ""},
            "odometer_silent": {"cars": [], "text": ""},
            "device_overlap": devices.block(session, owner.id, vehicles),
            "shared_meters": UNCHECKED,
            "ratio_reviews_due": [],
            "held_odometer_high": [],
            "baseline_notes": [],
            "event_odometer": [],
            "ev_levels_missing": _ev_levels_missing(session, owner, vehicles),
            "odometer_readings_held": _readings_held(session, owner, vehicles),
            "odometer_trip_meter": [],
            "fill_inside_trip": _fill_inside_trip(session, owner, vehicles),
            "energy_time_meanings": time_meaning.block(session, owner.id),
            "fuel_type_unchecked": _fuel_type_unchecked(session, owner, vehicles),
            "standby_notes": [],
            "energy_low": _energy_low(session, owner, vehicles),
            "starting_values": starting_values.empty_block(
                session, owner.id, settings, None, date.fromisoformat(freshness["as_of"])
            ),
            "own_references": _own_references(session, owner, vehicles, settings),
            "implausible_trips": _implausible_trips(session, owner, vehicles),
            "fills_held": _fills_held(session, owner, vehicles),
            "odometer_steps": _odometer_steps(session, owner, vehicles),
            "registration_matches_held": _registration_matches_held(session, owner),
            "recent_uploads": _recent_uploads(session, owner, settings.upload_reject_share),
            "energy_status": _energy_status(session, owner, vehicles),
            "energy_reported_cancelled": _energy_reported_cancelled(session, owner, vehicles),
            "odometer_resolution": _odometer_resolution(
                session,
                owner,
                vehicles,
                date.fromisoformat(freshness["as_of"]),
                settings.resolution_cap_share,
            ),
        },
        "headline": {
            "week_start": None,
            "week_end": None,
            "rebuilt_at": rebuilt,
            "freshness": freshness,
            "report_lag": _report_lag(session, owner),
            "refused_files": refusals.refused_files(session, owner.id, settings.upload_reject_share),
            "rejected_rows": rejections.headline_block(
                session, owner.id, settings, {v.id: v.registration for v in vehicles}
            ),
            "odometer_silent": {"cars": [], "text": ""},
            "after_retirement": {"cars": [], "text": ""},
            "source_unit": {"items": [], "text": ""},
            "value_not_estimated": {"cars": [], "text": ""},
            "cars_flagged": _named([]),
            "cars_watched": _named([]),
            "cars_held": _named([]),
            "learning_cars": _named([]),
            "earlier_flags": {"count": 0, "latest_last_as_of": None},
            "long_running_watch": [],
            "held_odometer_high": _named([]),
            "readings_held": _named([]),
            "odometer_trip_meter": _named([]),
            "standby_notes": _named([]),
            "cars_energy_low": _named([]),
            "flags_on_starting_values": _named([]),
            "trips_undecided": _named([]),
            "waiting_for_you": {"total": 0, "items": [], "decisions": 0, "text": "0 items, 0 decisions", "ordered": []},
            "not_fully_checked": {"count": 0, "cars": []},
            "standing_notices": 0,
            "decisions": {"week_count": 0, "leaving_evidence_out": 0, "from": None, "to": None, "cars": []},
            "checked_building": {"count": 0, "cars": []},
            "estimated_value_total": None,
        },
        "cars": [],
        "cars_flagged": 0,
        "cars_watched": 0,
    }
    today = date.fromisoformat(freshness["as_of"])
    age_days = int(settings.hold_age_days)
    base["headline"]["source_unit"] = base["checks"]["source_unit"]
    base["checks"]["odometer_silent"] = silence.block(
        session, owner.id, vehicles, today, int(settings.odometer_silent_days)
    )
    base["headline"]["odometer_silent"] = silence.headline(base["checks"]["odometer_silent"])
    base["checks"]["rejection_dismissals"] = rejection_dismissals.block(
        session, owner, {v.id: v.registration for v in vehicles}
    )
    base["checks"]["after_retirement"] = retirement.block(session, owner, vehicles, today)
    base["headline"]["after_retirement"] = retirement.headline(base["checks"]["after_retirement"])
    silent_by_car = {c["vehicle_id"]: c["text"] for c in base["checks"]["odometer_silent"]["cars"]}
    withheld_ids = units.withheld_vehicle_ids(session, owner.id)
    fills_loaded = set(
        session.scalars(select(EnergyEvent.vehicle_id).where(EnergyEvent.owner_id == owner.id).distinct())
    )
    base["headline"]["decisions"] = _decisions_headline(session, owner, vehicles, today)
    building = building_rows(
        open_checked_flags(session, owner.id), {v.id: v.registration for v in vehicles}, settings
    )
    base["headline"]["checked_building"] = {"count": len(building), "cars": building}
    if end is None:
        add_waiting(session, owner.id, base["checks"], today)
        base["headline"]["waiting_for_you"] = _waiting_for_you(base["checks"], session, owner)
        base["checks"]["odometer_trip_meter"] = _trip_meter(base["checks"]["odometer_readings_held"])
        base["headline"]["odometer_trip_meter"] = _named(base["checks"]["odometer_trip_meter"])
        base["headline"]["not_fully_checked"] = not_fully_checked(base["checks"], vehicles, age_days)
        _add_period(
            base["headline"],
            _period_block(owner, base["headline"]["report_lag"], freshness["as_of"], None, None, None),
            None,
        )
        return add_twins(base)
    start = end - timedelta(days=6)
    base["week_start"] = start.isoformat()
    base["week_end"] = end.isoformat()
    base["headline"]["week_start"] = start.isoformat()
    base["headline"]["week_end"] = end.isoformat()
    base["checks"]["standby_notes"] = _standby_notes(session, owner, vehicles, settings, start, end)
    base["notices"] = [
        {
            "day": n["day"],
            "problem": n["problem"],
            "kind": n["kind"],
            "cars_affected": n["cars_affected"],
            "cars_assessed": n["cars_assessed"],
            "run_days": n["run_days"],
            "standing": n["standing"],
            "message": n["message"],
            "held_flags": n["held_flags"],
            "car_checks": n["car_checks"],
        }
        for n in notice_rows(session, owner, start, end)
    ]
    base["checks"]["held_odometer_high"] = sorted(
        {c["vehicle_id"] for n in base["notices"] for c in n["car_checks"] if c["high"] is True}
    )
    rows = list(
        session.scalars(
            select(DailyReconciliation)
            .where(
                DailyReconciliation.owner_id == owner.id,
                DailyReconciliation.day >= start,
                DailyReconciliation.day <= end,
            )
            .order_by(DailyReconciliation.day)
        )
    )
    flags = list(
        session.scalars(
            select(Flag)
            .where(
                Flag.owner_id == owner.id,
                Flag.first_as_of <= end,
                or_(
                    Flag.last_as_of >= start,
                    and_(Flag.tier == "watch", Flag.status == "open"),
                ),
            )
            .order_by(Flag.first_as_of, Flag.id)
        )
    )
    days_of_data = used_days.days_of_data(session, owner.id)
    rhythm_of = used_days.recent_used(session, owner.id, int(settings.learning_rhythm_days))
    learning_days = int(settings.learning_days)
    earlier = session.execute(
        select(func.count(), func.max(Flag.last_as_of)).where(
            Flag.owner_id == owner.id,
            Flag.tier == "flag",
            Flag.status != "withdrawn",
            Flag.last_as_of < start,
        )
    ).one()
    currency = session.scalar(
        select(EnergyPrice.currency).where(EnergyPrice.owner_id == owner.id).order_by(EnergyPrice.id)
    )
    priced = currency is not None
    cars = []
    for vehicle in vehicles:
        if (
            vehicle.retired_on is not None
            and vehicle.retired_on < end
            and not any(f.vehicle_id == vehicle.id for f in flags)
        ):
            continue
        mine = [r for r in rows if r.vehicle_id == vehicle.id]
        live_all = [f for f in flags if f.vehicle_id == vehicle.id and f.status != "withdrawn"]
        live = [f for f in live_all if f.tier == "flag"]
        persistent = [
            f
            for f in live_all
            if f.kind == "distance_persistent" and f.tier == "flag" and f.status == "open"
        ]
        watch = [
            f
            for f in live_all
            if f.tier == "watch"
            and not f.suppressed_by_notice
            and not any(
                p.first_as_of <= f.last_as_of and f.first_as_of <= p.last_as_of for p in persistent
            )
        ]
        withdrawn = [f for f in flags if f.vehicle_id == vehicle.id and f.status == "withdrawn"]
        own = [f for f in live if not f.suppressed_by_notice]
        held = [f for f in live if f.suppressed_by_notice]
        counts = {state: 0 for state in STATES}
        for r in mine:
            counts[r.state] = counts.get(r.state, 0) + 1
        km_items = [f.unexplained_km for f in own if f.unexplained_km is not None]
        coverages = [r.coverage for r in mine if r.coverage != "none"]
        sources = sorted({r.trip_source for r in mine if r.trip_source})
        odometer = next((r.odometer_source for r in reversed(mine) if r.odometer_source), None)
        settling = sum(1 for r in mine if r.settling)
        used_in_week = count_used_days(mine)
        cars.append(
            {
                "vehicle_id": vehicle.id,
                "registration": vehicle.registration,
                "energy_type": vehicle.energy_type,
                "fills_loaded": vehicle.id in fills_loaded,
                "odometer_silent": vehicle.id in silent_by_car,
                "odometer_silent_text": silent_by_car.get(vehicle.id),
                "retired_on": vehicle.retired_on.isoformat() if vehicle.retired_on else None,
                "fact_changes": car_facts.fact_changes(session, vehicle),
                "formerly": registrations.formerly(session, vehicle),
                "corrections": corrections.corrections_for_car(session, vehicle.id),
                "flagged": bool(own),
                "flags": [_flag_row(session, f, priced, settings) for f in own],
                "held": [_flag_row(session, f, priced, settings) for f in held],
                "watch": [_flag_row(session, f, priced, settings) for f in watch],
                "withdrawn": [_withdrawn_row(session, f) for f in withdrawn],
                "unexplained_km": round(sum(km_items), 1) if km_items else None,
                "unexplained_energy": _energy_total(own),
                "state_counts": counts,
                "coverage": coverages[-1] if coverages else "none",
                "sources": {"trips": sources, "odometer": odometer},
                "revised_days": sum(1 for r in mine if r.revision_count > 0),
                "settling_days": settling,
                "settling_label": SETTLING_LABEL if settling else None,
                "steady_ratio": _steady(session, vehicle),
                "capacity_recorded": vehicle.capacity_qty is not None,
                "baseline_note": _baseline_note(session, vehicle),
                "readings_held": sum(
                    1 for h in base["checks"]["odometer_readings_held"] if h["vehicle_id"] == vehicle.id
                ),
                "standby_notes": sum(
                    1 for n in base["checks"]["standby_notes"] if n["vehicle_id"] == vehicle.id
                ),
                "trips_undecided": sum(
                    1 for n in base["checks"]["implausible_trips"] if n["vehicle_id"] == vehicle.id
                ),
                "checked_times": checked_times(session, owner.id, vehicle.id, today, settings),
                "days_of_data": days_of_data.get(vehicle.id, 0),
                "value_withheld": vehicle.id in withheld_ids,
                "learning": days_of_data.get(vehicle.id, 0) < learning_days,
                "learning_text": (
                    learning_text(days_of_data.get(vehicle.id, 0), learning_days, *rhythm_of.get(vehicle.id, (0, 0)))
                    if days_of_data.get(vehicle.id, 0) < learning_days
                    else None
                ),
                "used_days": used_in_week,
                "too_few_to_judge": too_few(used_in_week, settings.min_used_days),
                "too_few_text": too_few_text(used_in_week) if too_few(used_in_week, settings.min_used_days) else None,
            }
        )
    if priced:
        for c, vehicle_flags in ((c, [f for f in flags if f.vehicle_id == c["vehicle_id"]]) for c in cars):
            own_rows = [
                f
                for f in vehicle_flags
                if f.status != "withdrawn" and f.tier == "flag" and not f.suppressed_by_notice
            ]
            values = [f.estimated_value for f in own_rows if f.estimated_value is not None]
            c["estimated_value"] = round(sum(values), 2) if values else None
            c["value_partial"] = any(f.estimated_value is None for f in own_rows)
        cars.sort(key=_priced_order)
    else:
        cars.sort(key=lambda c: (not c["flagged"], not c["held"], c["registration"]))
    base["cars"] = cars
    base["checks"]["baseline_notes"] = [c["vehicle_id"] for c in cars if c["baseline_note"]]
    base["checks"]["event_odometer"] = _event_odometer(session, owner)
    base["checks"]["ratio_reviews_due"] = [
        c["vehicle_id"] for c in cars if c["steady_ratio"]["review_state"] in ("due", "overdue", "outside_band")
    ]
    high = set(base["checks"]["held_odometer_high"])
    base["headline"]["cars_flagged"] = _named([c for c in cars if c["flagged"]])
    base["headline"]["cars_watched"] = _named([c for c in cars if c["watch"] and not c["flagged"]])
    base["headline"]["cars_held"] = _named([c for c in cars if c["held"]])
    low_ids = {i["vehicle_id"] for i in base["checks"]["energy_low"] if i["kind"] == "energy_low"}
    base["headline"]["cars_energy_low"] = _named([c for c in cars if c["vehicle_id"] in low_ids])
    base["headline"]["learning_cars"] = _named([c for c in cars if c["learning"]])
    base["headline"]["earlier_flags"] = {
        "count": earlier[0],
        "latest_last_as_of": earlier[1].isoformat() if earlier[1] else None,
    }
    base["headline"]["long_running_watch"] = sorted(
        (
            {
                "vehicle_id": c["vehicle_id"],
                "registration": c["registration"],
                "flag_id": w["id"],
                "running_km": w["running_km"],
                "weeks_building": w["weeks_building"],
                "building_days": w["building_days"],
            }
            for c in cars
            for w in c["watch"]
            if w["long_running"] and w["status"] == "open"
        ),
        key=lambda r: (-(r["running_km"] or 0), r["registration"]),
    )
    flagged_cars = [c for c in cars if c["flagged"] and not c["value_withheld"]]
    base["headline"]["value_not_estimated"] = units.value_not_estimated(
        [
            {"vehicle_id": c["vehicle_id"], "registration": c["registration"]}
            for c in cars
            if c["flagged"] and c["value_withheld"]
        ]
    )
    if priced and flagged_cars and all(
        c["estimated_value"] is not None and not c["value_partial"] for c in flagged_cars
    ):
        base["headline"]["estimated_value_total"] = round(sum(c["estimated_value"] for c in flagged_cars), 2)
    if priced:
        base["headline"]["value_currency"] = currency
    base["headline"]["held_odometer_high"] = _named([c for c in cars if c["vehicle_id"] in high])
    base["headline"]["readings_held"] = _named([c for c in cars if c["readings_held"] > 0])
    base["headline"]["standby_notes"] = {
        "count": len(base["checks"]["standby_notes"]),
        "cars": [
            {"vehicle_id": c["vehicle_id"], "registration": c["registration"]}
            for c in cars
            if c["standby_notes"] > 0
        ],
    }
    base["headline"]["trips_undecided"] = {
        "count": len(base["checks"]["implausible_trips"]),
        "cars": [
            {"vehicle_id": c["vehicle_id"], "registration": c["registration"]}
            for c in cars
            if c["trips_undecided"] > 0
        ],
    }
    add_waiting(session, owner.id, base["checks"], today)
    base["headline"]["waiting_for_you"] = _waiting_for_you(base["checks"], session, owner)
    base["checks"]["odometer_trip_meter"] = _trip_meter(base["checks"]["odometer_readings_held"])
    base["headline"]["odometer_trip_meter"] = _named(base["checks"]["odometer_trip_meter"])
    base["headline"]["not_fully_checked"] = not_fully_checked(base["checks"], vehicles, age_days)
    base["headline"]["standing_notices"] = sum(1 for n in base["notices"] if n["standing"])
    base["cars_flagged"] = sum(1 for c in cars if c["flagged"])
    base["cars_watched"] = sum(1 for c in cars if c["watch"] and not c["flagged"])
    starting = starting_values.starting_keys(session, owner.id)
    resting = []
    for c in cars:
        on_start = False
        for bucket in ("flags", "held", "watch"):
            for row in c[bucket]:
                row["rests_on"] = starting_values.rests_on(starting_values.row_kinds(row), starting, settings)
                on_start = on_start or bool(row["rests_on"])
        open_rows = [r for r in c["flags"] + c["held"] if r["status"] == "open"]
        if c["learning"] and on_start and open_rows:
            resting.append(c)
    for row in [r for r in base["checks"]["energy_low"] if r["kind"] == "energy_low"]:
        row["rests_on"] = starting_values.rests_on(("note:energy_low", "window:low"), starting, settings)
    base["checks"]["starting_values"] = starting_values.block(
        session, owner.id, settings, base["checks"], cars, base["notices"], end, today
    )
    base["headline"]["flags_on_starting_values"] = _named(resting)
    _add_period(
        base["headline"],
        _period_block(
            owner, base["headline"]["report_lag"], freshness["as_of"], start, end, report_end(session, owner) or end
        ),
        start,
    )
    return add_twins(base)
