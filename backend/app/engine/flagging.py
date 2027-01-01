from datetime import timedelta

from app.engine.distance import WITHIN_ROUNDING
from app.engine.duplicates import DUPLICATE_REASONS

DAY_KINDS = (
    "distance_persistent",
    "distance_cumulative",
    "tracker_offline",
    "odometer_problem",
    "gps_exceeds_odometer",
)
HOLDABLE_KINDS = (
    "distance_persistent",
    "distance_cumulative",
    "tracker_offline",
)
CODES = {
    "distance_persistent": "persistent",
    "distance_cumulative": "slow_surplus",
    "tracker_offline": "tracker_offline",
    "odometer_problem": "odometer_problem",
    "gps_exceeds_odometer": "gps_exceeds_odometer",
    "energy_gap": "energy_gap",
    "energy_without_distance": "energy_without_distance",
    "energy_unverifiable": "energy_unverifiable",
    "energy_event_held": "energy_event_held",
}
WATCH_KINDS = ("distance_cumulative",)
MIN_BY_UNIT = {"litre": "energy_min_litre", "kg": "energy_min_kg", "kWh": "energy_min_kwh"}


def _r1(value):
    return None if value is None else round(value, 1)


def _r2(value):
    return None if value is None else round(value, 2)


def build_units(day_rows, intervals):
    units = []
    settling_days = {
        r.day
        for r in day_rows
        if getattr(r, "settling", False) or getattr(r, "reason", None) == "baseline_changed"
    }
    for row in day_rows:
        if row.interval_id is not None:
            continue
        counting = bool(row.counts_for_persistence) or (
            getattr(row, "reason", None) == WITHIN_ROUNDING and row.state in ("ok", "energy_pending")
        )
        state = row.state
        if counting:
            state = "gap" if row.state == "gap" else "ok"
        units.append(
            {
                "day": row.day,
                "days": [row.day],
                "interval": False,
                "state": state,
                "problem": row.problem,
                "counting": counting,
                "held": row.fleet_hold is not None,
                "settling": bool(getattr(row, "settling", False))
                or getattr(row, "reason", None) == "baseline_changed",
                "excess_km": row.excess_km,
                "odo_km": row.odo_km,
                "gps_surplus_km": row.gps_surplus_km,
                "coverage": row.coverage,
            }
        )
    for row in intervals:
        counting = row.state in ("ok", "gap")
        units.append(
            {
                "day": row.end_day,
                "days": [row.start_day + timedelta(days=i) for i in range(row.days)],
                "interval": True,
                "state": row.state,
                "problem": row.problem,
                "counting": counting,
                "held": False,
                "settling": row.end_day in settling_days,
                "excess_km": row.excess_km,
                "odo_km": row.odo_km,
                "gps_surplus_km": row.gps_surplus_km,
                "coverage": row.coverage,
            }
        )
    units.sort(key=lambda u: u["day"])
    return units


CODES_WITH_USED_SPAN = ("distance_persistent", "distance_cumulative", "tracker_offline")


def _ordinal(day):
    return day.toordinal()


def judged_clock(units, settings, latest_day, shadow=False):
    if not units:
        return _ordinal
    judged = set()
    used = set()
    every = []
    for unit in units:
        every.extend(unit["days"])
        if unit["counting"] and not unit.get("settling") and (shadow or not unit["held"]):
            judged.update(unit["days"])
            used.add(unit["day"])
    if not judged and not settings.episode_pause:
        return _ordinal
    start = min(every)
    end = max(every)
    if latest_day is not None and latest_day > end:
        end = latest_day
    limit = int(settings.watch_promote_days)
    last_used = max(used) if used else end
    used_mode = not settings.episode_pause
    table = {}
    counter = 0
    run = 0
    day = start
    while day <= end:
        if used_mode:
            if day in used or day > last_used:
                counter += 1
        elif day in judged:
            counter += 1
            run = 0
        else:
            run += 1
            if run > limit:
                counter += 1
        table[day] = counter
        day += timedelta(days=1)

    def position(d):
        if d < start:
            return table[start] - (start - d).days
        if d > end:
            return table[end] + (d - end).days
        return table[d]

    position.cap = int(settings.used_day_cap_days) if used_mode else None
    return position


def _age(clock, d, unit):
    cap = getattr(clock, "cap", None)
    if cap is not None and (d - unit["day"]).days >= cap:
        return float("inf")
    return clock(d) - clock(unit["day"])


