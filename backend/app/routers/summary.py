from collections import defaultdict
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.engine.figures import FIGURES_NOTE, add_twins, shown
from app.engine import used_days
from app.engine.used_days import count_used_days, learning_text, too_few, too_few_text
from app.auth import current_owner
from app.config import load_settings
from app.db import get_session
from app.engine.distance import WITHIN_ROUNDING, is_compared
from app.engine.duplicates import LEFT_OUT
from app.engine.explain import LOW_STATE_LABEL, low_window_text, mixed_label, time_not_stated_label
from app.engine.money import price_in_force
from app.freshness import counted, latest_counted
from app.models import (
    DailyReconciliation,
    EnergyEvent,
    EnergyEventResult,
    EnergyNotCounted,
    EnergyPrice,
    EnergyWindow,
    Flag,
    Owner,
    ReconciliationInterval,
    Vehicle,
)
from app.routers.fleet import (
    STATES,
    _energy_reported_cancelled,
    _fills_held,
    _full_assumed,
    _odometer_steps,
    _freshness,
    _implausible_trips,
    _readings_held,
    _registration_matches_held,
    _report_lag,
)
from app.services import conflicts, decisions, devices, export, periods, silence, refusals, rejections, settings_log, units
from app.services.action_refusals import refuse
from app.services.checked import checked_times, energy_status_message, open_checked_flags, since_check_row
from app.services.holds import add_conflict_waiting, add_waiting, not_fully_checked, not_fully_checked_text
from app.services.peers import peers_for_owner
from app.services.rebuild import _distance_view
from app.timeutil import ist_day, now_ist

router = APIRouter()

PERIODS = {"week": 7, "month": 30}
LAST_MONTH = periods.LAST_MONTH
MAX_RANGE_DAYS = 366
JUDGED_STATES = ("ok", "gap", "uncertain", "low")
APART_FLOOR_KM = 0.005


def _round(value):
    return None if value is None else round(value, 2)


def _resolve(period, start, end, reference, latest, default_end):
    if period is not None and period not in PERIODS and period != LAST_MONTH:
        raise HTTPException(status_code=422, detail="period must be week, month or last_month")
    if period == LAST_MONTH:
        if start is not None or end is not None:
            raise HTTPException(status_code=422, detail="last_month cannot be given with start or end")
        return periods.resolve(LAST_MONTH, reference, latest)
    if period is not None and start is not None:
        raise HTTPException(status_code=422, detail="period cannot be given with start")
    if (start is None) != (end is None) and start is not None:
        raise HTTPException(status_code=422, detail="start and end are both required for a range")
    if start is not None:
        if start > end:
            raise HTTPException(status_code=422, detail="start must not be after end")
        if (end - start).days + 1 > MAX_RANGE_DAYS:
            raise HTTPException(status_code=422, detail=f"a range is at most {MAX_RANGE_DAYS} days")
        return periods.resolve("range", reference, latest, start, end)
    name = period or "week"
    if end is None:
        return periods.resolve(name, reference, default_end)
    return periods.resolve(name, reference, latest, end=end)


def reference_date(as_of):
    today = now_ist().date()
    if as_of is not None and as_of > today:
        refuse(
            422,
            f"as_of cannot be in the future: {as_of.isoformat()} is after {today.isoformat()}; "
            "nothing was changed.",
        )
    return as_of if as_of is not None else today


def _days_block(rows, days_in_period, counted_intervals):
    by_state = {state: 0 for state in STATES}
    problems = defaultdict(int)
    for r in rows:
        by_state[r.state] = by_state.get(r.state, 0) + 1
        if r.problem and r.problem != "none":
            problems[r.problem] += 1
    judged = sum(1 for r in rows if _distance_view(r.state, r.problem)[0] in ("ok", "gap"))
    judged_intervals = {i.id for i in counted_intervals if i.state in ("ok", "gap")}
    judged_in_interval = sum(1 for r in rows if r.state == "interval" and r.interval_id in judged_intervals)
    not_judged = len(rows) - judged - judged_in_interval
    return {
        "with_rows": len(rows),
        "no_row": days_in_period - len(rows),
        "by_state": by_state,
        "problems": dict(sorted(problems.items())),
        "settling": sum(1 for r in rows if r.settling),
        "baseline_changed": sum(1 for r in rows if r.reason == "baseline_changed"),
        "reading_held": sum(1 for r in rows if r.reason == "reading_held"),
        "trip_excluded": sum(1 for r in rows if r.reason == "trip_excluded"),
        "fleet_held": sum(1 for r in rows if r.fleet_hold is not None),
        "revised": sum(1 for r in rows if r.revision_count > 0),
        "judged": judged,
        "judged_in_interval": judged_in_interval,
        "not_judged": not_judged,
        "caveat": (
            f"{not_judged} of {len(rows)} days were not judged for distance; they are not counted as ok."
            if not_judged
            else None
        ),
    }


