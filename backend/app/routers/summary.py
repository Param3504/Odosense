from collections import defaultdict
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import current_owner
from app.config import load_settings
from app.db import get_session
from app.models import (
    DailyReconciliation,
    EnergyEvent,
    EnergyEventResult,
    EnergyWindow,
    Flag,
    Owner,
    ReconciliationInterval,
    Vehicle,
)
from app.routers.fleet import STATES, _freshness, _report_lag
from app.timeutil import now_ist

router = APIRouter()

PERIODS = {"week": 7, "month": 30}
MAX_RANGE_DAYS = 366
JUDGED_STATES = ("ok", "gap", "uncertain")


def _round(value):
    return None if value is None else round(value, 2)


def _resolve(session: Session, owner: Owner, period, start, end):
    if period is not None and period not in PERIODS:
        raise HTTPException(status_code=422, detail="period must be week or month")
    if period is not None and start is not None:
        raise HTTPException(status_code=422, detail="period cannot be given with start")
    if (start is None) != (end is None) and start is not None:
        raise HTTPException(status_code=422, detail="start and end are both required for a range")
    if start is not None:
        if start > end:
            raise HTTPException(status_code=422, detail="start must not be after end")
        if (end - start).days + 1 > MAX_RANGE_DAYS:
            raise HTTPException(status_code=422, detail=f"a range is at most {MAX_RANGE_DAYS} days")
        return "range", start, end
    name = period or "week"
    if end is None:
        end = session.scalar(
            select(func.max(DailyReconciliation.day)).where(
                DailyReconciliation.owner_id == owner.id, DailyReconciliation.state != "no_data"
            )
        ) or session.scalar(
            select(func.max(DailyReconciliation.day)).where(DailyReconciliation.owner_id == owner.id)
        )
    if end is None:
        return name, None, None
    return name, end - timedelta(days=PERIODS[name] - 1), end


def _days_block(rows, days_in_period):
    by_state = {state: 0 for state in STATES}
    problems = defaultdict(int)
    for r in rows:
        by_state[r.state] = by_state.get(r.state, 0) + 1
        if r.problem and r.problem != "none":
            problems[r.problem] += 1
    judged = by_state["ok"] + by_state["gap"]
    not_judged = len(rows) - judged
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
        "not_judged": not_judged,
        "caveat": (
            f"{not_judged} of {len(rows)} days were not judged (no data, interval, calibrating or "
            "problem); they are not counted as ok."
            if not_judged
            else None
        ),
    }


def _add(total, value):
    if value is None:
        return total
    return (total or 0.0) + value


def _distance_block(rows, counted_intervals):
    figures = {"gps_km": None, "odometer_km": None, "unexplained_km": None, "gps_exceeds_odometer_km": None}
    for r in rows:
        if r.interval_id is not None:
            continue
        figures["gps_km"] = _add(figures["gps_km"], r.gps_km)
        figures["odometer_km"] = _add(figures["odometer_km"], r.odo_km)
        figures["unexplained_km"] = _add(figures["unexplained_km"], r.unexplained_km)
        figures["gps_exceeds_odometer_km"] = _add(figures["gps_exceeds_odometer_km"], r.gps_surplus_km)
    for i in counted_intervals:
        figures["gps_km"] = _add(figures["gps_km"], i.gps_km)
        figures["odometer_km"] = _add(figures["odometer_km"], i.odo_km)
        figures["unexplained_km"] = _add(figures["unexplained_km"], i.unexplained_km)
        figures["gps_exceeds_odometer_km"] = _add(figures["gps_exceeds_odometer_km"], i.gps_surplus_km)
    sources = sorted({r.trip_source for r in rows if r.trip_source} | {i.trip_source for i in counted_intervals if i.trip_source})
    coverages = [r.coverage for r in rows if r.coverage != "none"]
    odometer = next((r.odometer_source for r in reversed(rows) if r.odometer_source), None)
    return {
        **{k: _round(v) for k, v in figures.items()},
        "trip_sources": sources,
        "odometer_source": odometer,
        "coverage": coverages[-1] if coverages else "none",
    }


def _energy_entries(windows):
    groups = defaultdict(list)
    for w in windows:
        groups[(w.energy_type, w.unit, w.measure_point)].append(w)
    entries = []
    for (energy_type, unit, point), members in sorted(groups.items(), key=lambda kv: tuple(str(p) for p in kv[0])):
        judged = [w for w in members if w.state in JUDGED_STATES and w.expected_qty is not None]
        left = [w for w in members if w not in judged]
        sources = {w.efficiency_source for w in members if w.efficiency_source}
        entries.append(
            {
                "energy_type": energy_type,
                "unit": unit,
                "measure_point": point,
                "used_qty": _round(sum(w.used_qty or 0 for w in members)),
                "expected_qty": _round(sum(w.expected_qty for w in judged)),
                "gap_qty": _round(sum(w.gap_qty or 0 for w in judged)),
                "windows_judged": len(judged),
                "windows_not_judged": len(left),
                "not_judged_qty": _round(sum(w.used_qty or 0 for w in left)),
                "efficiency_source": (next(iter(sources)) if len(sources) == 1 else ("mixed" if sources else None)),
                "is_estimate": any(w.is_estimate for w in members),
            }
        )
    return entries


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
    }


