import math
import statistics
from bisect import bisect_left, bisect_right
from datetime import date
from types import SimpleNamespace

from app.engine.distance import (
    choose_series,
    effective_resolution,
    reading_resolution,
    reset_times,
    step_distance,
)
from app.engine.duplicates import LEFT_OUT, POSSIBLE_DUPLICATE, check_duplicate_fills
from app.engine.eras import build_eras

MIN_KEY = {"litre": "energy_min_litre", "kg": "energy_min_kg", "kWh": "energy_min_kwh"}
ROUND_KEY = {"litre": "round_litre", "kg": "round_kg", "kWh": "round_kwh"}
WALL_LIKE = ("wall", "unspecified")
UNIT_OF_EFFICIENCY = {"km/l": "litre", "km/kg": "kg", "km/kWh": "kWh"}


def with_field_reviews(events, reviews):
    found = {r.energy_event_id: r for r in reviews}
    if not found:
        return events
    out = []
    for event in events:
        review = found.get(event.id)
        if review is None:
            out.append(event)
            continue
        if hasattr(event, "__table__"):
            values = {c.name: getattr(event, c.name) for c in event.__table__.columns}
        else:
            values = dict(vars(event))
        for name in review.fields:
            values[name] = getattr(review, name)
        out.append(SimpleNamespace(**values))
    return out


def _round(value, places=4):
    return None if value is None else round(value, places)


def _minimum(unit, settings):
    return getattr(settings, MIN_KEY[unit])


def _neighbours(series_points, when):
    times = [p[0] for p in series_points]
    high = bisect_right(times, when)
    low = bisect_left(times, when)
    before = series_points[high - 1] if high > 0 else None
    after = series_points[low] if low < len(series_points) else None
    return before, after


def _event_conflict(figure, when, before, after, resets, settings):
    tolerance = settings.tol_abs_km
    if before is not None and not any(before[0] < moment <= when for moment in resets):
        if figure < before[1] - tolerance:
            return True
        elapsed = max(1, math.ceil((when - before[0]).total_seconds() / 86400))
        if figure - before[1] > settings.max_daily_km * elapsed:
            return True
    if after is not None and not any(when <= moment < after[0] for moment in resets):
        if figure > after[1] + tolerance:
            return True
    return False


def _judge_event_odometer(event, review, series_points, resets, settings):
    before, after = _neighbours(series_points, event.occurred_at)
    base = {
        "odometer_before_km": None if before is None else before[1],
        "odometer_after_km": None if after is None else after[1],
    }
    figure = event.odometer_km
    if review is not None and review.status == "confirmed":
        return {**base, "odometer_state": "confirmed", "odometer_used_km": figure}
    if review is not None and review.status == "corrected" and review.corrected_km is not None:
        figure = review.corrected_km
        bad = _event_conflict(figure, event.occurred_at, before, after, resets, settings)
        return {
            **base,
            "odometer_state": "conflict" if bad else "corrected",
            "odometer_used_km": None if bad else figure,
        }
    bad = _event_conflict(figure, event.occurred_at, before, after, resets, settings)
    return {
        **base,
        "odometer_state": "conflict" if bad else "ok",
        "odometer_used_km": None if bad else figure,
    }


