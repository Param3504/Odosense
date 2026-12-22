import statistics
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import timedelta

from app.timeutil import day_start

RESET_KINDS = ("odometer_reset", "ownership_change")
SERIES_ORDER = ("chip", "manual", "import")
COVERAGE_RANK = {"all_movement": 0, "paid_only": 1}
WITHIN_ROUNDING = "within_reading_rounding"


def _round(value):
    return None if value is None else round(value, 3)


def reading_resolution(vehicle):
    return getattr(vehicle, "odometer_resolution_km", None) or 0.0


def effective_resolution(res, odo_km, share):
    if not res or not odo_km:
        return 0.0
    return min(res, share * abs(odo_km))


def choose_series(readings):
    counts = Counter(r.source for r in readings)
    if not counts:
        return None
    best = max(counts.values())
    tied = [name for name, count in counts.items() if count == best]

    def order(name):
        rank = SERIES_ORDER.index(name) if name in SERIES_ORDER else len(SERIES_ORDER)
        return (rank, name)

    return min(tied, key=order)


def _day_closes(readings, series):
    closes = {}
    for reading in sorted(readings, key=lambda r: r.recorded_at):
        if reading.source != series:
            continue
        closes[reading.recorded_at.date()] = (reading.recorded_at, reading.reading_km)
    return closes


def _group_trips(trips):
    grouped = defaultdict(list)
    for trip in sorted(trips, key=lambda t: (t.started_at, t.ended_at)):
        grouped[trip.source].append(trip)
    return {
        name: (items, [t.started_at for t in items], [t.ended_at for t in items])
        for name, items in grouped.items()
    }


def _clip(trip, start, end):
    begin = max(trip.started_at, start)
    finish = min(trip.ended_at, end)
    if finish <= begin:
        return 0.0
    total = (trip.ended_at - trip.started_at).total_seconds()
    return trip.distance_km * (finish - begin).total_seconds() / total


def _inside(group, start, end):
    items, starts, ends = group
    low = bisect_right(ends, start)
    high = bisect_left(starts, end)
    return [t for t in items[low:high] if t.started_at < end and t.ended_at > start]


def _primary(grouped, source_map, start, end):
    candidates = []
    for name, group in grouped.items():
        inside = _inside(group, start, end)
        if inside:
            candidates.append((name, inside))
    if not candidates:
        return {"source": None, "coverage": "none", "gps_km": 0.0, "crosscheck": None}

    def rank(item):
        name, inside = item
        source = source_map.get(name)
        coverage = source.coverage if source else "paid_only"
        priority = source.priority if source else 100
        return (COVERAGE_RANK.get(coverage, 1), priority, -len(inside), name)

    candidates.sort(key=rank)
    name, inside = candidates[0]
    source = source_map.get(name)
    others = {
        other: _round(sum(_clip(t, start, end) for t in trips_in))
        for other, trips_in in candidates[1:]
    }
    return {
        "source": name,
        "coverage": source.coverage if source else "paid_only",
        "gps_km": sum(_clip(t, start, end) for t in inside),
        "crosscheck": others or None,
    }


def _blank_row(day, series):
    return {
        "day": day,
        "window_start": None,
        "window_end": None,
        "odo_km": None,
        "gps_km": 0.0,
        "gps_surplus_km": None,
        "unexplained_km": None,
        "excess_km": None,
        "state": "no_data",
        "problem": "none",
        "reason": "no_odometer",
        "coverage": "none",
        "odometer_source": series,
        "trip_source": None,
        "crosscheck_km": None,
        "interval_index": None,
        "counts_for_persistence": False,
        "steady_ratio": None,
    }


def _odometer_distance(raw, count, vehicle, settings):
    if raw >= 0:
        return raw, False, False
    capacity = getattr(vehicle, "odometer_max_km", None)
    if capacity:
        wrapped = raw + capacity
        if 0 <= wrapped <= settings.max_daily_km * count:
            return wrapped, True, False
    return None, False, True


def reset_times(events):
    return sorted(e.effective_at for e in events if e.kind in RESET_KINDS)


def step_distance(previous, current, resets, vehicle, settings):
    start, previous_km = previous
    end, current_km = current
    if any(start < moment <= end for moment in resets):
        return "reset", None
    count = max(1, (end.date() - start.date()).days)
    distance, _, backward = _odometer_distance(current_km - previous_km, count, vehicle, settings)
    if backward:
        return "backward", None
    return "ok", distance


def _assess(unit, grouped, source_map, settings):
    primary = _primary(grouped, source_map, unit["start"], unit["end"])
    unit.update(
        trip_source=primary["source"],
        coverage=primary["coverage"],
        gps_km=primary["gps_km"],
        crosscheck=primary["crosscheck"],
    )
    odo = unit["odo_km"]
    gps = unit["gps_km"]
    unit["kind"] = "normal"
    if unit["backward"]:
        unit["kind"] = "backward"
        return
    tol = max(settings.tol_abs_km, settings.tol_pct * odo)
    unit["tol"] = tol
    if odo <= settings.stall_km and gps > tol:
        unit["kind"] = "stalled"
    elif gps - odo > tol:
        unit["kind"] = "exceeds"
        unit["surplus"] = gps - odo
    else:
        unit["unexplained"] = max(0.0, odo - gps)