def _add(total, value):
    if value is None:
        return total
    return (total or 0.0) + value


def _unchecked_ids(session: Session, owner: Owner, age_days: int, as_of: date, silent_days: int):
    vehicles = list(session.scalars(select(Vehicle).where(Vehicle.owner_id == owner.id)))
    checks = {
        "implausible_trips": _implausible_trips(session, owner, vehicles),
        "odometer_readings_held": _readings_held(session, owner, vehicles),
        "fills_held": _fills_held(session, owner, vehicles),
        "energy_reported_cancelled": _energy_reported_cancelled(session, owner, vehicles),
        "odometer_steps": _odometer_steps(session, owner, vehicles),
        "fill_inside_trip": [],
        "event_odometer": [],
        "registration_matches_held": _registration_matches_held(session, owner),
        "row_conflicts": conflicts.block(session, owner, vehicles),
        "unknown_plates": {"items": []},
        "odometer_silent": silence.block(session, owner.id, vehicles, as_of, silent_days),
    }
    add_waiting(session, owner.id, checks, now_ist().date())
    return {c["vehicle_id"]: c for c in not_fully_checked(checks, vehicles, age_days)["cars"]}


def _why_apart(row):
    if row.problem == "implausible_trip":
        return "trip_waiting"
    if row.problem == "odometer_backward":
        return "odometer_went_back"
    if row.problem == "odometer_stalled":
        return "odometer_did_not_move"
    if row.reason == "reset_boundary":
        return "odometer_reset"
    return "no_reading"


def _reason_rows(reasons):
    return [
        {"why": why, "days": found["days"], "gps_km": _round(found["gps_km"])}
        for why, found in sorted(reasons.items())
    ]


def _not_compared(rows, outside_ids):
    reasons = defaultdict(lambda: {"days": 0, "gps_km": 0.0})
    days = 0
    total = 0.0
    for r in rows:
        apart = r.gps_apart_km or 0.0
        parts = [(_why_apart(r), apart)]
        if r.interval_id in outside_ids:
            parts.append(("reading_after_period", (r.gps_km or 0.0) - apart))
        counted = [(why, km) for why, km in parts if km > APART_FLOOR_KM]
        for why, km in counted:
            reasons[why]["days"] += 1
            reasons[why]["gps_km"] += km
            total += km
        days += 1 if counted else 0
    return {"days": days, "gps_km": _round(total), "reasons": _reason_rows(reasons)}


def _empty_split():
    return {
        "on_gap_days": {"days": 0, "km": None, "settling_days": 0, "fleet_held_days": 0},
        "within_tolerance": {"days": 0, "km": None, "of_which_rounding_km": None},
        "learning": {"days": 0, "km": None},
    }


def _distance_block(rows, counted_intervals, members, outside_ids):
    units = []
    for r in rows:
        if r.interval_id is None and is_compared(r.unexplained_km, r.gps_surplus_km, r.problem):
            units.append((r, 1, [r]))
    for i in counted_intervals:
        if is_compared(i.unexplained_km, i.gps_surplus_km, i.problem):
            units.append((i, i.days, members.get(i.id, [])))
    figures = {"gps_km": None, "odometer_km": None, "unexplained_km": None, "gps_exceeds_odometer_km": None}
    split = _empty_split()
    compared_days = 0
    ratio_km = None
    for unit, days, unit_rows in units:
        compared_days += days
        figures["gps_km"] = _add(figures["gps_km"], unit.gps_km)
        figures["odometer_km"] = _add(figures["odometer_km"], unit.odo_km)
        figures["unexplained_km"] = _add(figures["unexplained_km"], unit.unexplained_km)
        figures["gps_exceeds_odometer_km"] = _add(figures["gps_exceeds_odometer_km"], unit.gps_surplus_km)
        state = _distance_view(unit.state, unit.problem)[0]
        part = {"gap": "on_gap_days", "calibrating": "learning"}.get(state, "within_tolerance")
        split[part]["days"] += days
        split[part]["km"] = _add(split[part]["km"], unit.unexplained_km)
        if part == "within_tolerance" and unit.reason == WITHIN_ROUNDING:
            split[part]["of_which_rounding_km"] = _add(split[part]["of_which_rounding_km"], unit.unexplained_km)
        if part == "on_gap_days":
            split[part]["settling_days"] += sum(1 for r in unit_rows if r.settling)
            split[part]["fleet_held_days"] += sum(1 for r in unit_rows if r.fleet_hold is not None)
        if unit.steady_ratio is not None and unit.unexplained_km is not None and unit.excess_km is not None:
            ratio_km = _add(ratio_km, unit.unexplained_km - unit.excess_km)
    if compared_days:
        for part in split.values():
            part["km"] = _round(part["km"] or 0.0)
        within = split["within_tolerance"]
        within["of_which_rounding_km"] = _round(within["of_which_rounding_km"] or 0.0)
    sources = sorted({r.trip_source for r in rows if r.trip_source} | {i.trip_source for i in counted_intervals if i.trip_source})
    coverages = [r.coverage for r in rows if r.coverage != "none"]
    odometer = next((r.odometer_source for r in reversed(rows) if r.odometer_source), None)
    return {
        "compared_days": compared_days,
        **{k: _round(v) for k, v in figures.items()},
        "split": split,
        "not_compared": _not_compared(rows, outside_ids),
        "includes_empty_running": any(unit.coverage == "paid_only" for unit, _, _ in units),
        "ratio_covered_km": _round(ratio_km),
        "trip_sources": sources,
        "odometer_source": odometer,
        "coverage": coverages[-1] if coverages else "none",
    }


