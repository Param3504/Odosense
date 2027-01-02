import random
from contextlib import contextmanager
from dataclasses import fields, replace
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

from app.config import Settings
from app.engine.distance import build_days
from app.engine.energy import build_energy
from app.engine.explain import CAUSE_UNKNOWN_TEXT, flag_text
from app.engine import flagging
from app.engine.fleet import build_fleet
from app.engine.ratio import propose_ratio, review_state
from app.engine.flagging import WATCH_KINDS
from app.services.flags import _episodes_for, _overlaps, held_checks
from app.services.rebuild import _mark_settling

START = date(2026, 9, 1)
DAYS = 42
SEEDS = tuple(range(1, 21))
OUTAGE = (20, 21, 22)
WEEKS = DAYS // 7
DRIP_RATIO = 0.0667

SOURCES = [
    SimpleNamespace(name="platform", coverage="all_movement", priority=100),
    SimpleNamespace(name="paid", coverage="paid_only", priority=100),
]

CARS = (
    ("honest_dropouts", "honest", None),
    ("honest_late", "honest", None),
    ("paid_control", "honest", None),
    ("honest_7pct", "ratio", None),
    ("honest_12pct", "ratio", None),
    ("drip", "planted", 14),
    ("two_in_three", "planted", 14),
    ("three_day", "planted", 30),
    ("theft_energy", "planted", 14),
    ("outage_gap", "planted", 20),
    ("no_heartbeat_short", "planted", 10),
    ("outage_cover", "cover", None),
)

RULESETS = {
    "S0": ("distance_persistent",),
    "S1": ("distance_persistent", "distance_cumulative"),
}
TIERED = {"S0": "S0", "T (S1 with tiers)": "S1"}
SCORED = (
    ("S0", "S0", 3),
    ("S1", "S1", 3),
    ("S0 persistence 2", "S0", 2),
    ("S0 persistence 4", "S0", 4),
)
HONEST = ("honest_dropouts", "honest_late", "paid_control")
RATIO = ("honest_7pct", "honest_12pct")
PLANTED = tuple(name for name, role, _ in CARS if role == "planted")
LEAK_DAY = {name: leak for name, _, leak in CARS}
REPLAY_FROM = 10
HORIZON = 63
CAL = "T-cal (calendar clock, the rule before EC-108)"
CAL63 = "T-cal 63 days"
CALENDAR_LABELS = (CAL, CAL63)
PAUSE_SETS = (
    ("T0", 0, DAYS),
    ("T1", 1, DAYS),
    (CAL, 0, DAYS),
    ("T0 63 days", 0, HORIZON),
    ("T1 63 days", 1, HORIZON),
    (CAL63, 0, HORIZON),
)
FROZEN = {"detected_flag": 80, "honest_flags": 3, "honest_watch": 43}


@contextmanager
def calendar_clock():
    real = flagging.judged_clock

    def calendar(units, settings, latest_day, shadow=False):
        return flagging._ordinal

    flagging.judged_clock = calendar
    try:
        yield
    finally:
        flagging.judged_clock = real


def _day_values(name, rng, i):
    noise = rng.uniform(0, 3)
    if name in ("honest_dropouts", "honest_late"):
        odo = round(rng.uniform(100, 200), 1)
        chance = 0.12 if name == "honest_dropouts" else 0.2
        if rng.random() < chance:
            return odo, odo - rng.uniform(12, 25)
        return odo, odo - noise
    if name in ("honest_7pct", "honest_12pct"):
        odo = round(rng.uniform(100, 200), 1)
        base = 0.93 if name == "honest_7pct" else 0.88
        return odo, odo * (base + rng.gauss(0, 0.01))
    if name == "outage_cover":
        odo = round(rng.uniform(140, 160), 1)
        if i in OUTAGE:
            odo = round(odo * 3, 1)
        return odo, odo - noise
    if name == "paid_control":
        odo = round(rng.uniform(100, 200), 1)
        return odo, min(odo, odo * (0.75 + rng.gauss(0, 0.03)))
    if name == "drip":
        return 120.0, 120.0 - noise if i < 14 else 112.0 - rng.uniform(0, 1)
    if name == "two_in_three":
        leaking = i >= 14 and (i - 14) % 3 in (0, 1)
        return 150.0, 125.0 - noise if leaking else 150.0 - noise
    if name == "three_day":
        return 150.0, 120.0 - noise if 30 <= i <= 32 else 150.0 - noise
    if name == "theft_energy":
        return 150.0, 120.0 - noise if i >= 14 else 150.0 - noise
    if name == "outage_gap":
        return 150.0, 132.0 - rng.uniform(0, 1) if i in OUTAGE else 150.0 - noise
    odo = 150.0
    if i >= 10:
        return odo, odo * rng.uniform(0.55, 0.65)
    return odo, odo - noise


def make_fleet(seed, days=DAYS):
    fleet = []
    for index, (name, role, leak) in enumerate(CARS, start=1):
        rng = random.Random(seed * 100 + index)
        source = "paid" if name == "paid_control" else "platform"
        heartbeat = name != "no_heartbeat_short"
        affected = name not in ("outage_gap", "paid_control")
        total = 10000.0 + index * 1000
        readings = [
            SimpleNamespace(
                recorded_at=datetime.combine(START - timedelta(days=1), time(22)),
                reading_km=total,
                source="manual",
            )
        ]
        trips = []
        seen = []
        events = []
        odometer_at = {}
        since_fill = 0.0
        for i in range(days):
            day = START + timedelta(days=i)
            odo, gps = _day_values(name, rng, i)
            lost = affected and i in OUTAGE
            if lost:
                gps = 0.0
            gps = round(max(0.0, gps), 1)
            late = name == "honest_late" and rng.random() < 0.25
            total = round(total + odo, 1)
            since_fill += odo
            readings.append(
                SimpleNamespace(recorded_at=datetime.combine(day, time(22)), reading_km=total, source="manual")
            )
            if gps > 0:
                trips.append(
                    SimpleNamespace(
                        started_at=datetime.combine(day, time(8)),
                        ended_at=datetime.combine(day, time(9)),
                        distance_km=gps,
                        source=source,
                        arrives=i + 1 if late else i,
                    )
                )
            if heartbeat and not lost:
                seen.append(day)
            if name in ("honest_dropouts", "theft_energy") and i % 4 == 3:
                if events:
                    factor = 1.5 if name == "theft_energy" and i >= 14 else rng.uniform(0.95, 1.05)
                    quantity = round(since_fill / 18 * factor, 2)
                else:
                    quantity = 30.0
                events.append(
                    SimpleNamespace(
                        id=len(events) + 1,
                        occurred_at=datetime.combine(day, time(22, 30)),
                        energy_type="petrol",
                        is_full=True,
                        measure_point=None,
                        quantity=quantity,
                        unit="litre",
                        odometer_km=total,
                    )
                )
                since_fill = 0.0
        vehicle = SimpleNamespace(
            id=index,
            registration=name,
            odometer_max_km=None,
            capacity_qty=None,
            energy_type="petrol",
            baseline_efficiency=18,
            efficiency_unit="km/l",
        )
        fleet.append(
            SimpleNamespace(
                id=index,
                name=name,
                role=role,
                first_leak=leak,
                readings=readings,
                trips=trips,
                seen=seen,
                events=events,
                vehicle=vehicle,
            )
        )
    return fleet