class _Walk:
    def __init__(self, readings, events, resets, vehicle, settings, odometer_reviews=None, series=None, spans=None):
        self.spans = spans or {}
        series = series if series is not None else choose_series(readings)
        series_points = sorted(
            ((r.recorded_at, r.reading_km) for r in readings if r.source == series),
            key=lambda p: p[0],
        )
        points = [(t, km, None) for t, km in series_points]
        self.event_odometer = {}
        if series != "chip":
            reviews = odometer_reviews or {}
            for e in events:
                if e.odometer_km is None:
                    continue
                outcome = _judge_event_odometer(
                    e, reviews.get(e.id), series_points, resets, settings
                )
                self.event_odometer[e.id] = outcome
                if outcome["odometer_used_km"] is not None and e.id not in self.spans:
                    points.append((e.occurred_at, outcome["odometer_used_km"], e.id))
        points.sort(key=lambda p: (p[0], p[2] is not None))
        self.times = [p[0] for p in points]
        self.virtual = {p[2]: i for i, p in enumerate(points) if p[2] is not None}
        self.cum = [0.0]
        self.resets = [0]
        self.backs = [0]
        for i in range(1, len(points)):
            status, distance = step_distance(
                (points[i - 1][0], points[i - 1][1]),
                (points[i][0], points[i][1]),
                resets,
                vehicle,
                settings,
            )
            self.cum.append(self.cum[-1] + (distance or 0.0))
            self.resets.append(self.resets[-1] + (1 if status == "reset" else 0))
            self.backs.append(self.backs[-1] + (1 if status == "backward" else 0))

    def bounds(self, event):
        index = self.virtual.get(event.id)
        if index is not None:
            return index, index
        span = self.spans.get(event.id)
        if span is not None:
            high = bisect_right(self.times, span[0])
            low = bisect_left(self.times, span[1])
            return (high - 1 if high > 0 else None), (low if low < len(self.times) else None)
        high = bisect_right(self.times, event.occurred_at)
        low = bisect_left(self.times, event.occurred_at)
        before = high - 1 if high > 0 else None
        after = low if low < len(self.times) else None
        return before, after

    def latest(self):
        if not self.times:
            return None, None
        return len(self.times) - 1, len(self.times) - 1

    def between(self, first, second):
        open_before, open_after = first
        close_before, close_after = second
        if None in (open_before, open_after, close_before, close_after):
            return "no_odometer_at_fill", None, None
        start, end = open_before, close_after
        if end < start:
            start, end = end, start
        if self.resets[end] - self.resets[start] > 0:
            return "reset_in_window", None, None
        if self.backs[end] - self.backs[start] > 0:
            return "odometer_problem", None, None
        high = self.cum[end] - self.cum[start]
        low = self.cum[close_before] - self.cum[open_after] if close_before >= open_after else 0.0
        low = max(0.0, min(low, high))
        return None, low, high


FAR_ABOVE = "far_above_own_fills"


def _clusters(events, settings):
    limit = settings.energy_dup_minutes * 60
    groups = []
    for event in events:
        if groups and (event.occurred_at - groups[-1][-1].occurred_at).total_seconds() <= limit:
            groups[-1].append(event)
        else:
            groups.append([event])
    return groups


def _effective_capacity(vehicle, cluster, settings, eras):
    capacity = getattr(vehicle, "capacity_qty", None)
    if not capacity or vehicle.energy_type == "hybrid":
        return None
    if len(eras) > 1 and cluster[0].unit != UNIT_OF_EFFICIENCY.get(eras[0].efficiency_unit):
        return None
    if all(e.energy_type == "ev" and e.measure_point in (None, "wall") for e in cluster):
        return capacity * (1 + settings.ev_wall_loss)
    return capacity


def _classify_events(events, reviews, vehicle, settings, eras):
    by_event = {r.energy_event_id: r for r in reviews}
    quantity = {}
    for event in events:
        review = by_event.get(event.id)
        corrected = review is not None and review.status == "corrected"
        quantity[event.id] = review.corrected_quantity if corrected else event.quantity
    duplicates = check_duplicate_fills(events, settings, reviews)
    left_out = {r.energy_event_id for r in reviews if r.status == "excluded"}
    info = {}
    streams = {}
    for event in sorted(events, key=lambda e: (e.occurred_at, e.id)):
        streams.setdefault(event.energy_type, []).append(event)
    far_multiple = settings.fill_far_multiple
    far_min = int(settings.fill_far_min_fills)
    for stream in streams.values():
        earlier = []
        for cluster in _clusters(stream, settings):
            effective = _effective_capacity(vehicle, cluster, settings, eras)
            real = [e for e in cluster if e.id not in duplicates and e.id not in left_out]
            total = sum(quantity[e.id] for e in real)
            over = effective is not None and total > effective
            far = None
            if effective is None and real and len(earlier) >= far_min:
                confirmed_any = any(
                    by_event.get(e.id) is not None and by_event[e.id].status == "confirmed" for e in real
                )
                reference = max(earlier)
                if not confirmed_any and reference > 0 and total >= far_multiple * reference:
                    far = (total / reference, reference, len(earlier))
            cluster_held = False
            for event in cluster:
                review = by_event.get(event.id)
                confirmed = review is not None and review.status == "confirmed"
                if event.id in left_out:
                    reason = LEFT_OUT
                elif event.id in duplicates:
                    reason = POSSIBLE_DUPLICATE
                elif over and not confirmed:
                    reason = "over_capacity" if len(real) == 1 else "cluster_over_capacity"
                elif far is not None:
                    reason = FAR_ABOVE
                else:
                    reason = None
                if reason is not None and event.id in {e.id for e in real}:
                    cluster_held = True
                info[event.id] = {
                    "held": reason is not None,
                    "held_reason": reason,
                    "duplicate_of_id": duplicates.get(event.id),
                    "capacity_checked": effective is not None,
                    "capacity_effective_qty": _round(effective),
                    "far_multiple": round(far[0], 1) if reason == FAR_ABOVE else None,
                    "far_reference_qty": _round(far[1]) if reason == FAR_ABOVE else None,
                    "far_earlier_fills": far[2] if reason == FAR_ABOVE else None,
                    "reviewed": review.status if review is not None else None,
                }
            if real and not cluster_held:
                earlier.append(total)
    return streams, quantity, info