def _merge_energy(entries):
    merged = {}
    for e in entries:
        key = (e["energy_type"], e["unit"], e["measure_point"])
        if key not in merged:
            merged[key] = {
                "energy_type": e["energy_type"],
                "unit": e["unit"],
                "measure_point": e["measure_point"],
                "used_qty": 0.0,
                "expected_qty": 0.0,
                "gap_qty": 0.0,
                "windows_judged": 0,
                "windows_not_judged": 0,
                "not_judged_qty": 0.0,
            }
        for field in ("used_qty", "expected_qty", "gap_qty", "not_judged_qty"):
            merged[key][field] += e[field]
        merged[key]["windows_judged"] += e["windows_judged"]
        merged[key]["windows_not_judged"] += e["windows_not_judged"]
    result = []
    for key in sorted(merged, key=lambda k: tuple(str(p) for p in k)):
        entry = merged[key]
        for field in ("used_qty", "expected_qty", "gap_qty", "not_judged_qty"):
            entry[field] = _round(entry[field])
        result.append(entry)
    return result


@router.get("/fleet/summary")
def fleet_summary(
    period: str | None = None,
    start: date | None = None,
    end: date | None = None,
    owner: Owner = Depends(current_owner),
    session: Session = Depends(get_session),
):
    name, first, last = _resolve(session, owner, period, start, end)
    settings = load_settings(session, owner.id)
    freshness = _freshness(session, owner, now_ist().date(), int(settings.stale_days))
    lag = _report_lag(session, owner)
    base = {
        "start": first.isoformat() if first else None,
        "end": last.isoformat() if last else None,
        "days_in_period": ((last - first).days + 1) if first else 0,
        "period": name,
        "freshness": freshness,
        "report_lag": lag,
        "cars": [],
        "totals": {"cars": 0, "gps_km": None, "odometer_km": None, "unexplained_km": None, "energy": []},
    }
    if first is None:
        return base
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
        .where(EnergyEventResult.owner_id == owner.id, EnergyEventResult.held.is_(True))
    ):
        if first <= occurred.date() <= last:
            held[vehicle_id] += 1
    flags = defaultdict(lambda: {"flag": 0, "watch": 0, "held": 0})
    for f in session.scalars(
        select(Flag).where(
            Flag.owner_id == owner.id,
            Flag.status != "withdrawn",
            Flag.first_as_of <= last,
            Flag.last_as_of >= first,
        )
    ):
        if f.tier == "watch":
            flags[f.vehicle_id]["watch"] += 1
        elif f.suppressed_by_notice:
            flags[f.vehicle_id]["held"] += 1
        else:
            flags[f.vehicle_id]["flag"] += 1
    days_of_data = dict(
        session.execute(
            select(DailyReconciliation.vehicle_id, func.count())
            .where(DailyReconciliation.owner_id == owner.id, DailyReconciliation.state != "no_data")
            .group_by(DailyReconciliation.vehicle_id)
        ).all()
    )
    learning_days = int(settings.learning_days)
    cars = []
    totals = {"gps_km": None, "odometer_km": None, "unexplained_km": None}
    all_entries = []
    for vehicle in session.scalars(
        select(Vehicle).where(Vehicle.owner_id == owner.id).order_by(Vehicle.registration, Vehicle.id)
    ):
        mine = rows.get(vehicle.id, [])
        if not mine or (vehicle.retired_on is not None and vehicle.retired_on < first):
            continue
        counted = [i for i in intervals.get(vehicle.id, []) if first <= i.end_day <= last]
        outside = [i for i in intervals.get(vehicle.id, []) if i.end_day > last]
        distance = _distance_block(mine, counted)
        entries = _energy_entries(windows.get(vehicle.id, []))
        all_entries.extend(entries)
        for key, field in (("gps_km", "gps_km"), ("odometer_km", "odometer_km"), ("unexplained_km", "unexplained_km")):
            totals[key] = _add(totals[key], distance[field])
        cars.append(
            {
                "vehicle_id": vehicle.id,
                "registration": vehicle.registration,
                "energy_type": vehicle.energy_type,
                "retired_on": vehicle.retired_on.isoformat() if vehicle.retired_on else None,
                "learning": days_of_data.get(vehicle.id, 0) < learning_days,
                "days_of_data": days_of_data.get(vehicle.id, 0),
                "days": _days_block(mine, days_in_period),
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
                "flags": dict(flags[vehicle.id]),
            }
        )
    base["cars"] = cars
    base["totals"] = {
        "cars": len(cars),
        "gps_km": _round(totals["gps_km"]),
        "odometer_km": _round(totals["odometer_km"]),
        "unexplained_km": _round(totals["unexplained_km"]),
        "energy": _merge_energy(all_entries),
    }
    return base