def _total_distance(blocks):
    total = {
        "compared_days": sum(b["compared_days"] for b in blocks),
        "gps_km": None,
        "odometer_km": None,
        "unexplained_km": None,
        "gps_exceeds_odometer_km": None,
    }
    split = _empty_split()
    reasons = defaultdict(lambda: {"days": 0, "gps_km": 0.0})
    days = 0
    km = 0.0
    for block in blocks:
        for key in ("gps_km", "odometer_km", "unexplained_km", "gps_exceeds_odometer_km"):
            total[key] = _add(total[key], block[key])
        for name, part in block["split"].items():
            for field, value in part.items():
                is_km = field.endswith("km")
                split[name][field] = _add(split[name][field], value) if is_km else split[name][field] + value
        days += block["not_compared"]["days"]
        km += block["not_compared"]["gps_km"]
        for reason in block["not_compared"]["reasons"]:
            reasons[reason["why"]]["days"] += reason["days"]
            reasons[reason["why"]]["gps_km"] += reason["gps_km"]
    for key in ("gps_km", "odometer_km", "unexplained_km", "gps_exceeds_odometer_km"):
        total[key] = _round(total[key])
    for part in split.values():
        for field in part:
            if field.endswith("km"):
                part[field] = _round(part[field])
    total["split"] = split
    total["not_compared"] = {"days": days, "gps_km": _round(km), "reasons": _reason_rows(reasons)}
    return total


def _is_judged(window, closed_ids):
    if window.expected_qty is None:
        return False
    if window.state == "netted":
        return window.netted_with_id in closed_ids
    return window.state in JUDGED_STATES


def _why_not_judged(window):
    if window.state == "netted":
        return "netted_partner_outside"
    return window.reason or window.state


def _energy_figures(windows, closed_ids):
    judged = [w for w in windows if _is_judged(w, closed_ids)]
    left = [w for w in windows if not _is_judged(w, closed_ids)]
    reasons = defaultdict(lambda: {"windows": 0, "qty": 0.0})
    for w in left:
        reasons[_why_not_judged(w)]["windows"] += 1
        reasons[_why_not_judged(w)]["qty"] += w.used_qty or 0
    unconfirmed = sum(w.gap_qty for w in judged if w.state == "uncertain" and (w.gap_qty or 0) > 0)
    return {
        "used_qty": _round(sum(w.used_qty or 0 for w in judged)) if judged else None,
        "expected_qty": _round(sum(w.expected_qty for w in judged)) if judged else None,
        "gap_qty": _round(sum(w.gap_qty or 0 for w in judged)) if judged else None,
        "gap_unconfirmed_qty": _round(unconfirmed) if judged else None,
        "windows_judged": len(judged),
        "windows_not_judged": len(left),
        "not_judged_qty": _round(sum(w.used_qty or 0 for w in left)),
        "not_judged": [
            {"why": why, "windows": found["windows"], "qty": _round(found["qty"])}
            for why, found in sorted(reasons.items())
        ],
    }


def _key(item):
    return (item.energy_type, item.unit, item.measure_point)


def _key_order(key):
    return tuple(str(p) for p in key)


def _energy_entries(closed, opened):
    closed_ids = {w.id for w in closed}
    groups = defaultdict(list)
    for w in closed:
        groups[_key(w)].append(w)
    for w in opened:
        groups.setdefault(_key(w), [])
    entries = []
    for key in sorted(groups, key=_key_order):
        members = groups[key]
        sources = {w.efficiency_source for w in members if w.efficiency_source}
        entries.append(
            {
                "energy_type": key[0],
                "unit": key[1],
                "measure_point": key[2],
                **_energy_figures(members, closed_ids),
                "efficiency_source": (next(iter(sources)) if len(sources) == 1 else ("mixed" if sources else None)),
                "is_estimate": any(w.is_estimate for w in members),
            }
        )
    return entries