def _joined_spans(active, walk, quantity, results, history, ctx):
    full = ctx["full"]
    fulls = [i for i, e in enumerate(active) if full[e.id]]
    if not fulls:
        if active:
            yield None, list(active), False, 0
        return
    k = 0
    while k < len(fulls):
        start = fulls[k]
        opener = active[start]
        j = k + 1
        joined = 0
        closed = False
        while j < len(fulls):
            members = active[start + 1 : fulls[j] + 1]
            if _too_short(opener, members, walk, quantity, results, history, ctx):
                joined += 1
                j += 1
                continue
            closed = True
            break
        if closed:
            yield opener, active[start + 1 : fulls[j] + 1], True, joined
            k = j
        else:
            yield opener, active[start + 1 :], False, joined
            return


def _measure_point(members, opener, energy_type):
    if energy_type != "ev":
        return None
    points = {e.measure_point or "unspecified" for e in members}
    if not points and opener is not None:
        points = {opener.measure_point or "unspecified"}
    if "battery" in points and len(points) > 1:
        return "mixed"
    if len(points) > 1:
        return "wall"
    return next(iter(points), "unspecified")


def _mixed_parts(members, quantity, settings):
    loss = settings.ev_wall_loss
    found = {"wall": 0.0, "battery": 0.0, "unspecified": 0.0}
    ids = {"wall": [], "battery": [], "unspecified": []}
    for event in members:
        point = event.measure_point or "unspecified"
        found[point] += quantity[event.id]
        ids[point].append(event.id)
    wall_like = found["wall"] + found["unspecified"]
    equivalent = found["battery"] + wall_like / (1 + loss)
    loss_qty = wall_like - wall_like / (1 + loss)
    parts = {
        "wall_qty": _round(found["wall"]),
        "battery_qty": _round(found["battery"]),
        "unspecified_qty": _round(found["unspecified"]),
        "loss_qty": _round(loss_qty),
        "battery_equivalent_qty": _round(equivalent),
        "loss_share": loss,
        "wall_event_ids": ids["wall"],
        "battery_event_ids": ids["battery"],
        "unspecified_event_ids": ids["unspecified"],
    }
    return parts, equivalent, loss_qty


def reference_active(reference, era):
    return (
        reference is not None
        and reference.lapsed_at is None
        and reference.efficiency_unit == era.efficiency_unit
        and (era.start is None or reference.set_at >= era.start)
    )


def _spans_overlap(first, second):
    return first[0] < second[1] and second[0] < first[1]


def _efficiency(history, era, settings, reference=None):
    if len(history) >= settings.own_history_windows:
        return statistics.median(value for _, value in history), "own"
    if reference_active(reference, era):
        return reference.efficiency, "confirmed_reference"
    return era.baseline_efficiency, "model_baseline"


def _gap_state(gap, pct, uncertainty, minimum, settings):
    if pct is None or pct <= settings.energy_tol_pct or gap < minimum:
        return "ok"
    if gap > uncertainty:
        return "gap"
    return "uncertain"