def _windows(car, settings, latest, readings):
    if not car.events:
        return [], []
    events = [e for e in car.events if e.occurred_at.date() <= latest]
    windows, results, _ = build_energy(events, [], readings, [], car.vehicle, settings, latest)
    wrapped = []
    for w in windows:
        values = {k: v for k, v in w.items() if k not in ("index", "netted_with_index")}
        linked = w["netted_with_index"]
        wrapped.append(
            SimpleNamespace(id=w["index"] + 1, netted_with_id=None if linked is None else linked + 1, **values)
        )
    when = {e.id: e.occurred_at for e in events}
    outcomes = [
        SimpleNamespace(
            energy_event_id=r["energy_event_id"],
            occurred_at=when[r["energy_event_id"]],
            held=r["held"],
            no_distance=r["no_distance"],
            quantity_used=r["quantity_used"],
            unit=r["unit"],
            reviewed=r["reviewed"],
            window_id=None if r["window_index"] is None else r["window_index"] + 1,
            capacity_effective_qty=r["capacity_effective_qty"],
        )
        for r in results
    ]
    return wrapped, outcomes


def run_fleet(fleet, settings, as_of=None, arrival_limit=None, now=None, ratios=None, days=DAYS):
    now = now or datetime.combine(START + timedelta(days=days), time(12))
    as_of = days - 1 if as_of is None else as_of
    arrival_limit = days if arrival_limit is None else arrival_limit
    latest = START + timedelta(days=as_of)
    ratios = ratios or {}
    built = {}
    all_rows = []
    for car in fleet:
        readings = [r for r in car.readings if r.recorded_at.date() <= latest]
        trips = [t for t in car.trips if t.arrives <= arrival_limit and t.started_at.date() <= latest]
        seen = [SimpleNamespace(seen_on=d) for d in car.seen if d <= latest]
        days, intervals = build_days(
            readings, trips, SOURCES, seen, [], car.vehicle, settings, (None, latest), steady_ratio=ratios.get(car.name)
        )
        proposal = propose_ratio(
            build_days(readings, trips, SOURCES, seen, [], car.vehicle, settings, (None, latest))[0]
            if car.name in ratios
            else days,
            settings,
            latest,
        )
        if car.name in ratios:
            proposal = {**proposal, "status": "confirmed", "confirmed_ratio": ratios[car.name]}
        else:
            proposal = {**proposal, "confirmed_ratio": None}
        _mark_settling(days, intervals, settings, now)
        rows = [
            SimpleNamespace(vehicle_id=car.id, interval_id=d["interval_index"], fleet_hold=None, **d)
            for d in days
        ]
        all_rows += rows
        built[car.name] = (car, rows, intervals, proposal, readings, bool(seen))
    notices, holds = build_fleet(all_rows, settings, latest)
    for row in all_rows:
        row.fleet_hold = holds.get((row.vehicle_id, row.day))
    notice_open = any(n["kind"] == "notice" and n["day"] == latest for n in notices)
    checks = held_checks(notices)
    output = {"notices": [n for n in notices if n["kind"] == "notice"], "cars": {}}
    for name, (car, rows, intervals, proposal, readings, heartbeat) in built.items():
        windows, results = _windows(car, settings, latest, readings)
        episodes, _ = _episodes_for(
            car.vehicle,
            (rows, [SimpleNamespace(**i) for i in intervals], windows, results, heartbeat, proposal),
            settings,
            latest,
            notice_open,
            checks,
        )
        output["cars"][name] = {"episodes": episodes, "proposal": proposal}
    return output


def _live(episodes, kinds):
    return [e for e in episodes if e["kind"] in kinds and not e["suppressed_by_notice"]]


def _first_flag_days(episodes, kinds, car):
    live = _live(episodes, kinds)
    if not live:
        return None
    first = min(e["first_as_of"] for e in live)
    return (first - (START + timedelta(days=car["first_leak"]))).days


def _measure(result, fleet_by_name, kinds):
    planted = {}
    for name in PLANTED:
        episodes = result["cars"][name]["episodes"]
        live = _live(episodes, kinds)
        days = _first_flag_days(episodes, kinds, {"first_leak": LEAK_DAY[name]})
        before = sum(1 for e in live if (e["first_as_of"] - START).days < LEAK_DAY[name])
        planted[name] = {"detected": 1 if live else 0, "days_to_flag": days, "flags_before_leak": before}
    honest = {name: len(_live(result["cars"][name]["episodes"], kinds)) for name in HONEST}
    ratio = {name: len(_live(result["cars"][name]["episodes"], kinds)) for name in RATIO}
    held = sum(
        1
        for car in result["cars"].values()
        for e in car["episodes"]
        if e["kind"] in kinds and e["suppressed_by_notice"]
    )
    return {"planted": planted, "honest": honest, "ratio": ratio, "held": held}


def _flag_day(episode):
    if episode["kind"] in WATCH_KINDS:
        return episode["promoted_on"]
    return episode["first_as_of"]


def _tier_measure(result, kinds):
    planted = {}
    for name in PLANTED:
        live = _live(result["cars"][name]["episodes"], kinds)
        leak = START + timedelta(days=LEAK_DAY[name])
        flags = [e for e in live if e["tier"] == "flag"]
        flag_days = [_flag_day(e) for e in flags]
        watched = [e for e in live if e["kind"] in WATCH_KINDS]
        planted[name] = {
            "span": max((e["facts"]["calendar_days"] for e in watched), default=0),
            "judged": max((e["facts"]["watch_days"] for e in watched), default=0),
            "flag": 1 if flags else 0,
            "any": 1 if live else 0,
            "days_watch": (min(e["first_as_of"] for e in live) - leak).days if live else None,
            "days_flag": (min(flag_days) - leak).days if flags else None,
        }
    honest = {}
    for name in HONEST + RATIO:
        live = _live(result["cars"][name]["episodes"], kinds)
        honest[name] = {
            "flags": sum(1 for e in live if e["tier"] == "flag"),
            "watch": sum(1 for e in live if e["tier"] == "watch"),
        }
    return {"planted": planted, "honest": honest}


def _tier_add(total, measured, seed):
    for name, item in measured["planted"].items():
        slot = total["planted"][name]
        slot["flag"] += item["flag"]
        slot["any"] += item["any"]
        slot["span"] = max(slot["span"], item["span"])
        slot["judged"] = max(slot["judged"], item["judged"])
        if item["flag"]:
            slot["flag_seeds"].append(seed)
        if item["any"]:
            slot["any_seeds"].append(seed)
        if item["days_watch"] is not None:
            slot["days_watch"].append(item["days_watch"])
        if item["days_flag"] is not None:
            slot["days_flag"].append(item["days_flag"])
    for name, item in measured["honest"].items():
        slot = total["honest"][name]
        slot["flags"] += item["flags"]
        slot["watch"] += item["watch"]
        slot["cars_flagged"] += 1 if item["flags"] else 0


def _tier_empty():
    return {
        "planted": {
            name: {"span": 0, "judged": 0, "flag": 0, "any": 0, "flag_seeds": [], "any_seeds": [], "days_watch": [], "days_flag": []}
            for name in PLANTED
        },
        "honest": {name: {"flags": 0, "watch": 0, "cars_flagged": 0} for name in HONEST + RATIO},
    }


def _mean(values):
    return round(sum(values) / len(values), 2) if values else None