def _baseline_ratios(units, settings):
    ratios = []
    for unit in units:
        if (
            unit["count"] == 1
            and unit["kind"] == "normal"
            and unit["coverage"] == "paid_only"
            and unit["odo_km"] > settings.stall_km
        ):
            ratios.append((unit["end_day"], unit["unexplained"] / unit["odo_km"]))
    return ratios


def _baseline(ratios, end_day, settings):
    cutoff = end_day - timedelta(days=int(settings.baseline_lag_days))
    eligible = [ratio for day, ratio in ratios if day <= cutoff]
    if len(eligible) < settings.calibration_days:
        return None
    return statistics.median(eligible)


def _allow_rounding(unit, settings, result, over_km):
    allowance = effective_resolution(unit["res"], unit["odo_km"], settings.resolution_cap_share)
    if over_km > unit["tol"] + allowance:
        return False
    result.update(state="ok", problem="none", reason=WITHIN_ROUNDING)
    return True


def _finalize(unit, ratios, seen_days, settings, steady_ratio=None):
    result = {
        "state": "ok",
        "problem": "none",
        "reason": "odometer_wrap" if unit["wrap"] else None,
        "odo_km": unit["odo_km"],
        "unexplained_km": None,
        "excess_km": None,
        "gps_surplus_km": None,
        "steady_ratio": None,
    }
    kind = unit["kind"]
    if kind == "backward":
        result.update(state="problem", problem="odometer_backward", odo_km=None)
        return result
    if kind == "stalled":
        if _allow_rounding(unit, settings, result, unit["gps_km"] - unit["odo_km"]):
            result.update(unexplained_km=0.0, excess_km=0.0)
            return result
        result.update(state="problem", problem="odometer_stalled")
        return result
    if kind == "exceeds":
        if _allow_rounding(unit, settings, result, unit["surplus"]):
            result.update(unexplained_km=0.0, excess_km=0.0)
            return result
        result.update(
            state="problem",
            problem="gps_exceeds_odometer",
            gps_surplus_km=unit["surplus"],
        )
        return result
    odo = unit["odo_km"]
    unexplained = unit["unexplained"]
    tol = unit["tol"]
    result["unexplained_km"] = unexplained
    coverage = unit["coverage"]
    if coverage == "none":
        result["excess_km"] = unexplained
        if odo > settings.stall_km:
            lacking = all(day not in seen_days for day in unit["days"])
            if seen_days and lacking:
                result.update(state="gap", problem="tracker_offline")
            elif not seen_days:
                result["reason"] = result["reason"] or "cause_unknown"
                if unexplained > tol and not _allow_rounding(unit, settings, result, unexplained):
                    result.update(state="gap", problem="gps_shortfall")
            else:
                result["reason"] = result["reason"] or "tracker_online_no_trips"
                if unexplained > tol and not _allow_rounding(unit, settings, result, unexplained):
                    result.update(state="gap", problem="gps_shortfall")
        return result
    if coverage == "paid_only":
        ratio = _baseline(ratios, unit["end_day"], settings)
        if ratio is None:
            result.update(state="calibrating", reason=result["reason"] or "calibrating")
            return result
        excess = unexplained - ratio * odo
        result["excess_km"] = excess
        if excess > tol and not _allow_rounding(unit, settings, result, excess):
            result.update(state="gap", problem="gps_shortfall")
        return result
    excess = unexplained
    if steady_ratio:
        excess = max(0.0, unexplained - steady_ratio * odo)
        result["steady_ratio"] = steady_ratio
    result["excess_km"] = excess
    if excess > tol and not _allow_rounding(unit, settings, result, excess):
        result.update(state="gap", problem="gps_shortfall")
    return result


def is_compared(unexplained_km, gps_surplus_km, problem):
    return problem != "implausible_trip" and (unexplained_km is not None or gps_surplus_km is not None)


def set_apart_km(days, intervals, trips, sources):
    source_map = {s.name: s for s in sources}
    grouped = _group_trips(trips)
    windows = [
        (i["start_at"], i["end_at"])
        for i in intervals
        if is_compared(i["unexplained_km"], i["gps_surplus_km"], i["problem"])
    ]
    windows += [
        (r["window_start"], r["window_end"])
        for r in days
        if r["interval_index"] is None
        and is_compared(r["unexplained_km"], r["gps_surplus_km"], r["problem"])
    ]
    for row in days:
        start = day_start(row["day"])
        end = day_start(row["day"] + timedelta(days=1))
        primary = _primary(grouped, source_map, start, end)
        inside = 0.0
        if primary["source"] is not None:
            group = grouped[primary["source"]]
            for first, last in windows:
                low, high = max(first, start), min(last, end)
                if low < high:
                    inside += sum(_clip(t, low, high) for t in _inside(group, low, high))
        row["gps_apart_km"] = _round(max(0.0, primary["gps_km"] - inside))