def _rounding(unit, count, settings):
    return getattr(settings, ROUND_KEY[unit]) / 2 * count


def _level(event):
    return None if event is None else getattr(event, "charge_level_pct", None)


def _levels(opener, members, closed, vehicle, measure_point, settings):
    start = _level(opener)
    end = _level(members[-1]) if closed and members else None
    differ = start is not None and end is not None and abs(end - start) > settings.ev_level_tol
    quantity = None
    capacity = getattr(vehicle, "capacity_qty", None)
    if differ and capacity:
        factor = 1 + settings.ev_wall_loss if measure_point in WALL_LIKE else 1
        quantity = abs(end - start) / 100 * capacity * factor
    return start, end, differ, quantity


def _verdict(gap, pct, uncertainty, minimum, rounding, differ, level, settings):
    if pct is None or pct <= settings.energy_tol_pct or gap < minimum:
        return "ok", None
    if differ and level is None:
        return "uncertain", "charge_levels_differ"
    level = level or 0.0
    if gap > uncertainty + rounding + level:
        return "gap", None
    if level and gap > uncertainty + rounding:
        return "uncertain", "charge_levels_differ"
    if rounding and gap > uncertainty + level:
        return "uncertain", "within_rounding"
    return "uncertain", "within_uncertainty"


def _too_short(opener, members, walk, quantity, results, history, ctx):
    vehicle, settings = ctx["vehicle"], ctx["settings"]
    unit = opener.unit
    used = sum(quantity[e.id] for e in members)
    share = settings.window_max_round_share
    if share < 1.0 and used > 0 and _rounding(unit, len(members), settings) > share * used:
        return True
    point = _measure_point(members, opener, opener.energy_type)
    if point == "mixed" or settings.window_min_km <= 0:
        return False
    reason, low, high = walk.between(walk.bounds(opener), walk.bounds(members[-1]))
    if reason is not None:
        return False
    distance = (low + high) / 2
    uncertainty = (high - low) / 2
    if distance >= settings.window_min_km:
        return False
    minimum = _minimum(unit, settings)
    if distance + uncertainty <= settings.energy_zero_km and used >= minimum:
        return False
    if any(results[e.id]["no_distance"] for e in members):
        return False
    efficiency, _ = _efficiency(history, ctx["era"], settings, ctx["reference"])
    factor = 1 + settings.ev_wall_loss if point in WALL_LIKE else 1
    return used - distance / efficiency * factor < minimum


def _new_window(index, energy_type, unit, opener, members, closed, held_ids, era):
    first = opener if opener is not None else members[0]
    last = members[-1] if members else None
    return {
        "index": index,
        "energy_type": energy_type,
        "unit": unit,
        "measure_point": None,
        "opened_at": opener.occurred_at if opener is not None else None,
        "closed_at": last.occurred_at if closed else None,
        "open_basis": "full_fill" if opener is not None else "first_event",
        "open_day": first.occurred_at.date(),
        "close_day": last.occurred_at.date() if closed else None,
        "event_ids": [e.id for e in members],
        "held_event_ids": held_ids,
        "used_qty": 0.0,
        "distance_km": None,
        "uncertainty_km": None,
        "boundary_estimated": False,
        "boundary_time_stated": True,
        "boundary_sources": [],
        "distance_basis": "odometer",
        "expected_qty": None,
        "expected_uncertainty_qty": None,
        "efficiency": None,
        "efficiency_unit": era.efficiency_unit,
        "efficiency_source": None,
        "gap_qty": None,
        "gap_pct": None,
        "is_estimate": False,
        "state": "pending",
        "reason": None,
        "no_distance": False,
        "parts": None,
        "loss_uncertainty_qty": None,
        "rounding_qty": None,
        "level_start_pct": None,
        "level_end_pct": None,
        "level_uncertainty_qty": None,
        "joined_windows": 0,
        "full_assumed_event_ids": [],
        "netted_with_index": None,
        "net_gap_qty": None,
        "net_state": None,
        "estimate_suspect": None,
    }