def _low_text(w):
    if w.state != "low":
        return None
    return low_window_text(
        w.unit,
        w.used_qty,
        w.expected_qty,
        w.distance_km,
        w.open_day.isoformat(),
        w.close_day.isoformat(),
        w.gap_pct,
    )


def _window_row(w):
    return {
        "id": w.id,
        "energy_type": w.energy_type,
        "unit": w.unit,
        "measure_point": w.measure_point,
        "opened_at": w.opened_at.isoformat() if w.opened_at else None,
        "closed_at": w.closed_at.isoformat() if w.closed_at else None,
        "used_qty": w.used_qty,
        "expected_qty": w.expected_qty,
        "gap_qty": w.gap_qty,
        "state": w.state,
        "reason": w.reason,
        "is_estimate": w.is_estimate,
        "parts": w.parts,
        "loss_uncertainty_qty": w.loss_uncertainty_qty,
        "label": mixed_label(w.parts) if w.parts else None,
        "state_label": LOW_STATE_LABEL if w.state == "low" else None,
        "time_label": None if w.boundary_time_stated else time_not_stated_label(w.boundary_sources),
        "text": _low_text(w),
    }


def _merge_energy(entries):
    merged = {}
    reasons = defaultdict(lambda: defaultdict(lambda: {"windows": 0, "qty": 0.0}))
    for e in entries:
        key = (e["energy_type"], e["unit"], e["measure_point"])
        if key not in merged:
            merged[key] = {
                "energy_type": e["energy_type"],
                "unit": e["unit"],
                "measure_point": e["measure_point"],
                "used_qty": None,
                "expected_qty": None,
                "gap_qty": None,
                "gap_unconfirmed_qty": None,
                "windows_judged": 0,
                "windows_not_judged": 0,
                "not_judged_qty": 0.0,
            }
        for field in ("used_qty", "expected_qty", "gap_qty", "gap_unconfirmed_qty", "not_judged_qty"):
            merged[key][field] = _add(merged[key][field], e[field])
        merged[key]["windows_judged"] += e["windows_judged"]
        merged[key]["windows_not_judged"] += e["windows_not_judged"]
        for reason in e["not_judged"]:
            reasons[key][reason["why"]]["windows"] += reason["windows"]
            reasons[key][reason["why"]]["qty"] += reason["qty"]
    result = []
    for key in sorted(merged, key=_key_order):
        entry = merged[key]
        for field in ("used_qty", "expected_qty", "gap_qty", "gap_unconfirmed_qty", "not_judged_qty"):
            entry[field] = _round(entry[field])
        entry["not_judged"] = [
            {"why": why, "windows": found["windows"], "qty": _round(found["qty"])}
            for why, found in sorted(reasons[key].items())
        ]
        result.append(entry)
    return result


def _default_end(session: Session, owner: Owner):
    row_day = session.scalar(
        select(func.max(DailyReconciliation.day)).where(
            DailyReconciliation.owner_id == owner.id,
            or_(DailyReconciliation.state != "no_data", DailyReconciliation.gps_apart_km > APART_FLOOR_KM),
        )
    )
    fill = latest_counted(session, owner.id, EnergyEvent, EnergyEvent.occurred_at, now_ist().date())
    found = [d for d in (row_day, ist_day(fill) if fill else None) if d is not None]
    if found:
        return max(found)
    return session.scalar(
        select(func.max(DailyReconciliation.day)).where(DailyReconciliation.owner_id == owner.id)
    )


def _event_key(event):
    return (event.energy_type, event.unit, event.measure_point)


def _recorded_entry(key, members, held_ids, prices):
    held = [e for e in members if e.id in held_ids]
    free = [e for e in members if e.id not in held_ids]
    value = 0.0
    currency = None
    unpriced = 0
    if key[2] != "battery":
        for event in free:
            price = price_in_force(prices, event.energy_type, ist_day(event.occurred_at))
            if price is None or price["unit"] != event.unit:
                unpriced += 1
                continue
            value += event.quantity * price["price_per_unit"]
            currency = price["currency"]
    priced = bool(free) and key[2] != "battery" and not unpriced
    return {
        "energy_type": key[0],
        "unit": key[1],
        "measure_point": key[2],
        "events": len(members),
        "quantity": _round(sum(e.quantity for e in members)),
        "held_events": len(held),
        "held_quantity": _round(sum(e.quantity for e in held)),
        "value": _round(value) if priced else None,
        "currency": currency if priced else None,
        "unpriced_events": unpriced,
    }