def _persistent(counting, i, settings, clock):
    d = counting[i]["day"]
    run = []
    j = i
    while (
        j >= 0
        and counting[j]["state"] == "gap"
        and _age(clock, d, counting[j]) < settings.window_days
    ):
        run.append(counting[j])
        j -= 1
    run.reverse()
    return run if len(run) >= settings.persistence_days else None


def _cumulative(counting, i, settings, clock):
    d = counting[i]["day"]
    window = [u for u in counting[: i + 1] if _age(clock, d, u) < settings.window_days]
    if len(window) < settings.cum_min_units:
        return None
    total = sum(u["excess_km"] or 0 for u in window)
    odo = sum(u["odo_km"] or 0 for u in window)
    lean = [u for u in window if (u["excess_km"] or 0) >= settings.lean_min_km]
    if total < settings.cum_min_km or total < settings.cum_pct * odo:
        return None
    if len(lean) / len(window) < settings.lean_share:
        return None
    return lean, {"window_units": len(window)}


def _offline(counting, i, settings, clock):
    d = counting[i]["day"]
    window = [
        u
        for u in counting[: i + 1]
        if _age(clock, d, u) < settings.window_days and u["problem"] == "tracker_offline"
    ]
    return window if len(window) >= settings.offline_flag_days else None


def _unit_key(unit):
    return (unit["day"], unit["interval"])


def _episodes(kind, hits, settings, latest_day, facts_for, clock=_ordinal):
    if not hits:
        return []
    groups = [[hits[0]]]
    for hit in hits[1:]:
        if clock(hit[0]) - clock(groups[-1][-1][0]) <= settings.episode_close_days:
            groups[-1].append(hit)
        else:
            groups.append([hit])
    episodes = []
    for group in groups:
        union = {}
        for _, evidence, _ in group:
            for unit in evidence:
                union[_unit_key(unit)] = unit
        units = sorted(union.values(), key=lambda u: u["day"])
        days = sorted({day for u in units for day in u["days"]})
        first, last = group[0][0], group[-1][0]
        extra = group[-1][2]
        facts = facts_for(units, extra)
        if kind in CODES_WITH_USED_SPAN and getattr(clock, "cap", None) is not None:
            facts["used_days_covered"] = clock(units[-1]["day"]) - clock(units[0]["day"]) + 1
        km = None
        if kind in ("distance_persistent", "distance_cumulative", "tracker_offline"):
            km = _r1(sum(u["excess_km"] or 0 for u in units))
            facts["unexplained_km"] = km
        reference = latest_day or last
        figures = []
        if km is not None:
            figures = [
                {
                    "day": u["day"],
                    "value": u["excess_km"] or 0,
                    "days": list(u["days"]),
                    "shortfall": u["problem"] == "gps_shortfall",
                }
                for u in units
            ]
        episodes.append(
            {
                "kind": kind,
                "subject": None,
                "figures": figures,
                "first_as_of": first,
                "last_as_of": last,
                "window_start": days[0],
                "window_end": days[-1],
                "unexplained_km": km,
                "unexplained_energy": None,
                "energy_unit": None,
                "evidence_days": days,
                "evidence_windows": [],
                "evidence_events": [],
                "code": CODES[kind],
                "facts": facts,
                "status": "open" if clock(reference) - clock(last) < settings.episode_close_days else "ended",
                "suppressed_by_notice": False,
                "held_state": None,
                "tier": "flag",
                "promotion_reason": None,
                "promoted_on": None,
            }
        )
    return episodes


def _promotion(episode, settings, steady, clock):
    first = episode["first_as_of"]
    last = episode["last_as_of"]
    needed = int(settings.watch_promote_days)
    if steady and steady.get("status") == "proposed":
        needed *= int(settings.watch_ratio_factor)
    persisted = None
    day = first
    while day <= last:
        if clock(day) - clock(first) + 1 >= needed:
            persisted = day
            break
        day += timedelta(days=1)
    grew = None
    figures = sorted(episode["figures"], key=lambda f: f["day"])
    window = int(settings.window_days)
    if figures:
        origin = figures[0]["day"]
        early = sum(f["value"] for f in figures if clock(f["day"]) - clock(origin) < window)
        if early > 0:
            day = first
            while day <= last:
                if clock(day) - clock(first) >= 2 * window - 1:
                    late = sum(
                        f["value"]
                        for f in figures
                        if f["day"] <= day and clock(day) - clock(f["day"]) < window
                    )
                    if late >= settings.watch_growth_mult * early:
                        grew = day
                        break
                day += timedelta(days=1)
    options = [(d, r) for d, r in ((persisted, "persisted"), (grew, "grew")) if d is not None]
    if not options:
        return None, None, needed
    day, reason = min(options, key=lambda o: o[0])
    return day, reason, needed