def _judge(window, opener, members, closed, walk, quantity, results, history, ctx):
    vehicle, settings, latest_day = ctx["vehicle"], ctx["settings"], ctx["latest_day"]
    unit = window["unit"]
    window["used_qty"] = sum(quantity[e.id] for e in members)
    window["measure_point"] = _measure_point(members, opener, window["energy_type"])
    rounding = _rounding(unit, len(members), settings)
    window["rounding_qty"] = _round(rounding)
    start, end, differ, level = _levels(opener, members, closed, vehicle, window["measure_point"], settings)
    window["level_start_pct"] = start
    window["level_end_pct"] = end
    window["level_uncertainty_qty"] = _round(level)
    spans = ctx["spans"]
    unstated = [e for e in (opener, members[-1] if closed and members else None) if e is not None and e.id in spans]
    window["boundary_time_stated"] = not unstated
    window["boundary_sources"] = sorted({getattr(e, "source", None) or "manual" for e in unstated})
    held = bool(window["held_event_ids"])
    default_reason = "held_event_excluded" if held else None
    window["reason"] = default_reason
    loss_extra = 0.0
    if window["measure_point"] == "mixed":
        parts, equivalent, loss_extra = _mixed_parts(members, quantity, settings)
        window["parts"] = parts
        window["loss_uncertainty_qty"] = _round(loss_extra)
        window["used_qty"] = equivalent
    if not closed and ctx["era_ended"]:
        last = members[-1] if members else opener
        window.update(
            state="unverifiable", reason="type_changed", close_day=last.occurred_at.date()
        )
        return
    stale = (
        not closed
        and latest_day is not None
        and (latest_day - window["open_day"]).days > settings.energy_open_days
    )
    if not closed and not stale:
        if opener is None:
            window["reason"] = "no_full_fill"
        elif window["joined_windows"] > 0:
            window["reason"] = "too_short"
        return
    if closed and len(unstated) == 2 and _spans_overlap(spans[unstated[0].id], spans[unstated[1].id]):
        window.update(state="not_assessable", reason="time_not_stated")
        return
    if closed:
        first_bounds = walk.bounds(opener)
        second_bounds = walk.bounds(members[-1])
    else:
        first_bounds = walk.bounds(opener if opener is not None else members[0])
        second_bounds = walk.latest()
    reason, low, high = walk.between(first_bounds, second_bounds)
    if not closed:
        window["state"] = "unverifiable"
        window["is_estimate"] = True
        window["reason"] = "no_full_fill" if opener is None else (reason or default_reason)
    if reason is not None:
        if closed:
            window.update(state="not_assessable", reason=reason)
        return
    distance = (low + high) / 2
    boundary = (high - low) / 2
    uncertainty = boundary + effective_resolution(
        reading_resolution(vehicle), distance, settings.resolution_cap_share
    )
    efficiency, source = _efficiency(history, ctx["era"], settings, ctx["reference"])
    factor = 1 + settings.ev_wall_loss if window["measure_point"] in WALL_LIKE else 1
    expected = distance / efficiency * factor
    expected_uncertainty = uncertainty / efficiency * factor + loss_extra
    gap = window["used_qty"] - expected
    pct = gap / expected if expected > 0 else None
    window.update(
        distance_km=_round(distance),
        uncertainty_km=_round(uncertainty),
        boundary_estimated=boundary > 0,
        expected_qty=_round(expected),
        expected_uncertainty_qty=_round(expected_uncertainty),
        efficiency=_round(efficiency),
        efficiency_source=source,
        gap_qty=_round(gap),
        gap_pct=_round(pct),
        _gap=gap,
        _expected=expected,
        _expected_uncertainty=expected_uncertainty,
    )
    minimum = _minimum(unit, settings)
    state, why = _verdict(gap, pct, expected_uncertainty, minimum, rounding, differ, level, settings)
    if not closed:
        if opener is None:
            capacity = getattr(vehicle, "capacity_qty", None)
            window["estimate_suspect"] = None if capacity is None else gap > capacity
        else:
            window["estimate_suspect"] = state == "gap"
        return
    zero = distance + uncertainty <= settings.energy_zero_km
    if zero and window["used_qty"] >= minimum:
        window.update(state="gap", reason="no_distance", gap_pct=None, no_distance=True)
        return
    window["no_distance"] = any(results[e.id]["no_distance"] for e in members)
    shortfall = -gap
    if (
        state == "ok"
        and not held
        and window["measure_point"] != "mixed"
        and distance > 0
        and pct is not None
        and pct < -settings.energy_low_pct
        and shortfall >= minimum
        and shortfall > expected_uncertainty
    ):
        state, why = "low", "less_energy_than_expected"
    if state in ("uncertain", "low"):
        window.update(state=state, reason=why)
    else:
        window["state"] = state
    if (
        state == "ok"
        and not held
        and window["used_qty"] > 0
        and distance > 0
        and window["measure_point"] != "mixed"
    ):
        history.append((window["index"], distance * factor / window["used_qty"]))