def _recorded(session: Session, owner: Owner, vehicles: list, first, last):
    retired = {v.id: v.retired_on for v in vehicles}
    today = now_ist().date()
    prices = [
        {
            "energy_type": p.energy_type,
            "unit": p.unit,
            "price_per_unit": p.price_per_unit,
            "currency": p.currency,
            "effective_from": p.effective_from,
        }
        for p in session.scalars(select(EnergyPrice).where(EnergyPrice.owner_id == owner.id))
    ]
    held_ids = set(
        session.scalars(
            select(EnergyEventResult.energy_event_id).where(
                EnergyEventResult.owner_id == owner.id, EnergyEventResult.held.is_(True)
            )
        )
    )
    groups = defaultdict(lambda: defaultdict(list))
    for event in session.scalars(select(EnergyEvent).where(EnergyEvent.owner_id == owner.id)):
        if not counted(event.occurred_at, retired.get(event.vehicle_id), today):
            continue
        if first <= ist_day(event.occurred_at) <= last:
            groups[event.vehicle_id][_event_key(event)].append(event)
    return {
        vehicle_id: [
            _recorded_entry(key, keys[key], held_ids, prices) for key in sorted(keys, key=_key_order)
        ]
        for vehicle_id, keys in groups.items()
    }


def _merge_recorded(entries):
    groups = defaultdict(list)
    for e in entries:
        groups[(e["energy_type"], e["unit"], e["measure_point"])].append(e)
    result = []
    for key in sorted(groups, key=_key_order):
        members = groups[key]
        values = [e["value"] for e in members if e["value"] is not None]
        unvalued = any(e["value"] is None and e["events"] > e["held_events"] for e in members)
        shown = bool(values) and not unvalued
        result.append(
            {
                "energy_type": key[0],
                "unit": key[1],
                "measure_point": key[2],
                "events": sum(e["events"] for e in members),
                "quantity": _round(sum(e["quantity"] for e in members)),
                "held_events": sum(e["held_events"] for e in members),
                "held_quantity": _round(sum(e["held_quantity"] for e in members)),
                "value": _round(sum(values)) if shown else None,
                "currency": next((e["currency"] for e in members if e["currency"]), None) if shown else None,
                "unpriced_events": sum(e["unpriced_events"] for e in members),
            }
        )
    return result


def _energy_name(e):
    return f"{e['energy_type']} {e['unit']}{' (' + e['measure_point'] + ')' if e['measure_point'] else ''}"


WINDOW_WHY = {"netted_partner_outside": "the window it is netted with is outside this period"}

NOT_COMPARED_WHY = {
    "reading_after_period": "the odometer reading covering them falls after this period",
    "trip_waiting": "a trip is waiting for your decision",
    "odometer_went_back": "the odometer went back",
    "odometer_did_not_move": "the odometer did not move",
    "odometer_reset": "the odometer was reset",
    "no_reading": "no odometer reading to compare yet",
}


def _not_counted(rows):
    by_status = {}
    for r in rows:
        by_status[r.status] = by_status.get(r.status, 0) + 1
    return {"count": len(rows), "by_status": by_status}


def _caveat_lines(car, learning_days, hold_age_days, rhythm=None, settings_lines=(), unit_lines=()):
    lines = []
    days = car["days"]
    if days["caveat"]:
        lines.append(days["caveat"])
    if days["judged_in_interval"] > 0:
        lines.append(f"{days['judged_in_interval']} days were judged as part of a longer odometer reading.")
    distance = car["distance"]
    if distance["split"]["within_tolerance"]["km"]:
        lines.append(
            "km within the daily tolerance are not called fine: a small slow leak sits there and is "
            "seen only through the watch row"
        )
    not_compared = distance["not_compared"]
    if not_compared["days"] > 0:
        lines.append(f"not compared: {shown(not_compared['gps_km'], 'km')} km GPS on {not_compared['days']} days")
        for r in not_compared["reasons"]:
            lines.append(
                f"{shown(r['gps_km'], 'km')} km GPS on {r['days']} days: {NOT_COMPARED_WHY.get(r['why'], r['why'])}"
            )
    if distance["includes_empty_running"]:
        lines.append("includes empty running to pickups")
    if distance["ratio_covered_km"] is not None:
        lines.append(f"the confirmed ratio covers {shown(distance['ratio_covered_km'], 'km')} km")
    for w in car["watch"]:
        figure = "not judged" if w["running_km"] is None else f"{shown(w['running_km'], 'km')} km"
        lines.append(f"on watch: {figure} so far")
    if car["intervals_outside"] > 0:
        lines.append(
            f"{car['intervals_outside']} interval(s) end after this period and are not counted here"
        )
    if car["too_few_to_judge"]:
        lines.append(too_few_text(car["used_days"]))
    if car["learning"]:
        lines.append(learning_text(car["days_of_data"], learning_days, car["learning_recent_used"], car["learning_window"]))
    if rhythm is not None:
        lines.append(rhythm["text"])
    lines.extend(settings_lines)
    lines.extend(unit_lines)
    for row in car["since_check"]:
        lines.append(row["text"])
    if car["checked_times"] is not None:
        lines.append(car["checked_times"]["text"])
    if car["not_counted_events"]["count"] > 0:
        by = car["not_counted_events"]["by_status"]
        lines.append(
            f"{car['not_counted_events']['count']} energy rows not counted ("
            + ", ".join(f"{k} {by[k]}" for k in sorted(by))
            + ")"
        )
    if car["peer"] is not None and car["peer"]["state"] == "noted":
        lines.append(car["peer"]["text"])
    if car["energy_status_message"]:
        lines.append(car["energy_status_message"])
    if car["not_fully_checked_items"]:
        lines.append(not_fully_checked_text(car["not_fully_checked_items"]))
    if car["events_held"] > 0:
        lines.append(f"{car['events_held']} fills held")
    if car["decisions"]["without_note"] > 0:
        lines.append(f"{car['decisions']['without_note']} decisions with no note given")
    if not car["energy"]:
        lines.append("no energy window closed in this period")
    for e in car["energy"]:
        name = _energy_name(e)
        if e["gap_unconfirmed_qty"] is not None and e["gap_unconfirmed_qty"] > 0:
            lines.append(f"{name}: {shown(e['gap_unconfirmed_qty'], e['unit'])} {e['unit']} of the gap is within the stated uncertainty")
        for n in e["not_judged"]:
            why = WINDOW_WHY.get(n["why"], n["why"].replace("_", " "))
            lines.append(f"{name}: not judged: {shown(n['qty'], e['unit'])} {e['unit']} in {n['windows']} windows, {why}")
    return lines