def apply_tier(episode, settings, steady, clock=_ordinal):
    if episode["kind"] not in WATCH_KINDS:
        return
    day, reason, needed = _promotion(episode, settings, steady, clock)
    facts = episode["facts"]
    first = episode["first_as_of"]
    last = episode["last_as_of"]
    facts["watch_days"] = clock(last) - clock(first) + 1
    facts["calendar_days"] = (last - first).days + 1
    facts["paused_days"] = facts["calendar_days"] - facts["watch_days"]
    facts["running_km"] = facts.get("unexplained_km")
    facts["episode_pause"] = int(settings.episode_pause)
    facts["watch_promote_days"] = needed
    facts["persistence_days"] = int(settings.persistence_days)
    episode["promoted_on"] = day
    episode["promotion_reason"] = reason
    if day is None:
        episode["tier"] = "watch"
        facts["tier"] = "watch"
    else:
        episode["tier"] = "flag"
        facts["tier"] = "flag"
        facts["promotion_reason"] = reason
        facts["promotion_days"] = clock(day) - clock(first) + 1


def _steady_facts(steady):
    if not steady:
        return {}
    applied = steady.get("confirmed_ratio")
    if applied is not None:
        facts = {"steady_ratio_applied": applied, "steady_ratio_applied_pct": round(applied * 100, 1)}
        if steady.get("ignored_km_week") is not None:
            facts["steady_ratio_ignored_km_week"] = steady["ignored_km_week"]
        if steady.get("applying"):
            if steady.get("review_state") == "due" and steady.get("lapses_on"):
                facts["steady_ratio_review"] = "due"
                facts["steady_ratio_lapses_on"] = steady["lapses_on"]
        else:
            facts["steady_ratio_lapsed"] = True
            facts["steady_ratio_review"] = steady.get("review_state")
        return facts
    if steady.get("status") == "proposed" and steady.get("proposed_ratio") is not None:
        facts = {
            "steady_ratio_proposed": steady["proposed_ratio"],
            "steady_ratio_proposed_pct": round(steady["proposed_ratio"] * 100, 1),
            "steady_ratio_days": steady["days_used"],
        }
        if steady.get("proposed_ignored_km_week") is not None:
            facts["steady_ratio_proposed_ignored_km_week"] = steady["proposed_ignored_km_week"]
        return facts
    return {}


def _distance_facts(kind, settings, heartbeat, steady=None):
    def build(units, extra):
        facts = {
            "units": len(units),
            "first_day": units[0]["day"].isoformat(),
            "last_day": units[-1]["day"].isoformat(),
            "paid_only": any(u["coverage"] == "paid_only" for u in units),
            "held": False,
            "subject": None,
        }
        if kind in ("distance_persistent", "distance_cumulative"):
            facts.update(
                heartbeat=heartbeat,
                gps_shortfall_days=sum(1 for u in units if u["problem"] == "gps_shortfall"),
            )
            facts.update(_steady_facts(steady))
        if kind == "distance_persistent":
            facts.update(tol_abs_km=settings.tol_abs_km, tol_pct=settings.tol_pct)
        elif kind == "distance_cumulative":
            facts.update(window_days=settings.window_days)
        elif kind == "tracker_offline":
            facts.update(days=len(units), heartbeat=heartbeat)
        return facts

    return build


def _problem_facts(kind):
    def build(units, extra):
        facts = {
            "units": len(units),
            "first_day": units[0]["day"].isoformat(),
            "last_day": units[-1]["day"].isoformat(),
            "paid_only": False,
            "held": False,
            "subject": None,
        }
        if kind == "odometer_problem":
            facts.update(
                backward_days=sum(1 for u in units if u["problem"] == "odometer_backward"),
                stalled_days=sum(1 for u in units if u["problem"] == "odometer_stalled"),
            )
        else:
            facts.update(
                surplus_km=_r1(sum(u["gps_surplus_km"] or 0 for u in units)),
                days=len(units),
            )
        return facts

    return build