def _tier_finish(total, seeds, days=DAYS):
    planted = {}
    for name, slot in total["planted"].items():
        planted[name] = {
            "max_span": slot["span"],
            "max_judged": slot["judged"],
            "flag": slot["flag"],
            "any": slot["any"],
            "flag_seeds": list(slot["flag_seeds"]),
            "any_seeds": list(slot["any_seeds"]),
            "mean_days_watch": _mean(slot["days_watch"]),
            "mean_days_flag": _mean(slot["days_flag"]),
        }
    honest = {name: dict(slot) for name, slot in total["honest"].items()}
    car_weeks = len(HONEST) * (days // 7) * len(seeds)
    plain = {n: honest[n] for n in HONEST}
    flags = sum(v["flags"] for v in plain.values())
    watch = sum(v["watch"] for v in plain.values())
    all_days_watch = [d for slot in total["planted"].values() for d in slot["days_watch"]]
    all_days_flag = [d for slot in total["planted"].values() for d in slot["days_flag"]]
    return {
        "planted": planted,
        "detected_flag": sum(p["flag"] for p in planted.values()),
        "detected_any": sum(p["any"] for p in planted.values()),
        "possible": len(PLANTED) * len(seeds),
        "mean_days_watch": _mean(all_days_watch),
        "mean_days_flag": _mean(all_days_flag),
        "honest": honest,
        "honest_flags": flags,
        "honest_watch": watch,
        "honest_flags_per_car_week": round(flags / car_weeks, 4),
        "honest_watch_per_car_week": round(watch / car_weeks, 4),
        "honest_cars_flagged": sum(v["cars_flagged"] for v in plain.values()),
        "honest_car_seeds": len(HONEST) * len(seeds),
        "honest_car_weeks": car_weeks,
    }


def _empty_total():
    return {
        "planted": {name: {"detected": 0, "days": [], "flags_before_leak": 0} for name in PLANTED},
        "honest": {name: 0 for name in HONEST},
        "ratio": {name: 0 for name in RATIO},
        "held": 0,
    }


def _add(total, measured):
    for name, item in measured["planted"].items():
        slot = total["planted"][name]
        slot["detected"] += item["detected"]
        slot["flags_before_leak"] += item["flags_before_leak"]
        if item["days_to_flag"] is not None:
            slot["days"].append(item["days_to_flag"])
    for name, value in measured["honest"].items():
        total["honest"][name] += value
    for name, value in measured["ratio"].items():
        total["ratio"][name] += value
    total["held"] += measured["held"]


def _finish(total, seeds):
    planted = {}
    detected_all = 0
    days_all = []
    for name, slot in total["planted"].items():
        days = slot["days"]
        planted[name] = {
            "detected": slot["detected"],
            "mean_days_to_flag": round(sum(days) / len(days), 2) if days else None,
            "flags_before_leak": slot["flags_before_leak"],
        }
        detected_all += slot["detected"]
        days_all += days
    honest_flags = sum(total["honest"].values())
    car_weeks = len(HONEST) * WEEKS * len(seeds)
    return {
        "planted": planted,
        "planted_detected": detected_all,
        "planted_possible": len(PLANTED) * len(seeds),
        "mean_days_to_flag": round(sum(days_all) / len(days_all), 2) if days_all else None,
        "honest_flags": honest_flags,
        "honest_car_weeks": car_weeks,
        "honest_flags_per_car_week": round(honest_flags / car_weeks, 4),
        "honest_by_car": dict(total["honest"]),
        "ratio_flags_before": dict(total["ratio"]),
        "held_flags": total["held"],
    }


REPLAY_CARS = ("honest_late", "honest_7pct", "honest_12pct", "drip", "two_in_three")


def replay(seed, settings, kindsets):
    fleet = [car for car in make_fleet(seed) if car.name in REPLAY_CARS]
    state = {name: {"shown": [], "withdrawn": 0, "current": []} for name in kindsets}
    close = settings.episode_close_days
    for step in range(REPLAY_FROM, DAYS):
        now = datetime.combine(START + timedelta(days=step), time(20))
        result = run_fleet(fleet, settings, as_of=step, arrival_limit=step, now=now)
        episodes = result["cars"]["honest_late"]["episodes"]
        for name, kinds in kindsets.items():
            mine = state[name]
            current = _live(episodes, kinds)
            mine["current"] = current
            for flag in mine["shown"]:
                if flag["withdrawn"]:
                    continue
                if not any(
                    e["kind"] == flag["kind"]
                    and _overlaps(e["first_as_of"], e["last_as_of"], flag["first"], flag["last"], close)
                    for e in current
                ):
                    flag["withdrawn"] = True
                    mine["withdrawn"] += 1
            for e in current:
                match = next(
                    (
                        f
                        for f in mine["shown"]
                        if not f["withdrawn"]
                        and f["kind"] == e["kind"]
                        and _overlaps(e["first_as_of"], e["last_as_of"], f["first"], f["last"], close)
                    ),
                    None,
                )
                if match is None:
                    mine["shown"].append(
                        {"kind": e["kind"], "first": e["first_as_of"], "last": e["last_as_of"], "withdrawn": False}
                    )
                else:
                    match["first"] = min(match["first"], e["first_as_of"])
                    match["last"] = max(match["last"], e["last_as_of"])
    return {name: (len(m["shown"]), m["withdrawn"], len(m["current"])) for name, m in state.items()}


def score(seeds=SEEDS):
    base = Settings()
    totals = {label: _empty_total() for label, _, _ in SCORED}
    steady = {
        name: {"offered": 0, "before": {k: 0 for k in RULESETS}, "after": {k: 0 for k in RULESETS}}
        for name in RATIO
    }
    drip = {
        "offered": 0,
        "statuses": {},
        "before": {k: 0 for k in RULESETS},
        "after": {k: 0 for k in RULESETS},
    }
    outage = {"notices": 0, "held_flags_on_outage_gap": 0, "flagged_not_held": 0}
    energy = {"theft_energy_gap": 0, "honest_energy_gap": 0}
    cover = {"held_with_sentence": 0, "held": 0, "other_held_with_sentence": 0, "other_held_flags": 0}
    cause = {"flags": 0, "with_sentence": 0}
    lapse = {
        name: {stage: {"flags": 0, "watch": 0} for stage in ("before", "applying", "after")} for name in RATIO
    }
    lapse_states = {}
    tiered = {label: _tier_empty() for label in TIERED}
    paused = {label: _tier_empty() for label, _, _ in PAUSE_SETS}
    for seed in seeds:
        fleet = make_fleet(seed)
        by_name = {c.name: c for c in fleet}
        runs = {}
        for persistence in (2, 3, 4):
            runs[persistence] = run_fleet(fleet, replace(base, persistence_days=persistence))
        for label, ruleset, persistence in SCORED:
            _add(totals[label], _measure(runs[persistence], by_name, RULESETS[ruleset]))
        main = runs[3]
        for label, value, days in PAUSE_SETS:
            horizon_fleet = fleet if days == DAYS else make_fleet(seed, days)
            if label in CALENDAR_LABELS:
                with calendar_clock():
                    found = run_fleet(horizon_fleet, replace(base, episode_pause=value, min_used_days=1), days=days)
            else:
                found = run_fleet(horizon_fleet, replace(base, episode_pause=value), days=days)
            _tier_add(paused[label], _tier_measure(found, RULESETS["S1"]), seed)
        for label, ruleset in TIERED.items():
            _tier_add(tiered[label], _tier_measure(main, RULESETS[ruleset]), seed)
        outage["notices"] += len(main["notices"])
        gap_episodes = main["cars"]["outage_gap"]["episodes"]
        outage["held_flags_on_outage_gap"] += sum(1 for e in gap_episodes if e["suppressed_by_notice"])
        outage["flagged_not_held"] += 1 if _live(gap_episodes, RULESETS["S0"]) else 0
        seed_held = False
        seed_sentence = False
        for name, item in main["cars"].items():
            for e in item["episodes"]:
                if not e["suppressed_by_notice"] or e["kind"] not in ("distance_persistent", "distance_cumulative"):
                    continue
                sentence = "odometer showed at least" in flag_text(e["code"], e["facts"])
                if name == "outage_cover":
                    seed_held = True
                    seed_sentence = seed_sentence or sentence
                else:
                    cover["other_held_flags"] += 1
                    cover["other_held_with_sentence"] += 1 if sentence else 0
        cover["held"] += 1 if seed_held else 0
        cover["held_with_sentence"] += 1 if seed_sentence else 0
        energy["theft_energy_gap"] += 1 if any(e["kind"] == "energy_gap" for e in main["cars"]["theft_energy"]["episodes"]) else 0
        energy["honest_energy_gap"] += sum(1 for e in main["cars"]["honest_dropouts"]["episodes"] if e["kind"] == "energy_gap")
        for episode in main["cars"]["no_heartbeat_short"]["episodes"]:
            if episode["kind"] in RULESETS["S1"] and not episode["suppressed_by_notice"]:
                cause["flags"] += 1
                if CAUSE_UNKNOWN_TEXT.strip() in flag_text(episode["code"], episode["facts"]):
                    cause["with_sentence"] += 1
        ratios = {}
        for name in RATIO:
            proposal = main["cars"][name]["proposal"]
            if proposal["status"] == "proposed":
                ratios[name] = proposal["proposed_ratio"]
                steady[name]["offered"] += 1
        status = main["cars"]["drip"]["proposal"]["status"]
        drip["offered"] += 1 if status == "proposed" else 0
        drip["statuses"][status] = drip["statuses"].get(status, 0) + 1
        after = run_fleet(fleet, base, ratios={**ratios, "drip": DRIP_RATIO})
        confirmed_at = datetime.combine(START + timedelta(days=DAYS), time(12))
        lapsed_now = confirmed_at + timedelta(days=int(base.ratio_review_days + base.ratio_grace_days))
        lapse_state, lapse_applying, _ = review_state("confirmed", confirmed_at, None, base, lapsed_now)
        lapse_states[lapse_state] = lapse_states.get(lapse_state, 0) + 1
        lapsed = run_fleet(fleet, base, ratios=ratios if lapse_applying else {}, now=lapsed_now)
        for name in RATIO:
            for stage, found in (("before", main), ("applying", after), ("after", lapsed)):
                live = _live(found["cars"][name]["episodes"], RULESETS["S1"])
                lapse[name][stage]["flags"] += sum(1 for e in live if e["tier"] == "flag")
                lapse[name][stage]["watch"] += sum(1 for e in live if e["tier"] == "watch")
        for key, kinds in RULESETS.items():
            for name in RATIO:
                steady[name]["before"][key] += len(_live(main["cars"][name]["episodes"], kinds))
                steady[name]["after"][key] += len(_live(after["cars"][name]["episodes"], kinds))
            drip["before"][key] += 1 if _live(main["cars"]["drip"]["episodes"], kinds) else 0
            drip["after"][key] += 1 if _live(after["cars"]["drip"]["episodes"], kinds) else 0
    rulesets = {label: _finish(totals[label], seeds) for label, _, _ in SCORED}
    late = {}
    for persistence in (2, 3, 4):
        for settling in (0, 1):
            tallies = {}
            wanted = {label: RULESETS[ruleset] for label, ruleset, p in SCORED if p == persistence}
            for seed in seeds:
                found = replay(
                    seed, replace(base, persistence_days=persistence, settling_days=settling), wanted
                )
                for label, (shown, withdrawn, standing) in found.items():
                    slot = tallies.setdefault(label, {"shown": 0, "withdrawn": 0, "standing_at_end": 0})
                    slot["shown"] += shown
                    slot["withdrawn"] += withdrawn
                    slot["standing_at_end"] += standing
            for label, slot in tallies.items():
                late[f"{label} settling {settling}"] = slot
    return {
        "seeds": list(seeds),
        "settings": {f.name: getattr(base, f.name) for f in fields(base)},
        "days": DAYS,
        "rulesets": rulesets,
        "tiered": {label: _tier_finish(tiered[label], seeds) for label in TIERED},
        "paused": {label: _tier_finish(paused[label], seeds, days) for label, _, days in PAUSE_SETS},
        "late_data": late,
        "steady_ratio": steady,
        "drip_with_ratio": drip,
        "ratio_lapse": {"cars": lapse, "states": lapse_states},
        "outage": outage,
        "outage_cover": cover,
        "energy": energy,
        "cause_unknown": cause,
    }


def beats(a, b):
    rate_a, rate_b = a["honest_flags_per_car_week"], b["honest_flags_per_car_week"]
    if a["planted_detected"] < b["planted_detected"] or rate_a > rate_b:
        return False
    if a["planted_detected"] > b["planted_detected"] or rate_a < rate_b:
        return True
    return (a["mean_days_to_flag"] or 1e9) < (b["mean_days_to_flag"] or 1e9)


def _line(label, r):
    days = "none" if r["mean_days_to_flag"] is None else r["mean_days_to_flag"]
    return (
        f"| {label} | {r['planted_detected']} of {r['planted_possible']} | {days} | "
        f"{r['honest_flags']} | {r['honest_flags_per_car_week']} | {r['held_flags']} |"
    )


def _compare(name, a_label, b_label, rs):
    a, b = rs[a_label], rs[b_label]
    verdict = "beat" if beats(a, b) else "did not beat"
    return (
        f"{name} {verdict} {b_label}. It detected {a['planted_detected']} of {a['planted_possible']} planted "
        f"car-seeds against {b['planted_detected']}, with mean days to first flag "
        f"{a['mean_days_to_flag']} against {b['mean_days_to_flag']}, and raised {a['honest_flags']} flags on "
        f"honest cars against {b['honest_flags']} ({a['honest_flags_per_car_week']} against "
        f"{b['honest_flags_per_car_week']} per honest car-week)."
    )


REPEATING_DECISION = (
    "## distance_repeating removed",
    "",
    "The removal criterion was written before this run (ARCHITECTURE 6.17 and test I1-11): remove the rule if the "
    "S2 rule set with tiers (T plus distance_repeating) detects no planted car-seed that T does not and has no fewer "
    "honest flags and honest watch rows. S2 with tiers was scored once on the same 20 seeds and the same settings, "
    "on 2026-12-14, before the rule was taken out and before the outage_cover car was added to the fleet (11 cars "
    "then). Measured: planted car-seeds as flag 80 of 120 for both; as watch "
    "or flag 120 of 120 for both, and the set of car-seeds was the same in every car; mean days to first watch 1.65 "
    "for both; mean days to first flag 2.0 for both; honest cars: 3 flags and 43 watch rows for both; "
    "honest_7pct: 0 flags and 40 watch rows for both; honest_12pct: 56 flags for both and 54 watch rows for S2 against "
    "40 for T. Untiered, S2 raised the same 46 honest-car flags as S1. The criterion was met, so the rule, its kind, "
    "its wording, its settings repeat_window_days, repeat_share and repeat_min_gap_days, their ranges and checks, "
    "and its tests were removed, and the S2 rule set is no longer in the runner. The figures in this section are "
    "fixed text from that one run and are not regenerated. The two_in_three car, which the rule was written for, "
    "stays in the fleet: distance_cumulative still raises a watch row on it in every seed (table above).",
    "",
)


def _tier_lines(result):
    ts = result["tiered"]
    t = ts["T (S1 with tiers)"]
    s0 = ts["S0"]
    s1 = result["rulesets"]["S1"]
    seeds = result["seeds"]
    lines = [
        "## Watch tier (EC-036)",
        "",
        "Rule set T is S1 with tiers: a cumulative episode is a watch row and becomes a flag when it spans "
        f"watch_promote_days ({int(result['settings']['watch_promote_days'])}) "
        + ("judged" if result["settings"]["episode_pause"] else "calendar")
        + " days (doubled while a steady-ratio "
        "proposal is open) or when its excess grew. The defaults were set in the design before this run and were not "
        "changed after it, except episode_pause, whose default is decided by the rule in the next section. The steady-ratio proposal is the one computed at the last day of each fleet, and it is "
        "applied to the whole episode, which is a simplification. Held flags are not counted.",
        "",
        "| Rule set | Planted car-seeds as flag | Planted car-seeds as watch or flag | Mean days to first watch | "
        "Mean days to first flag | Honest-car flags | Honest-car watch rows | Honest car-seeds with a flag |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for label, r in ts.items():
        lines.append(
            f"| {label} | {r['detected_flag']} of {r['possible']} | {r['detected_any']} of {r['possible']} | "
            f"{'none' if r['mean_days_watch'] is None else r['mean_days_watch']} | "
            f"{'none' if r['mean_days_flag'] is None else r['mean_days_flag']} | {r['honest_flags']} "
            f"({r['honest_flags_per_car_week']} per car-week) | {r['honest_watch']} "
            f"({r['honest_watch_per_car_week']} per car-week) | {r['honest_cars_flagged']} of {r['honest_car_seeds']} |"
        )
    lines += [
        "",
        "Honest cars are honest_dropouts, honest_late and paid_control. Planted cars for T, flagged out of "
        f"{len(seeds)} seeds, with the longest cumulative episode seen in days:",
        "",
        "| Car | As flag | As watch or flag | Mean days to first watch | Mean days to first flag | "
        "Longest watch episode, judged / calendar days |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for name in PLANTED:
        p = t["planted"][name]
        lines.append(
            f"| {name} | {p['flag']} | {p['any']} | {'none' if p['mean_days_watch'] is None else p['mean_days_watch']} | "
            f"{'none' if p['mean_days_flag'] is None else p['mean_days_flag']} | {p['max_judged']} / {p['max_span']} |"
        )
    lines += ["", "Steady-ratio cars under T before any confirmation, summed over seeds:", ""]
    lines += ["| Car | Flags | Watch rows |", "| --- | --- | --- |"]
    for name in RATIO:
        lines.append(f"| {name} | {t['honest'][name]['flags']} | {t['honest'][name]['watch']} |")
    fewer = t["honest_flags"] < s1["honest_flags"]
    drip = t["planted"]["drip"]
    two = t["planted"]["two_in_three"]
    lines += [
        "",
        f"Honest-car flags from the cumulative rule, re-scored: S1 raised {s1['honest_flags']} flags on honest cars "
        f"(S0 raised {s0['honest_flags']}). T raised {t['honest_flags']} flags and {t['honest_watch']} watch rows on "
        f"the same cars. T has {'fewer' if fewer else 'no fewer'} honest-car flags than S1.",
        f"The drip car was a watch row in {drip['any']} of {len(seeds)} seeds and a flag in {drip['flag']}; "
        f"S1 flagged it in {result['rulesets']['S1']['planted']['drip']['detected']} of {len(seeds)} "
        f"(mean {result['rulesets']['S1']['planted']['drip']['mean_days_to_flag']} days). "
        f"The two_in_three car was a watch row in {two['any']} and a flag in {two['flag']}. "
        + (
            "T therefore flags the drip later than S1 did, or not at all inside the 42 days."
            if drip["flag"] < result["rulesets"]["S1"]["planted"]["drip"]["detected"]
            else "T flags the drip no later than S1 did."
        )
        + f" The longest cumulative episode on the drip car was {drip['max_judged']} judged days "
        f"({drip['max_span']} calendar days) against a promotion threshold of "
        f"{int(result['settings']['watch_promote_days'])}.",
        "",
    ]
    lines += list(REPEATING_DECISION)
    return lines


def _pause_row(label, r):
    return (
        f"| {label} | {r['detected_flag']} of {r['possible']} | {r['detected_any']} of {r['possible']} | "
        f"{r['honest_flags']} | {r['honest_watch']} | {r['honest_cars_flagged']} of {r['honest_car_seeds']} |"
    )


def _promotion_sentence(name, p, seeds):
    if p["flag"] == 0:
        return (
            f"{name} was not promoted to a flag in any of {len(seeds)} seeds "
            f"(watch row in {p['any']}; longest episode {p['max_judged']} judged days, {p['max_span']} calendar days)."
        )
    return (
        f"{name} was promoted to a flag in {p['flag']} of {len(seeds)} seeds, on average "
        f"{p['mean_days_flag']} days after its first leak day (longest episode {p['max_judged']} judged days, "
        f"{p['max_span']} calendar days)."
    )


def _gained(t0, t1):
    gained = [
        f"{name} ({t0['honest'][name]['flags']} to {t1['honest'][name]['flags']})"
        for name in HONEST
        if t1["honest"][name]["flags"] > t0["honest"][name]["flags"]
    ]
    return ", ".join(gained) if gained else "none"


def frozen_matches(row):
    return all(row[key] == value for key, value in FROZEN.items())


def _frozen_lines(result):
    ps = result["paused"]
    cal, t0 = ps[CAL], ps["T0"]
    possible = cal["possible"]
    found = {"detected_flag": cal["detected_flag"], "honest_flags": cal["honest_flags"], "honest_watch": cal["honest_watch"]}
    if frozen_matches(cal):
        reproduce = (
            f"T-cal reproduces the numbers recorded before 2026-12-31: {FROZEN['detected_flag']} of {possible} planted "
            f"car-seeds as a flag, {FROZEN['honest_flags']} honest-car flags and {FROZEN['honest_watch']} honest watch rows."
        )
    else:
        differences = ", ".join(
            f"{name.replace('_', ' ')} {found[name]} against {FROZEN[name]}" for name in FROZEN if found[name] != FROZEN[name]
        )
        reproduce = (
            "T-cal is not an exact reproduction of the numbers recorded before 2026-12-31 (80 of "
            f"{possible} planted car-seeds as a flag, 3 honest-car flags, 43 honest watch rows). Differences: "
            f"{differences}. It was not adjusted to match; the harness patch replaces only the clock function, "
            "and other changes since that date (the settings added since, for example used_day_cap_days, and the rule "
            "that withholds the cumulative rule below min_used_days, which is set to 1 here) may account for the difference."
        )

    def word(a, b, more, less):
        return more if a > b else less if a < b else "the same number"

    return [
        "T-cal is the calendar clock as it was before EC-108, frozen in the test harness only (no application code and no "
        "setting): for its runs `judged_clock` is replaced by the calendar ordinal, min_used_days is 1 so no car is "
        "withheld as too few to judge, episode_pause is 0, and every other setting and all 20 seeds are the same.",
        "",
        reproduce,
        "",
        f"The used-day clock (T0) against T-cal, measured on this synthetic fleet only: T0 detects {t0['detected_flag']} of "
        f"{possible} planted car-seeds as a flag against {cal['detected_flag']} for T-cal "
        f"({word(t0['detected_flag'], cal['detected_flag'], 'more', 'fewer')}), raises {t0['honest_flags']} honest-car flags against "
        f"{cal['honest_flags']} ({word(t0['honest_flags'], cal['honest_flags'], 'more', 'fewer')}) and {t0['honest_watch']} honest "
        f"watch rows against {cal['honest_watch']} ({word(t0['honest_watch'], cal['honest_watch'], 'more', 'fewer')}). "
        "The decision rule for the episode_pause default is unchanged and compares T1 with T0.",
        "",
    ]


def default_pause(result):
    paused = result["paused"]
    return 1 if paused["T1"]["honest_flags"] < paused["T0"]["honest_flags"] else 0


def _pause_lines(result):
    ps = result["paused"]
    seeds = result["seeds"]
    t0, t1 = ps["T0"], ps["T1"]
    lines = [
        "## Episodes across days that cannot be judged (EC-041)",
        "",
        "Rule set T0 is T with episode_pause 0 (used-day clock since 2026-12-31, EC-108; it was the calendar clock when this "
        "comparison was first written); T1 is T with episode_pause 1 "
        "(judged-day clock: held, settling, no-data and problem days do not age windows, close episodes or count "
        "toward promotion). Both are S1 with tiers on the same 20 seeds and the same 42-day fleet. Nothing else was "
        "changed. The decision rule was written before this run (ARCHITECTURE 13, K1 test 11): T1 is the default only "
        "if flags on honest_dropouts, honest_late and paid_control are fewer than T0's; if T1 has as many or more, the default "
        "stays 0 (changed from \"do not exceed\" on 2026-12-31: the two clocks now differ little, a tie is no evidence to switch).",
        "",
        "| Rule set | Planted car-seeds as flag | Planted car-seeds as watch or flag | Honest-car flags | "
        "Honest-car watch rows | Honest car-seeds with a flag |",
        "| --- | --- | --- | --- | --- | --- |",
        _pause_row("T0 (episode_pause 0)", t0),
        _pause_row("T1 (episode_pause 1)", t1),
        _pause_row(CAL if frozen_matches(ps[CAL]) else CAL + ", not an exact reproduction", ps[CAL]),
        "",
        *_frozen_lines(result),
        "Planted cars, flagged out of " + str(len(seeds)) + " seeds, with the mean days from the first leak day to "
        "the first flag and the longest cumulative episode in judged and calendar days:",
        "",
        "| Car | T0 as flag | T0 mean days to flag | T0 longest episode (judged / calendar) | T1 as flag | "
        "T1 mean days to flag | T1 longest episode (judged / calendar) |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name in PLANTED:
        a, b = t0["planted"][name], t1["planted"][name]
        lines.append(
            f"| {name} | {a['flag']} | {'none' if a['mean_days_flag'] is None else a['mean_days_flag']} | "
            f"{a['max_judged']} / {a['max_span']} | {b['flag']} | "
            f"{'none' if b['mean_days_flag'] is None else b['mean_days_flag']} | {b['max_judged']} / {b['max_span']} |"
        )
    lines += [
        "",
        "Honest cars by car, summed over seeds (flags / watch rows):",
        "",
        "| Car | T0 | T1 |",
        "| --- | --- | --- |",
    ]
    for name in HONEST + RATIO:
        a, b = t0["honest"][name], t1["honest"][name]
        lines.append(f"| {name} | {a['flags']} / {a['watch']} | {b['flags']} / {b['watch']} |")
    lines += [
        "",
        "honest_7pct and honest_12pct are the two steady-ratio cars, reported separately from the honest-car total "
        "because they have a steady GPS shortfall that the owner can confirm as a ratio.",
        "",
        "Promotion, in words. For T1: "
        + _promotion_sentence("The drip car", t1["planted"]["drip"], seeds)
        + " "
        + _promotion_sentence("The two_in_three car", t1["planted"]["two_in_three"], seeds)
        + " For T0: "
        + _promotion_sentence("The drip car", t0["planted"]["drip"], seeds)
        + " "
        + _promotion_sentence("The two_in_three car", t0["planted"]["two_in_three"], seeds),
        "",
    ]
    if default_pause(result) == 1:
        lines.append(
            f"Decision. T1 raised {t1['honest_flags']} flags on the honest cars against {t0['honest_flags']} for T0, "
            "which is fewer than T0, so the default of episode_pause is 1."
        )
    else:
        lines.append(
            f"Decision. T1 raised {t1['honest_flags']} flags on the honest cars against {t0['honest_flags']} for T0, "
            "which is not fewer than T0, so the default of episode_pause stays 0. "
            f"The honest cars that gained flags under T1: {_gained(t0, t1)}. Nothing else was tuned. "
            "T1 stays available as the setting episode_pause 1."
        )
    h0, h1 = ps["T0 63 days"], ps["T1 63 days"]
    lines += [
        "",
        f"Horizon sensitivity, {HORIZON} days. This is a sensitivity, not a tuned result and not the basis of the "
        f"default. The planted patterns and the outage on days 20 to 22 are unchanged; only the fleet runs {HORIZON} days "
        f"({len(HONEST) * (HORIZON // 7) * len(seeds)} honest car-weeks).",
        "",
        "| Rule set | Planted car-seeds as flag | Planted car-seeds as watch or flag | Honest-car flags | "
        "Honest-car watch rows | Honest car-seeds with a flag |",
        "| --- | --- | --- | --- | --- | --- |",
        _pause_row("T0, 63 days", h0),
        _pause_row("T1, 63 days", h1),
        _pause_row(CAL63 + ("" if frozen_matches(ps[CAL]) else ", not an exact reproduction"), ps[CAL63]),
        "",
        "| Car | T0 as flag | T0 mean days to flag | T1 as flag | T1 mean days to flag |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name in PLANTED:
        a, b = h0["planted"][name], h1["planted"][name]
        lines.append(
            f"| {name} | {a['flag']} | {'none' if a['mean_days_flag'] is None else a['mean_days_flag']} | "
            f"{b['flag']} | {'none' if b['mean_days_flag'] is None else b['mean_days_flag']} |"
        )
    lines += [
        "",
        "Honest cars by car in the 63-day fleet, summed over seeds (flags / watch rows):",
        "",
        "| Car | T0, 63 days | T1, 63 days |",
        "| --- | --- | --- |",
    ]
    for name in HONEST + RATIO:
        a, b = h0["honest"][name], h1["honest"][name]
        lines.append(f"| {name} | {a['flags']} / {a['watch']} | {b['flags']} / {b['watch']} |")
    lines += [
        "",
        "In the 63-day fleet: "
        + _promotion_sentence("the drip car under T1", h1["planted"]["drip"], seeds)
        + " "
        + _promotion_sentence("The two_in_three car under T1", h1["planted"]["two_in_three"], seeds),
        "",
    ]
    return lines


def render(result):
    rs = result["rulesets"]
    seeds = result["seeds"]
    lines = [
        "# Results on the synthetic fleet",
        "",
        "Written by `backend/tests/synthetic.py` from one run of `score()`. The numbers below are exactly what "
        "that run measured. Nothing here comes from a real car.",
        "",
        "## Limits, stated first",
        "",
        "- The data are synthetic. The planted patterns are ones we chose and the honest noise is ours. These "
        "numbers show whether each rule does what it was written to do on that data. They do not show how any rule "
        "behaves on real cars, and no default in the product is shown to work by this file.",
        "- Every threshold used is an unverified placeholder (see the settings below).",
        "- Mean days to first flag are taken over the car-seeds each rule set did detect, so two rule sets that "
        "detect different cars are not compared on identical cars.",
        "",
        "## Seeds, fleet and settings",
        "",
        f"Seeds: {', '.join(str(s) for s in seeds)} ({len(seeds)} fleets). Each fleet has {len(CARS)} cars over "
        f"{result['days']} days from 2026-09-01.",
        "",
        "Cars: honest_dropouts (honest, scattered single dropouts, also logs fills), honest_late (honest, more "
        "dropouts, trips for a day arrive a day late on random days), paid_control (honest, paid-only source, "
        "steady 25 percent empty running), honest_7pct and honest_12pct (honest, GPS steadily 7 and 12 percent "
        "below the odometer), drip (8 km a day on 120 km from day 14), two_in_three (25 km leak on two days of every "
        "three from day 14), three_day (30 km on days 30 to 32), theft_energy (30 km a day from day 14 and 50 "
        "percent more fuel than the odometer needs), outage_gap (real 12 percent gap on days 20 to 22 while most "
        "other cars lose GPS), no_heartbeat_short (no tracker heartbeat, GPS at 55 to 65 percent of the odometer "
        "from day 10), outage_cover (honest, about 150 km a day, 3 times that on days 20 to 22, no extra "
        "energy). All cars except outage_gap and paid_control lose all GPS on days 20 to 22 (the fleet outage).",
        "",
        "Settings: " + ", ".join(f"{k} {v}" for k, v in result["settings"].items()) + ".",
        "",
        "Rule sets, all on identical data: S0 is distance_persistent only; S1 is S0 plus distance_cumulative with "
        "no tiers (every cumulative episode counted as a flag, as before the watch tier); T is S1 with tiers "
        "(a cumulative episode is a watch row until promoted); S0 persistence 2 and S0 persistence 4 are S0 with persistence_days changed "
        "(the default is 3). Held flags (suppressed by a fleet notice) are counted in their own column and are not "
        "counted as detections or as false flags.",
        "",
        "A rule set beats another only if it detects at least as many planted car-seeds and has no higher rate of "
        "false flags on honest cars, and is better on at least one of those two; if both tie, it must flag sooner. "
        "Honest cars here are honest_dropouts, honest_late and paid_control (3 cars, 6 weeks, "
        f"{rs['S0']['honest_car_weeks']} car-weeks in all). The two steady-ratio cars are reported separately below.",
        "",
        "## Detection and false flags",
        "",
        "| Rule set | Planted car-seeds flagged | Mean days to first flag | Flags on honest cars | Per honest car-week | Held flags |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for label in rs:
        lines.append(_line(label, rs[label]))
    lines += ["", "Planted cars, flagged out of " + str(len(seeds)) + " seeds (mean days from first leak day to first flag):", ""]
    labels = list(rs)
    lines.append("| Car | " + " | ".join(labels) + " |")
    lines.append("| --- | " + " | ".join("---" for _ in labels) + " |")
    for name in PLANTED:
        cells = []
        for label in labels:
            item = rs[label]["planted"][name]
            days = "none" if item["mean_days_to_flag"] is None else item["mean_days_to_flag"]
            cells.append(f"{item['detected']} ({days})")
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines += ["", "Flags on honest cars by car, summed over seeds:", ""]
    lines.append("| Rule set | " + " | ".join(HONEST) + " |")
    lines.append("| --- | " + " | ".join("---" for _ in HONEST) + " |")
    for label in labels:
        lines.append(f"| {label} | " + " | ".join(str(rs[label]["honest_by_car"][n]) for n in HONEST) + " |")
    lines += [
        "",
        "## Did each rule beat the consecutive-day rule alone",
        "",
        "- " + _compare("distance_cumulative (S1)", "S1", "S0", rs),
        "- Persistence default 3, against 2: "
        + _compare("S0 at 3", "S0", "S0 persistence 2", rs)
        + " Against 4: "
        + _compare("S0 at 3", "S0", "S0 persistence 4", rs),
        "",
    ]
    s0, s1 = rs["S0"], rs["S1"]
    gained = s1["planted_detected"] - s0["planted_detected"]
    newly = [
        n for n in PLANTED if s1["planted"][n]["detected"] > s0["planted"][n]["detected"]
    ]
    extra = s1["honest_flags"] - s0["honest_flags"]
    lines += [
        f"Reading of the numbers. The cumulative rule detected {gained} more planted car-seeds than S0 "
        f"(cars where it detected more: {', '.join(newly) if newly else 'none'}) and raised {extra} more flags on honest cars. "
        f"Whether that trade is worth it is the owner's call; this file does not say the default is right.",
        "",
    ]
    lines += _tier_lines(result)
    lines += _pause_lines(result)
    lines += [
        "## Late data and the settling period",
        "",
        "Replay of the honest_late car (with four other cars in the fleet so the outage notice works), one rebuild "
        "per day from day 10, trips for a day arriving a day late on random days. A flag is shown when it first "
        "appears in a rebuild and withdrawn when a later rebuild no longer supports it. settling_days 0 switches "
        "settling off, 1 is the default.",
        "",
        "| Rule set | Flags shown, settling 0 | Withdrawn after being shown | Shown, settling 1 | Withdrawn after being shown |",
        "| --- | --- | --- | --- | --- |",
    ]
    for label in labels:
        off = result["late_data"][f"{label} settling 0"]
        on = result["late_data"][f"{label} settling 1"]
        lines.append(f"| {label} | {off['shown']} | {off['withdrawn']} | {on['shown']} | {on['withdrawn']} |")
    lines += [
        "",
        "This table covers the late-data car only. It does not measure what settling does to the days to first flag "
        "of a real leak.",
        "",
        "## Steady ratio before and after confirmation",
        "",
        "For each seed the proposal is computed from the car's own days; when it is offered, the proposed ratio is "
        "applied as the owner's confirmation and the fleet is rebuilt. Flags on that car, summed over seeds:",
        "",
        "| Car | Proposal offered | Rule set | Flags before | Flags after |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name, item in result["steady_ratio"].items():
        for key in RULESETS:
            lines.append(
                f"| {name} | {item['offered']} of {len(seeds)} | {key} | {item['before'][key]} | {item['after'][key]} |"
            )
    drip = result["drip_with_ratio"]
    lines += [
        "",
        "A confirmed ratio hides a drip of the same size. The drip car (8 km a day on 120 km, about 6.7 percent) "
        f"had a proposal offered in {drip['offered']} of {len(seeds)} seeds; the proposal statuses were "
        + ", ".join(f"{k} {v}" for k, v in sorted(drip["statuses"].items()))
        + ". To show the hide, the ratio 0.0667 was applied to it directly, as if the "
        "owner had confirmed it. Car-seeds in which the drip car was flagged:",
        "",
        "| Rule set | Before | After applying 0.0667 |",
        "| --- | --- | --- |",
    ]
    for key in RULESETS:
        lines.append(f"| {key} | {drip['before'][key]} of {len(seeds)} | {drip['after'][key]} of {len(seeds)} |")
    lapse = result["ratio_lapse"]
    lines += [
        "",
        "## Ratio lapse (EC-037)",
        "",
        "The ratio cars of the table above, scored with rule set T (S1 with tiers) in three states for each seed in "
        f"which a proposal was offered: before any confirmation, while the confirmed ratio applies, and after `now` "
        f"is moved to the confirmation date plus ratio_review_days ({int(result['settings']['ratio_review_days'])}) "
        f"plus ratio_grace_days ({int(result['settings']['ratio_grace_days'])}), when the ratio no longer applies "
        "and is not passed to the engine. Review state at that date, from the engine: "
        + ", ".join(f"{k} in {v} of {len(seeds)} seeds" for k, v in sorted(lapse["states"].items()))
        + ". Flags and watch rows (live, not held), summed over seeds:",
        "",
        "| Car | Before confirmation (flags / watch rows) | While applying | After the lapse |",
        "| --- | --- | --- | --- |",
    ]
    for name, stages in lapse["cars"].items():
        lines.append(
            f"| {name} | "
            + " | ".join(f"{stages[k]['flags']} / {stages[k]['watch']}" for k in ("before", "applying", "after"))
            + " |"
        )
    lines += [
        "",
        "A lapsed ratio hides nothing: the evidence that the ratio had hidden is judged again by the usual rules. "
        "That is the intended cost of the lapse (an honest steady-ratio car shows its watch rows and flags again until "
        "the owner reviews the ratio), and the table shows its size on this fleet.",
    ]
    out = result["outage"]
    en = result["energy"]
    cause = result["cause_unknown"]
    lines += [
        "",
        "## Fleet outage, energy and cause-unknown wording",
        "",
        f"- Fleet notices on the outage days: {out['notices']} (3 days in each of {len(seeds)} seeds is "
        f"{3 * len(seeds)}). outage_gap, with good GPS and a real gap, was flagged and not held in "
        f"{out['flagged_not_held']} of {len(seeds)} seeds and had {out['held_flags_on_outage_gap']} held flags.",
        f"- energy_gap was raised on theft_energy in {en['theft_energy_gap']} of {len(seeds)} seeds and on honest_dropouts "
        f"{en['honest_energy_gap']} times.",
        f"- outage_cover (honest, odometer 3 times its usual day on the outage days, GPS lost) was held and its held "
        f"flag carried the high-odometer sentence in {result['outage_cover']['held_with_sentence']} of {len(seeds)} "
        f"seeds (held in {result['outage_cover']['held']}). Other cars' held distance flags: "
        f"{result['outage_cover']['other_held_flags']}, of which {result['outage_cover']['other_held_with_sentence']} "
        "carried the sentence. The multiple (held_odo_multiple) is an unverified placeholder; the car is described, "
        "not judged, and stays held.",
        f"- no_heartbeat_short: {cause['flags']} flags in S1, {cause['with_sentence']} carrying the cause-unknown sentence.",
        "",
        "## Peer comparison of paid-only cars (EC-085)",
        "",
        "Not scored. The note beside a paid-only car compares its empty running with the median of the owner's "
        "other paid-only cars. The minimum number of cars (peer_min_cars), the multiple (peer_multiple) and the "
        "window (peer_days) are unverified placeholders with no data behind them; the synthetic fleet has one "
        "paid-only car, so it cannot exercise the note. It is a note, never a flag, and says nothing about cause.",
        "",
        "## A whole source in another distance unit (EC-088)",
        "",
        "Not scored. A source gets a note when the cars on it read about the same fraction of the odometer and "
        "that fraction is close to a known conversion. The factor list holds one entry, 0.6214 (GPS read as miles), "
        "and it is a guess, not a measured value. The four settings unit_days, unit_min_days, unit_min_cars and "
        "unit_band are unverified placeholders with no data behind them. Only a ratio below 1 can be seen; nothing "
        "was converted and no real feed was tested.",
        "",
        "## Full fill assumed, not stated (EC-092)",
        "",
        "Not scored. A window whose opening or closing fill was read as full because the file did not say is "
        "marked less certain, and an energy flag resting only on such windows needs one more window "
        "(assumed_extra_windows, default 1). That default is an unverified placeholder with no data behind it; "
        "it costs a feed that never states the full flag one window of delay before an energy flag, and setting it "
        "to 0 removes the delay.",
        "",
        "## Odometer silence (EC-095)",
        "",
        "Not scored. A car with counted trips or fills and no odometer reading for more than odometer_silent_days "
        "(default 14) is named on the headline and in Checks, and its days and windows stay not judged. The default "
        "is an unverified placeholder with no data behind it; owner question 3 (how often readings are entered) "
        "decides what is normal. A car parked for months after one old trip is listed too; the text gives the date "
        "of its latest activity so the owner can see it.",
        "",
        "## Two devices under one source (EC-098)",
        "",
        "Not scored. A trip refused because it overlaps a stored trip of another device is recorded when at least "
        "device_overlap_share (default 0.5) of its duration is covered, and a car gets one note when "
        "device_overlap_min_trips (default 3) such trips exist for a pair of devices. Both defaults are unverified "
        "placeholders with no data behind them. The note shows the km counted once and the km if both devices were "
        "counted; it never adds them. Only overlaps under one source and one car are seen, and two devices with "
        "no serial are not recognised.",
        "",
        "## A product that is not fuel (EC-096)",
        "",
        "Not built and not scored: the product manager has not confirmed that owner files carry a product name "
        "(owner question 10). The counted and not-counted product lists proposed in the design are unverified and "
        "have no data behind them.",
        "",
        "## Rows rejected one by one (EC-099)",
        "",
        "Not scored. Rows refused one at a time are recorded with their car or plate, quantity, km and date, and an "
        "upload whose open rejected rows reach reject_line_count (default 5) or reject_line_share (default 0.05) of "
        "its rows is named on the headline. Both defaults are unverified placeholders with no data behind them. A "
        "record clears only when a later file carries a row with the same key and it is stored, found a duplicate "
        "or found a conflict; a row fixed under another plate or time stays open.",
        "",
        "## Wall and battery energy in one window (EC-101)",
        "",
        "Not scored. A window with both wall and battery fills is judged in battery terms, and the whole assumed "
        "wall loss is counted as uncertain: the 0.12 in ev_wall_loss is a guess with no data behind it, so no "
        "narrower band is claimed. A window with a mixed point is never used for the car's own efficiency history "
        "and a gap inside the loss is shown as uncertain, not as a flag.",
        "",
        "## A fill far above the car's own fills (EC-105)",
        "",
        "Not scored. With no capacity recorded, a fill at or above fill_far_multiple (default 3.0) times the largest "
        "earlier fill of the same car and energy unit is held out of the energy check once the car has "
        "fill_far_min_fills (default 5) earlier fills that count. Both defaults are unverified placeholders with no "
        "data behind them. The hold raises no flag; the owner keeps the fill as entered or enters the right "
        "quantity, and the largest earlier fill is shown only as a lower bound for the tank size, never recorded.",
        "",
        "## A rarely used car (EC-108) and the display places (EC-107)",
        "",
        "Not scored beyond the comparison above, where episode_pause 0 now means the used-day clock. "
        "used_day_cap_days (21) and min_used_days (3) are unverified placeholders with no data behind them. "
        "The places per unit of engine/figures.py (litre 2, kg 2, kWh 2, km 1, percent 1, multiple 1, currency 2) are "
        "unverified placeholders as well; they change only what is shown, never a flag, a threshold or a total; "
        "engine/figures.py also has kmh 0 for a trip speed.",
        "",
        "## Learning text (EC-114)",
        "",
        "Not scored. The learning text says nothing is held back and, for a car read at a sparse rhythm, how many weeks "
        "remain at that rhythm. learning_rhythm_days (56) is an unverified placeholder with no data behind it; the weeks "
        "to go is one division of counts, shown only, never stored and never read by a rule. Whether weekly-read cars "
        "exist is owner question 3.",
        "",
        "## Less energy than expected (EC-031)",
        "",
        "Not scored. A closed window that used more than energy_low_pct (0.25) less energy than expected, by at least the "
        "unit minimum and by more than its own uncertainty, is shown as low: not a gap, not counted toward a flag, not "
        "used for the car's own efficiency. energy_low_pct is an unverified placeholder with no data behind it; "
        "42 litre against 50 litre is ok and 30 litre against 50 litre is low only because of this one number. "
        "Whether two low windows in a row point to missing fills or to a car better than its baseline is not known "
        "from any data here.",
        "",
        "## An own reference for a car better than its model (EC-117)",
        "",
        "Not scored. After low_proposal_windows (4) closed windows in a row that read low, the product offers the median "
        "of those windows as the car's own reference; the owner confirms that exact figure with a note, and nothing is "
        "applied by itself. low_proposal_windows is an unverified placeholder with no data behind it, as is the 0.25 "
        "low share it rests on. A leak inside the windows that made the offer is learned as normal once the reference is "
        "confirmed (the text says so); no data here says how often cars are truly better than their model, or how often "
        "fills are missing instead. The default settings line is regenerated from the settings, so it now lists "
        "low_proposal_windows 4.",
        "",
        "## Starting values in use (EC-120)",
        "",
        "Not scored. Every flag, hold and note now lists the settings it rests on while they are still the shipped "
        "starting values, and the report asks for a review after starting_review_weeks (12) weeks. "
        "starting_review_weeks is an unverified placeholder with no data behind it; no data here says how long starting "
        "values take to become wrong for a real fleet, or whether a review every 12 weeks is too often or too rare. "
        "Nothing is called wrong by this list; it says which figures were never checked.",
        "",
        "## What these numbers do not say",
        "",
        "They do not say that any default is right, that any placeholder is close to a real value, or that a rule "
        "will behave the same way on real cars. A car dishonest only during a fleet-wide outage is held, not "
        "judged; this fleet does not plant that case.",
        "",
    ]
    return "\n".join(lines)


def write_results(path, seeds=SEEDS):
    text = render(score(seeds))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return text