def _try_net(previous, window, history, notices, settings):
    unit = window["unit"]
    minimum = _minimum(unit, settings)

    def eligible(w):
        gap = w.get("_gap")
        if gap is None or w["reason"] == "no_distance":
            return False
        return w["state"] == "gap" or (gap < 0 and abs(gap) >= minimum)

    if previous is None or not eligible(previous) or not eligible(window):
        return False
    first, second = previous["_gap"], window["_gap"]
    if (first > 0) == (second > 0) or first == 0 or second == 0:
        return False
    net = first + second
    if abs(net) > settings.energy_net_pct * max(abs(first), abs(second)):
        return False
    expected = previous["_expected"] + window["_expected"]
    uncertainty = previous["_expected_uncertainty"] + window["_expected_uncertainty"]
    pct = net / expected if expected > 0 else None
    net_state = _gap_state(net, pct, uncertainty, minimum, settings)
    for w, other in ((previous, window), (window, previous)):
        w["state"] = "netted"
        w["netted_with_index"] = other["index"]
        w["net_gap_qty"] = _round(net)
        w["net_state"] = "gap" if net_state == "gap" else "ok"
    history[:] = [(i, v) for i, v in history if i not in (previous["index"], window["index"])]
    notices.append(
        {
            "kind": "fullfill_flag_suspect",
            "window_indexes": [previous["index"], window["index"]],
            "as_of_day": window["close_day"],
            "unit": unit,
            "net_gap_qty": _round(net),
            "code": "netted_adjacent_windows",
        }
    )
    return True


def _low_notices(windows):
    groups = {}
    for window in windows:
        if window["state"] == "pending" or window["close_day"] is None:
            continue
        if window["state"] in ("uncertain", "not_assessable", "unverifiable") or window["held_event_ids"]:
            continue
        groups.setdefault((window["energy_type"], window["unit"], window["measure_point"]), []).append(window)
    found = []
    for key, members in groups.items():
        members.sort(key=lambda w: (w["close_day"], w["index"]))
        last_two = members[-2:]
        if len(last_two) == 2 and all(w["state"] == "low" for w in last_two):
            found.append(
                {
                    "kind": "energy_low",
                    "window_indexes": [w["index"] for w in last_two],
                    "as_of_day": last_two[-1]["close_day"],
                    "unit": key[1],
                    "net_gap_qty": _round(sum(w["gap_qty"] for w in last_two)),
                    "code": "two_low_windows",
                }
            )
    return found


def _held_in_span(held, opener, members, closed):
    start = opener.occurred_at if opener is not None else members[0].occurred_at
    end = members[-1].occurred_at if closed else None
    return [
        e.id
        for e in held
        if e.occurred_at > start and (end is None or e.occurred_at < end)
    ]


def effective_full(events, full_reviews):
    stated = {r.energy_event_id: r.is_full for r in (full_reviews or [])}
    full = {e.id: stated.get(e.id, e.is_full) for e in events}
    assumed = {
        e.id
        for e in events
        if full[e.id] and e.id not in stated and getattr(e, "full_stated", None) is False
    }
    return full, assumed