def build_distance_flags(units, settings, latest_day, heartbeat=True, shadow=False, steady=None):
    clock = judged_clock(units, settings, latest_day, shadow)
    units = [u for u in units if not u.get("settling")]
    def eligible(u):
        return u["counting"] and (shadow or not u["held"])

    counting = [u for u in units if eligible(u)]
    episodes = []
    rules = (
        ("distance_persistent", _persistent),
        ("distance_cumulative", _cumulative),
        ("tracker_offline", _offline),
    )
    for kind, rule in rules:
        hits = []
        if kind == "distance_cumulative" and len(counting) < settings.min_used_days:
            continue
        for i, unit in enumerate(counting):
            result = rule(counting, i, settings, clock)
            if result is None:
                continue
            extra = {}
            if isinstance(result, tuple):
                result, extra = result
            hits.append((unit["day"], result, extra))
        found = _episodes(
            kind, hits, settings, latest_day, _distance_facts(kind, settings, heartbeat, steady), clock
        )
        for episode in found:
            apply_tier(episode, settings, steady, clock)
        episodes += found
    if shadow:
        return episodes

    hits = [
        (u["day"], [u], {})
        for u in units
        if u["problem"] in ("odometer_backward", "odometer_stalled")
    ]
    episodes += _episodes("odometer_problem", hits, settings, latest_day, _problem_facts("odometer_problem"))

    sequence = [u for u in units if u["problem"] == "gps_exceeds_odometer" or eligible(u)]
    hits = []
    run = []
    for unit in sequence:
        if unit["problem"] != "gps_exceeds_odometer":
            run = []
            continue
        run.append(unit)
        trailing = [u for u in run if (unit["day"] - u["day"]).days < settings.window_days]
        if len(trailing) >= settings.persistence_days:
            hits.append((unit["day"], trailing, {}))
    episodes += _episodes(
        "gps_exceeds_odometer", hits, settings, latest_day, _problem_facts("gps_exceeds_odometer")
    )
    return episodes


def _energy_episode(kind, subject, first, last, window_start, window_end, status, **values):
    base = {
        "kind": kind,
        "subject": subject,
        "figures": [],
        "first_as_of": first,
        "last_as_of": last,
        "window_start": window_start,
        "window_end": window_end,
        "unexplained_km": None,
        "unexplained_energy": None,
        "energy_unit": None,
        "evidence_days": [],
        "evidence_windows": [],
        "evidence_events": [],
        "code": CODES[kind],
        "facts": {},
        "status": status,
        "suppressed_by_notice": False,
        "held_state": None,
        "tier": "flag",
        "promotion_reason": None,
        "promoted_on": None,
    }
    base.update(values)
    base["facts"]["subject"] = subject
    base["facts"]["held"] = False
    base["facts"]["paid_only"] = False
    return base


def _gap_units(windows):
    closed = [w for w in windows if w.closed_at is not None]
    closed.sort(key=lambda w: (w.closed_at, w.id))
    by_id = {w.id: w for w in closed}
    seen = set()
    units = []
    for window in closed:
        if window.id in seen:
            continue
        seen.add(window.id)
        if window.state == "netted":
            partner = by_id.get(window.netted_with_id)
            members = [window] + ([partner] if partner is not None else [])
            if partner is not None:
                seen.add(partner.id)
            day = max(m.close_day for m in members)
            gap = window.net_gap_qty
            state = "gap" if window.net_state == "gap" else "ok"
            units.append({"state": state, "day": day, "windows": members, "gap": gap})
            continue
        if window.no_distance or window.state in ("uncertain", "low", "not_assessable"):
            continue
        if window.state == "gap":
            units.append({"state": "gap", "day": window.close_day, "windows": [window], "gap": window.gap_qty})
        elif window.state == "ok":
            units.append({"state": "ok", "day": window.close_day, "windows": [window], "gap": window.gap_qty})
    return units


def _assumed(window):
    return bool(getattr(window, "full_assumed_event_ids", None))