def _value_not_estimated(session: Session, owner: Owner) -> dict:
    ids = units.withheld_vehicle_ids(session, owner.id)
    cars = sorted(
        (
            {"vehicle_id": v.id, "registration": v.registration}
            for v in session.scalars(select(Vehicle).where(Vehicle.owner_id == owner.id, Vehicle.id.in_(ids)))
        ),
        key=lambda c: c["registration"],
    )
    return units.value_not_estimated(cars)


def build_summary(session: Session, owner: Owner, period, start, end, as_of=None):
    reference = reference_date(as_of)
    settings = load_settings(session, owner.id)
    freshness = _freshness(session, owner, reference, int(settings.stale_days), int(settings.rhythm_min_uploads))
    latest = freshness["latest_data_day"]
    resolved = _resolve(
        period,
        start,
        end,
        reference,
        date.fromisoformat(latest) if latest else None,
        _default_end(session, owner),
    )
    name, first, last = resolved["name"], resolved["start"], resolved["end"]
    lag = _report_lag(session, owner)
    base = {
        "as_of": freshness["as_of"],
        "data_through": freshness["latest_data_day"],
        "start": first.isoformat() if first else None,
        "end": last.isoformat() if last else None,
        "days_in_period": ((last - first).days + 1) if first else 0,
        "period": name,
        "period_rule": resolved["rule"],
        "period_reference": reference.isoformat(),
        "days_after_data": resolved["days_after_data"],
        "period_caveat": periods.caveat(resolved),
        "freshness": freshness,
        "report_lag": lag,
        "upload_refused": refusals.refused_files(session, owner.id, settings.upload_reject_share),
        "value_not_estimated": _value_not_estimated(session, owner),
        "figures_note": FIGURES_NOTE,
        "cars": [],
        "totals": {
            "cars": 0,
            "retired_in_period": 0,
            "text": "0 cars; 0 retired in the period",
            **_total_distance([]),
            "energy": [],
            "recorded": [],
        },
    }
    if first is None:
        return add_twins(base)
    days_in_period = base["days_in_period"]
    rows = defaultdict(list)
    for r in session.scalars(
        select(DailyReconciliation)
        .where(
            DailyReconciliation.owner_id == owner.id,
            DailyReconciliation.day >= first,
            DailyReconciliation.day <= last,
        )
        .order_by(DailyReconciliation.day)
    ):
        rows[r.vehicle_id].append(r)
    intervals = defaultdict(list)
    for i in session.scalars(
        select(ReconciliationInterval)
        .where(
            ReconciliationInterval.owner_id == owner.id,
            ReconciliationInterval.end_day >= first,
            ReconciliationInterval.start_day <= last,
        )
        .order_by(ReconciliationInterval.end_day)
    ):
        intervals[i.vehicle_id].append(i)
    windows = defaultdict(list)
    open_windows = defaultdict(list)
    for w in session.scalars(
        select(EnergyWindow)
        .where(EnergyWindow.owner_id == owner.id)
        .order_by(EnergyWindow.open_day, EnergyWindow.id)
    ):
        if w.closed_at is None:
            if w.open_day <= last:
                open_windows[w.vehicle_id].append(w)
        elif w.close_day is not None and first <= w.close_day <= last:
            windows[w.vehicle_id].append(w)
    held = defaultdict(int)
    for vehicle_id, occurred in session.execute(
        select(EnergyEventResult.vehicle_id, EnergyEvent.occurred_at)
        .join(EnergyEvent, EnergyEvent.id == EnergyEventResult.energy_event_id)
        .where(
            EnergyEventResult.owner_id == owner.id,
            EnergyEventResult.held.is_(True),
            EnergyEventResult.held_reason != LEFT_OUT,
        )
    ):
        if first <= occurred.date() <= last:
            held[vehicle_id] += 1
    flags = defaultdict(lambda: {"flag": 0, "watch": 0, "held": 0})
    watch = defaultdict(list)
    for f in session.scalars(
        select(Flag).where(
            Flag.owner_id == owner.id,
            Flag.status != "withdrawn",
            Flag.first_as_of <= last,
            Flag.last_as_of >= first,
        )
        .order_by(Flag.first_as_of, Flag.id)
    ):
        if f.tier == "watch":
            flags[f.vehicle_id]["watch"] += 1
            watch[f.vehicle_id].append(
                {
                    "flag_id": f.id,
                    "kind": f.kind,
                    "first_as_of": f.first_as_of.isoformat(),
                    "running_km": (f.facts or {}).get("running_km"),
                }
            )
        elif f.suppressed_by_notice:
            flags[f.vehicle_id]["held"] += 1
        else:
            flags[f.vehicle_id]["flag"] += 1
    days_of_data = used_days.days_of_data(session, owner.id)
    rhythm_of = used_days.recent_used(session, owner.id, int(settings.learning_rhythm_days))
    learning_days = int(settings.learning_days)
    as_of = date.fromisoformat(freshness["as_of"])
    unchecked = _unchecked_ids(session, owner, int(settings.hold_age_days), as_of, int(settings.odometer_silent_days))
    cars = []
    all_entries = []
    vehicles = list(
        session.scalars(
            select(Vehicle).where(Vehicle.owner_id == owner.id).order_by(Vehicle.registration, Vehicle.id)
        )
    )
    silent_text = {
        c["vehicle_id"]: c["text"]
        for c in silence.block(session, owner.id, vehicles, as_of, int(settings.odometer_silent_days))["cars"]
    }
    silent_ids = set(silent_text)
    recorded = _recorded(session, owner, vehicles, first, last)
    not_counted = defaultdict(list)
    for row in session.scalars(select(EnergyNotCounted).where(EnergyNotCounted.owner_id == owner.id)):
        if first <= row.occurred_at.date() <= last:
            not_counted[row.vehicle_id].append(row)
    status_message = energy_status_message(session, owner.id)[1]
    checked_open = defaultdict(list)
    for f in open_checked_flags(session, owner.id):
        checked_open[f.vehicle_id].append(f)
    logged = decisions.by_car(decisions.entries_between(session, owner.id, first, last))
    peers = {c["vehicle_id"]: c for c in peers_for_owner(session, owner.id, settings)["cars"]}
    for vehicle in vehicles:
        mine = rows.get(vehicle.id, [])
        if not (mine or vehicle.id in recorded) or (vehicle.retired_on is not None and vehicle.retired_on < first):
            continue
        counted = [i for i in intervals.get(vehicle.id, []) if first <= i.end_day <= last]
        outside = [i for i in intervals.get(vehicle.id, []) if i.end_day > last]
        retired_in = vehicle.retired_on is not None and first <= vehicle.retired_on <= last
        live_days = (vehicle.retired_on - first).days + 1 if retired_in else days_in_period
        members = defaultdict(list)
        if counted:
            for r in session.scalars(
                select(DailyReconciliation).where(
                    DailyReconciliation.owner_id == owner.id,
                    DailyReconciliation.interval_id.in_([i.id for i in counted]),
                )
            ):
                members[r.interval_id].append(r)
        distance = _distance_block(mine, counted, members, {i.id for i in outside})
        used = count_used_days(mine)
        entries = _energy_entries(windows.get(vehicle.id, []), open_windows.get(vehicle.id, []))
        all_entries.extend(entries)
        cars.append(
            {
                "vehicle_id": vehicle.id,
                "registration": vehicle.registration,
                "energy_type": vehicle.energy_type,
                "retired_on": vehicle.retired_on.isoformat() if vehicle.retired_on else None,
                "learning": days_of_data.get(vehicle.id, 0) < learning_days,
                "days_of_data": days_of_data.get(vehicle.id, 0),
                "learning_recent_used": rhythm_of.get(vehicle.id, (0, 0))[0],
                "learning_window": rhythm_of.get(vehicle.id, (0, 0))[1],
                "used_days": used,
                "too_few_to_judge": too_few(used, settings.min_used_days),
                "live_days": live_days,
                "retired_text": (
                    f"retired on {vehicle.retired_on.isoformat()}; figures to {vehicle.retired_on.isoformat()}"
                    if retired_in
                    else None
                ),
                "days": _days_block(mine, live_days, counted),
                "distance": distance,
                "intervals": [
                    {
                        "start_day": i.start_day.isoformat(),
                        "end_day": i.end_day.isoformat(),
                        "odo_km": i.odo_km,
                        "gps_km": i.gps_km,
                        "unexplained_km": i.unexplained_km,
                        "state": i.state,
                    }
                    for i in counted
                ],
                "intervals_outside": len(outside),
                "energy": entries,
                "recorded": recorded.get(vehicle.id, []),
                "windows": [_window_row(w) for w in windows.get(vehicle.id, [])],
                "open_windows": [
                    {
                        "energy_type": w.energy_type,
                        "unit": w.unit,
                        "opened_at": w.opened_at.isoformat() if w.opened_at else None,
                        "used_qty_so_far": w.used_qty,
                    }
                    for w in open_windows.get(vehicle.id, [])
                ],
                "events_held": held.get(vehicle.id, 0),
                "not_counted_events": _not_counted(not_counted.get(vehicle.id, [])),
                "energy_status_message": status_message if (entries or recorded.get(vehicle.id)) else "",
                "odometer_silent": vehicle.id in silent_ids,
                "not_fully_checked": vehicle.id in unchecked,
                "not_fully_checked_items": unchecked[vehicle.id]["items"] if vehicle.id in unchecked else [],
                "flags": dict(flags[vehicle.id]),
                "decisions": decisions.counts(logged.get(vehicle.id, [])),
                "since_check": [
                    since_check_row(f, settings) for f in checked_open.get(vehicle.id, [])
                ],
                "checked_times": checked_times(
                    session, owner.id, vehicle.id, date.fromisoformat(freshness["as_of"]), settings
                ),
                "watch": watch.get(vehicle.id, []),
                "peer": peers.get(vehicle.id),
            }
        )
    hold_age_days = int(settings.hold_age_days)
    settings_lines = settings_log.caveat_lines(session, owner.id)
    unit_lines = {}
    for item in units.source_unit_block(session, owner.id, {})["items"]:
        for vehicle_id in item["vehicle_ids"]:
            unit_lines.setdefault(vehicle_id, []).append(item["text"])
    for entry in _full_assumed(session, owner, vehicles, settings)["cars"]:
        unit_lines.setdefault(entry["vehicle_id"], []).append(entry["text"])
    for vehicle_id, text in silent_text.items():
        unit_lines.setdefault(vehicle_id, []).append(text)
    for vehicle_id, lines in devices.car_lines(devices.block(session, owner.id, vehicles)["cars"]).items():
        unit_lines.setdefault(vehicle_id, []).extend(lines)
    conflict_block = conflicts.block(session, owner, vehicles)
    add_conflict_waiting(session, owner.id, conflict_block, date.fromisoformat(freshness["as_of"]))
    for vehicle_id, text in conflicts.car_lines(conflict_block["items"]).items():
        unit_lines.setdefault(vehicle_id, []).append(text)
    rejected_open = rejections.open_by_car(session, owner.id)
    for vehicle_id, entry in rejected_open.items():
        unit_lines.setdefault(vehicle_id, []).append(entry["text"])
    for car in cars:
        car["rejected_open"] = rejected_open.get(car["vehicle_id"])
    for car in cars:
        car["caveat_lines"] = _caveat_lines(
            car,
            learning_days,
            hold_age_days,
            freshness["rhythm"],
            settings_lines,
            [*unit_lines.get(car["vehicle_id"], ()), *dict.fromkeys(w["label"] for w in car["windows"] if w["label"])],
        )
    if base["period_caveat"]:
        for car in cars:
            car["caveat_lines"] = [*car["caveat_lines"], base["period_caveat"]]
    base["cars"] = cars
    retired_cars = [c["registration"] for c in cars if c["retired_text"]]
    base["totals"] = {
        "cars": len(cars),
        "retired_in_period": len(retired_cars),
        "text": f"{len(cars)} cars; {len(retired_cars)} retired in the period"
        + (f": {', '.join(retired_cars)}" if retired_cars else ""),
        **_total_distance([c["distance"] for c in cars]),
        "energy": _merge_energy(all_entries),
        "recorded": _merge_recorded([e for c in cars for e in c["recorded"]]),
    }
    return add_twins(base)


@router.get("/fleet/summary")
def fleet_summary(
    period: str | None = None,
    start: date | None = None,
    end: date | None = None,
    as_of: date | None = None,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    return build_summary(session, owner, period, start, end, as_of)


@router.get("/fleet/summary.csv")
def fleet_summary_csv(
    period: str | None = None,
    start: date | None = None,
    end: date | None = None,
    as_of: date | None = None,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    summary = build_summary(session, owner, period, start, end, as_of)
    name = f"odosense-summary-{summary['start'] or 'none'}-{summary['end'] or 'none'}.csv"
    return Response(
        content=export.to_csv(summary),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