def build_days(
    readings, trips, sources, device_seen, events, vehicle, settings, span, steady_ratio=None, series=None
):
    source_map = {s.name: s for s in sources}
    grouped = _group_trips(trips)
    seen_days = {d.seen_on for d in device_seen}
    resets = reset_times(events)
    series = series if series is not None else choose_series(readings)
    closes = _day_closes(readings, series) if series else {}

    data_days = [r.recorded_at.date() for r in readings] + [t.started_at.date() for t in trips]
    if not data_days:
        return [], []
    first_day = span[0] if span and span[0] is not None else min(data_days)
    first_day = min(first_day, min(data_days))
    last_day = max(data_days)
    if span and span[1] is not None:
        last_day = max(last_day, span[1])

    rows = {}
    day = first_day
    while day <= last_day:
        row = _blank_row(day, series)
        primary = _primary(grouped, source_map, day_start(day), day_start(day + timedelta(days=1)))
        row.update(
            gps_km=primary["gps_km"],
            coverage=primary["coverage"],
            trip_source=primary["source"],
            crosscheck_km=primary["crosscheck"],
        )
        rows[day] = row
        day += timedelta(days=1)

    units = []
    close_days = sorted(closes)
    for previous_day, current_day in zip(close_days, close_days[1:]):
        start, previous_km = closes[previous_day]
        end, current_km = closes[current_day]
        days = [
            previous_day + timedelta(days=i) for i in range(1, (current_day - previous_day).days + 1)
        ]
        if any(start < moment <= end for moment in resets):
            for d in days:
                rows[d].update(window_start=start, window_end=end, reason="reset_boundary")
            continue
        odo, wrap, backward = _odometer_distance(current_km - previous_km, len(days), vehicle, settings)
        unit = {
            "days": days,
            "count": len(days),
            "start": start,
            "end": end,
            "end_day": current_day,
            "odo_km": odo,
            "wrap": wrap,
            "backward": backward,
            "res": reading_resolution(vehicle),
        }
        _assess(unit, grouped, source_map, settings)
        units.append(unit)

    ratios = _baseline_ratios(units, settings)
    intervals = []
    for unit in units:
        verdict = _finalize(unit, ratios, seen_days, settings, steady_ratio)
        common = {
            "window_start": unit["start"],
            "window_end": unit["end"],
            "odometer_source": series,
        }
        if unit["count"] == 1:
            rows[unit["days"][0]].update(
                common,
                odo_km=_round(verdict["odo_km"]),
                gps_km=unit["gps_km"],
                gps_surplus_km=_round(verdict["gps_surplus_km"]),
                unexplained_km=_round(verdict["unexplained_km"]),
                excess_km=_round(verdict["excess_km"]),
                state=verdict["state"],
                problem=verdict["problem"],
                reason=verdict["reason"],
                coverage=unit["coverage"],
                trip_source=unit["trip_source"],
                crosscheck_km=unit["crosscheck"],
                steady_ratio=verdict["steady_ratio"],
                counts_for_persistence=verdict["state"] in ("ok", "gap") and verdict["reason"] != WITHIN_ROUNDING,
            )
            continue
        index = len(intervals)
        intervals.append(
            {
                "start_at": unit["start"],
                "end_at": unit["end"],
                "start_day": unit["days"][0],
                "end_day": unit["days"][-1],
                "days": unit["count"],
                "odo_km": _round(verdict["odo_km"]),
                "gps_km": unit["gps_km"],
                "gps_surplus_km": _round(verdict["gps_surplus_km"]),
                "unexplained_km": _round(verdict["unexplained_km"]),
                "excess_km": _round(verdict["excess_km"]),
                "state": verdict["state"],
                "problem": verdict["problem"],
                "reason": verdict["reason"],
                "coverage": unit["coverage"],
                "odometer_source": series,
                "trip_source": unit["trip_source"],
                "crosscheck_km": unit["crosscheck"],
                "steady_ratio": verdict["steady_ratio"],
            }
        )
        is_problem = verdict["state"] == "problem"
        for d in unit["days"]:
            rows[d].update(
                common,
                state="problem" if is_problem else "interval",
                problem=verdict["problem"] if is_problem else "none",
                reason="multi_day_interval",
                interval_index=index,
            )

    for row in rows.values():
        row["gps_km"] = _round(row["gps_km"])
    for interval in intervals:
        interval["gps_km"] = _round(interval["gps_km"])
    return [rows[d] for d in sorted(rows)], intervals