def build_energy(
    events,
    reviews,
    readings,
    vehicle_events,
    vehicle,
    settings,
    latest_day,
    odometer_reviews=None,
    series=None,
    full_reviews=None,
    reference=None,
    spans=None,
):
    events = list(events)
    full, assumed = effective_full(events, full_reviews)
    eras = build_eras(vehicle, vehicle_events)
    streams, quantity, info = _classify_events(events, list(reviews), vehicle, settings, eras)
    walk = _Walk(
        list(readings),
        events,
        reset_times(vehicle_events),
        vehicle,
        settings,
        {r.energy_event_id: r for r in (odometer_reviews or [])},
        series,
        spans,
    )
    hybrid = vehicle.energy_type == "hybrid"
    results = {}
    windows = []
    notices = []
    for event in events:
        results[event.id] = {
            "energy_event_id": event.id,
            "window_index": None,
            "quantity_used": _round(quantity[event.id]),
            "unit": event.unit,
            "distance_since_previous_km": None,
            "distance_uncertainty_km": None,
            "no_distance": False,
            "odometer_state": None,
            "odometer_used_km": None,
            "odometer_before_km": None,
            "odometer_after_km": None,
            **info[event.id],
            **walk.event_odometer.get(event.id, {}),
        }
    for energy_type, stream in sorted(streams.items()):
        active = [e for e in stream if not info[e.id]["held"]]
        held = [e for e in stream if info[e.id]["held"] and info[e.id]["held_reason"] != LEFT_OUT]
        for previous, event in zip(active, active[1:]):
            reason, low, high = walk.between(walk.bounds(previous), walk.bounds(event))
            if reason is not None:
                continue
            distance = (low + high) / 2
            uncertainty = (high - low) / 2
            row = results[event.id]
            row["distance_since_previous_km"] = _round(distance)
            row["distance_uncertainty_km"] = _round(uncertainty)
            row["no_distance"] = (
                distance + uncertainty <= settings.energy_zero_km
                and quantity[event.id] >= _minimum(event.unit, settings)
            )
        if hybrid:
            continue
        for number, era in enumerate(eras):
            if len(eras) > 1 and era.energy_type != energy_type:
                continue
            start = era.start
            end = eras[number + 1].start if number + 1 < len(eras) else None
            segment = [
                e
                for e in active
                if (start is None or e.occurred_at >= start) and (end is None or e.occurred_at < end)
            ]
            segment_held = [
                e
                for e in held
                if (start is None or e.occurred_at >= start) and (end is None or e.occurred_at < end)
            ]
            ctx = {
                "vehicle": vehicle,
                "settings": settings,
                "latest_day": latest_day,
                "era": era,
                "era_ended": end is not None,
                "full": full,
                "reference": reference,
                "spans": spans or {},
            }
            history = []
            previous_window = None
            for opener, members, closed, joined in _joined_spans(
                segment, walk, quantity, results, history, ctx
            ):
                window = _new_window(
                    len(windows),
                    energy_type,
                    (opener or members[0]).unit,
                    opener,
                    members,
                    closed,
                    _held_in_span(segment_held, opener, members, closed) if members or opener else [],
                    era,
                )
                window["joined_windows"] = joined
                window["full_assumed_event_ids"] = [
                    e.id
                    for e in (opener, members[-1] if closed and members else None)
                    if e is not None and e.id in assumed
                ]
                windows.append(window)
                for member in members:
                    results[member.id]["window_index"] = window["index"]
                _judge(window, opener, members, closed, walk, quantity, results, history, ctx)
                if closed and previous_window is not None and _try_net(
                    previous_window, window, history, notices, settings
                ):
                    previous_window = None
                else:
                    previous_window = window if closed else None
    notices.extend(_low_notices(windows))
    for window in windows:
        for key in [k for k in window if k.startswith("_")]:
            del window[key]
    return windows, [results[e.id] for e in events], notices