def _energy_gap_flags(windows, settings, latest_day):
    flags = []
    by_type = {}
    for window in windows:
        by_type.setdefault(window.energy_type, []).append(window)
    need = settings.energy_persistence_windows
    for energy_type, group in sorted(by_type.items()):
        units = _gap_units(group)
        runs = []
        current = []
        for unit in units:
            if unit["state"] == "gap":
                current.append(unit)
            else:
                if current:
                    runs.append(current)
                current = []
        if current:
            runs.append(current)
        for run in runs:
            assumed_units = [all(_assumed(w) for w in unit["windows"]) for unit in run]
            needed = need + (int(settings.assumed_extra_windows) if all(assumed_units) else 0)
            if len(run) < needed:
                continue
            members = [w for unit in run for w in unit["windows"]]
            last = run[-1]["day"]
            first = run[needed - 1]["day"]
            unit_name = members[0].unit
            used = sum(w.used_qty or 0 for w in members)
            expected = sum(w.expected_qty or 0 for w in members)
            gap = sum(max(unit["gap"] or 0, 0) for unit in run)
            shares = [
                w.gap_qty / w.expected_qty * 100
                for w in members
                if w.gap_qty is not None and w.expected_qty
            ]
            reference = latest_day or last
            flags.append(
                _energy_episode(
                    "energy_gap",
                    energy_type,
                    first,
                    last,
                    min(w.open_day for w in members),
                    last,
                    "open" if (reference - last).days < settings.episode_close_days else "ended",
                    unexplained_energy=_r2(gap),
                    energy_unit=unit_name,
                    figures=[
                        {
                            "day": unit["day"],
                            "value": max(unit["gap"] or 0, 0),
                            "days": [w.close_day for w in unit["windows"]],
                            "windows": [w.id for w in unit["windows"]],
                            "used": sum(w.used_qty or 0 for w in unit["windows"]),
                            "expected": sum(w.expected_qty or 0 for w in unit["windows"]),
                        }
                        for unit in run
                    ],
                    evidence_days=sorted({w.close_day for w in members}),
                    evidence_windows=[w.id for w in members],
                    facts={
                        "windows": len(run),
                        "assumed_windows": sum(assumed_units),
                        "used_qty": _r2(used),
                        "expected_qty": _r2(expected),
                        "gap_qty": _r2(gap),
                        "lowest_gap_pct": min(shares) if shares else None,
                        "tol_pct": settings.energy_tol_pct * 100,
                        "unit": unit_name,
                        "measure_point": members[-1].measure_point,
                        "energy_type": energy_type,
                    },
                )
            )
    return flags


STANDBY_BY_UNIT = {"litre": "standby_min_litre", "kg": "standby_min_kg", "kWh": "standby_min_kwh"}


def _no_distance_chains(results, settings):
    rows = sorted(
        (r for r in results if r.no_distance and not r.held), key=lambda r: (r.occurred_at, r.energy_event_id)
    )
    groups = []
    for row in rows:
        for group in reversed(groups):
            if group[-1].unit == row.unit:
                if (row.occurred_at.date() - group[-1].occurred_at.date()).days <= settings.window_days:
                    group.append(row)
                    break
                continue
        else:
            groups.append([row])
    return groups


def _chain_is_flag(group, settings):
    minimum = getattr(settings, STANDBY_BY_UNIT[group[0].unit])
    return sum(r.quantity_used for r in group) >= minimum


def standby_notes(results, settings):
    notes = []
    for group in _no_distance_chains(results, settings):
        if _chain_is_flag(group, settings):
            continue
        notes.append(
            {
                "first_day": group[0].occurred_at.date(),
                "last_day": group[-1].occurred_at.date(),
                "event_count": len(group),
                "quantity": _r2(sum(r.quantity_used for r in group)),
                "unit": group[0].unit,
            }
        )
    return notes


def _without_distance_flags(results, settings, latest_day):
    flags = []
    for group in _no_distance_chains(results, settings):
        if not _chain_is_flag(group, settings):
            continue
        first = group[0].occurred_at.date()
        last = group[-1].occurred_at.date()
        quantity = sum(r.quantity_used for r in group)
        unit = group[0].unit
        reference = latest_day or last
        flags.append(
            _energy_episode(
                "energy_without_distance",
                None,
                first,
                last,
                first,
                last,
                "open" if (reference - last).days < settings.episode_close_days else "ended",
                unexplained_energy=_r2(quantity),
                energy_unit=unit,
                figures=[
                    {
                        "day": r.occurred_at.date(),
                        "value": r.quantity_used,
                        "days": [r.occurred_at.date()],
                        "events": [r.energy_event_id],
                        "windows": [r.window_id] if r.window_id is not None else [],
                    }
                    for r in group
                ],
                evidence_days=sorted({r.occurred_at.date() for r in group}),
                evidence_windows=sorted({r.window_id for r in group if r.window_id is not None}),
                evidence_events=[r.energy_event_id for r in group],
                facts={"quantity": _r2(quantity), "unit": unit, "fills": len(group)},
            )
        )
    return flags