def propose_reference(windows, vehicle, settings, vehicle_events=(), held_dates=()):
    if vehicle.energy_type == "hybrid":
        return None
    era = build_eras(vehicle, vehicle_events)[-1]
    model = era.baseline_efficiency
    if not model:
        return None
    groups = {}
    for window in windows:
        if window["state"] == "pending" or window["close_day"] is None or window["closed_at"] is None:
            continue
        if era.start is not None and (window["opened_at"] or window["closed_at"]) < era.start:
            continue
        if window["state"] in ("uncertain", "not_assessable", "unverifiable") or window["held_event_ids"]:
            continue
        groups.setdefault((window["unit"], window["measure_point"]), []).append(window)
    needed = int(settings.low_proposal_windows)
    best = None
    for (unit, point), members in groups.items():
        members.sort(key=lambda w: (w["close_day"], w["index"]))
        last = members[-needed:]
        if len(last) < needed or not all(w["state"] == "low" for w in last):
            continue
        if best is None or last[-1]["close_day"] > best[2][-1]["close_day"]:
            best = (unit, point, last)
    if best is None:
        return None
    unit, point, last = best
    factor = 1 + settings.ev_wall_loss if point in WALL_LIKE else 1
    values = [w["distance_km"] * factor / w["used_qty"] for w in last]
    proposed = statistics.median(values)
    first_day = min(w["open_day"] for w in last)
    last_day = max(w["close_day"] for w in last)
    withheld = any(first_day <= day <= last_day for day in held_dates)
    return {
        "state": "withheld" if withheld else "offered",
        "reason": "fills_held" if withheld else None,
        "energy_unit": unit,
        "efficiency_unit": era.efficiency_unit,
        "measure_point": point if era.energy_type == "ev" else None,
        "proposed_efficiency": round(proposed, 4),
        "model_efficiency": model,
        "headroom_qty": round(100 / model - 100 / proposed, 4),
        "median_gap_pct": round(statistics.median(w["gap_pct"] for w in last), 4),
        "window_indexes": [w["index"] for w in last],
        "windows_used": len(last),
    }


def apply_overlay(days, windows, settings, hybrid=False):
    ordered = sorted(
        windows,
        key=lambda w: (w["close_day"] is None, w["close_day"] or date.max, w["open_day"]),
    )
    rows = []
    for source in days:
        row = dict(source)
        if hybrid:
            row["energy_window_index"] = None
            row["energy_state"] = "not_assessable"
            rows.append(row)
            continue
        match = next(
            (
                w
                for w in ordered
                if w["open_day"] <= row["day"]
                and (w["close_day"] is None or row["day"] <= w["close_day"])
            ),
            None,
        )
        row["energy_window_index"] = match["index"] if match else None
        row["energy_state"] = match["state"] if match else None
        if match is not None and row["state"] == "ok":
            if match["state"] == "pending":
                row["state"] = "energy_pending"
            elif match["state"] == "unverifiable":
                row.update(state="problem", problem="energy_unverifiable")
        rows.append(row)
    return rows


def baseline_check(windows, vehicle, settings, confirmation=None, vehicle_events=()):
    era = build_eras(vehicle, vehicle_events)[-1]
    result = {
        "state": "insufficient",
        "own_efficiency": None,
        "model_efficiency": era.baseline_efficiency,
        "efficiency_unit": era.efficiency_unit,
        "worse_share": None,
        "windows_used": 0,
        "measure_point": None,
    }
    if vehicle.energy_type == "hybrid":
        return result
    usable = [
        w
        for w in windows
        if w["closed_at"] is not None
        and (era.start is None or (w["opened_at"] or w["closed_at"]) >= era.start)
        and w["state"] == "ok"
        and not w["held_event_ids"]
        and w["used_qty"] > 0
        and w["distance_km"]
        and w["measure_point"] != "mixed"
    ]
    result["windows_used"] = len(usable)
    if len(usable) < settings.own_history_windows:
        return result
    points = {w["measure_point"] for w in usable}
    if len(points) > 1:
        return result
    point = next(iter(points))
    values = []
    for w in usable:
        factor = 1 + settings.ev_wall_loss if point in WALL_LIKE else 1
        values.append(w["distance_km"] * factor / w["used_qty"])
    own = statistics.median(values)
    model = era.baseline_efficiency
    share = (model - own) / model if model else None
    result.update(
        own_efficiency=round(own, 4),
        worse_share=None if share is None else round(share, 4),
        measure_point=point if era.energy_type == "ev" else None,
        state="worse" if share is not None and share > settings.own_worse_pct else "none",
    )
    if (
        result["state"] == "worse"
        and confirmation is not None
        and confirmation.own_efficiency
        and (confirmation.own_efficiency - own) / confirmation.own_efficiency <= settings.own_worse_pct
    ):
        result["state"] = "confirmed"
    return result