def _unverifiable_flags(windows, settings, latest_day):
    flags = []
    for window in windows:
        if window.state != "unverifiable" or latest_day is None or getattr(window, "reason", None) == "type_changed":
            continue
        first = window.open_day + timedelta(days=int(settings.energy_open_days) + 1)
        suspect = bool(window.estimate_suspect)
        gap = window.gap_qty if suspect and window.gap_qty is not None and window.gap_qty > 0 else None
        subject = f"{window.energy_type}:{window.open_day.isoformat()}"
        flags.append(
            _energy_episode(
                "energy_unverifiable",
                subject,
                first,
                max(first, latest_day),
                window.open_day,
                latest_day,
                "open",
                unexplained_energy=_r2(gap),
                energy_unit=window.unit if gap is not None else None,
                evidence_days=[window.open_day],
                evidence_windows=[window.id],
                facts={
                    "days_open": (latest_day - window.open_day).days,
                    "used_qty": _r2(window.used_qty),
                    "expected_qty": _r2(window.expected_qty),
                    "gap_qty": _r2(window.gap_qty) if suspect else None,
                    "unit": window.unit,
                    "estimate_suspect": suspect,
                    "no_full_fill": window.open_basis == "first_event",
                },
            )
        )
    return flags


def _held_flags(results, latest_day):
    flags = []
    for result in results:
        if not result.held or latest_day is None:
            continue
        if getattr(result, "held_reason", None) in DUPLICATE_REASONS + ("far_above_own_fills",):
            continue
        day = result.occurred_at.date()
        flags.append(
            _energy_episode(
                "energy_event_held",
                str(result.energy_event_id),
                day,
                max(day, latest_day),
                day,
                latest_day,
                "open",
                evidence_days=[day],
                evidence_windows=[result.window_id] if result.window_id is not None else [],
                evidence_events=[result.energy_event_id],
                facts={
                    "quantity": _r2(result.quantity_used),
                    "unit": result.unit,
                    "capacity_qty": _r2(result.capacity_effective_qty),
                    "event_id": result.energy_event_id,
                },
            )
        )
    return flags


def build_energy_flags(windows, results, settings, latest_day):
    return (
        _energy_gap_flags(windows, settings, latest_day)
        + _without_distance_flags(results, settings, latest_day)
        + _unverifiable_flags(windows, settings, latest_day)
        + _held_flags(results, latest_day)
    )


def figure_after(episode, floor):
    return sum(f["value"] for f in episode["figures"] if f["day"] > floor)


def growth_threshold(kind, checked, settings, unit):
    if kind in ("energy_gap", "energy_without_distance"):
        minimum = getattr(settings, MIN_BY_UNIT[unit])
    else:
        minimum = settings.cum_min_km
    return max(settings.checked_growth_pct * (checked or 0), minimum)


def restrict(episode, floor):
    if not episode["figures"]:
        return episode
    figures = [f for f in episode["figures"] if f["day"] > floor]
    if not figures:
        return None
    days = sorted({d for f in figures for d in f["days"] if d > floor})
    total = sum(f["value"] for f in figures)
    facts = dict(episode["facts"])
    for key in ("units", "days", "gap_units", "windows", "fills"):
        if key in facts:
            facts[key] = len(figures)
    if "gps_shortfall_days" in facts:
        facts["gps_shortfall_days"] = sum(1 for f in figures if f.get("shortfall"))
    if "first_day" in facts:
        facts["first_day"] = days[0].isoformat()
        facts["last_day"] = days[-1].isoformat()
    result = dict(episode)
    result.update(
        figures=figures,
        facts=facts,
        first_as_of=max(episode["first_as_of"], floor + timedelta(days=1)),
        window_start=days[0],
        window_end=days[-1],
        evidence_days=days,
    )
    if episode["kind"] in ("energy_gap", "energy_without_distance"):
        facts["gap_qty" if episode["kind"] == "energy_gap" else "quantity"] = _r2(total)
        if episode["kind"] == "energy_gap":
            facts["used_qty"] = _r2(sum(f["used"] for f in figures))
            facts["expected_qty"] = _r2(sum(f["expected"] for f in figures))
            result["evidence_windows"] = [w for f in figures for w in f["windows"]]
        else:
            result["evidence_windows"] = sorted({w for f in figures for w in f["windows"]})
            result["evidence_events"] = [e for f in figures for e in f["events"]]
        result["unexplained_energy"] = _r2(total)
    else:
        result["unexplained_km"] = _r1(total)
        facts["unexplained_km"] = _r1(total)
        if "running_km" in facts:
            facts["running_km"] = _r1(total)
    return result
