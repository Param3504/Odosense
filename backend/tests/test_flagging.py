import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.config import Settings
from app.engine.explain import flag_text
from app.engine.flagging import build_distance_flags, build_units
from app.models import Flag, GpsTrip, OdometerReading, Owner, Vehicle, VehicleEvent
from app.services.rebuild import rebuild
from test_distance import seed_car
from test_upload import add_vehicles, auth, make_owner, post

START = date(2026, 11, 1)


def unit(i, state="ok", excess=0.0, odo=100.0, problem="none", counting=True, held=False,
         interval=False, days=1, surplus=None, coverage="all_movement"):
    day = START + timedelta(days=i)
    return {
        "day": day,
        "days": [day - timedelta(days=k) for k in range(days - 1, -1, -1)],
        "interval": interval,
        "state": state,
        "problem": problem,
        "counting": counting,
        "held": held,
        "excess_km": excess,
        "odo_km": odo,
        "gps_surplus_km": surplus,
        "coverage": coverage,
    }


def pattern_units(letters, excess=12.0):
    units = []
    for i, c in enumerate(letters):
        if c == "G":
            units.append(unit(i, "gap", excess))
        elif c == "O":
            units.append(unit(i, "ok", 0.0))
    return units


def kinds(units, settings=None, latest=None):
    latest = latest or START + timedelta(days=len(units))
    return {e["kind"] for e in build_distance_flags(units, settings or Settings(), latest)}


def flags_of(units, kind, settings=None):
    settings = settings or Settings()
    latest = units[-1]["day"]
    return [e for e in build_distance_flags(units, settings, latest) if e["kind"] == kind]


def test_two_gap_ok_two_gap_is_silent_until_persistence_is_lowered():
    units = pattern_units("GGOGG")
    assert kinds(units) == set()
    assert "distance_persistent" in kinds(units, replace(Settings(), persistence_days=2))
    assert "distance_persistent" in kinds(pattern_units("GGG"))


def test_scattered_small_dropouts_do_not_flag():
    units = [unit(i, "ok", 3.0 if i in (1, 3, 5) else 0.0) for i in range(7)]
    assert kinds(units) == set()


def test_drip_car_flags_cumulative_not_persistent():
    drip = [unit(i, "ok", 8.0, odo=120.0) for i in range(7)]
    found = kinds(drip)
    assert "distance_cumulative" in found and "distance_persistent" not in found
    assert kinds(drip[:5]) == set()
    one_big = [unit(i, "ok", 0.0, odo=100.0) for i in range(6)]
    one_big[3] = unit(3, "gap", 25.0)
    assert kinds(one_big) == set()


def test_non_counting_days_neither_count_nor_break():
    units = [
        unit(0, "gap", 12),
        unit(1, "no_data", None, counting=False),
        unit(2, "gap", 12),
        unit(3, "problem", None, problem="odometer_backward", counting=False),
        unit(4, "gap", 12),
    ]
    found = kinds(units)
    assert "distance_persistent" in found
    units[3] = unit(3, "calibrating", None, counting=False)
    assert "distance_persistent" in kinds(units)
    units[3] = unit(3, "ok", 0.0)
    assert "distance_persistent" not in kinds(units)


def test_tracker_offline_needs_offline_days_not_shortfalls():
    offline = [unit(1, "gap", 20, problem="tracker_offline"), unit(4, "gap", 20, problem="tracker_offline")]
    base = [unit(i, "ok") for i in range(7) if i not in (1, 4)]
    assert "tracker_offline" in kinds(sorted(offline + base, key=lambda u: u["day"]))
    short = [unit(1, "gap", 20, problem="gps_shortfall"), unit(4, "gap", 20, problem="gps_shortfall")]
    assert "tracker_offline" not in kinds(sorted(short + base, key=lambda u: u["day"]))
    interval = unit(4, "gap", 30, problem="tracker_offline", interval=True, days=3)
    mixed = sorted([offline[0], interval] + [unit(i, "ok") for i in (0, 5, 6)], key=lambda u: u["day"])
    assert "tracker_offline" in kinds(mixed)
    assert "tracker_offline" not in kinds([interval, unit(5, "ok")])


def test_odometer_problem_has_no_km_and_covers_backward_and_stalled():
    backward = [unit(0, "ok"), unit(1, "problem", None, problem="odometer_backward", counting=False)]
    flags = flags_of(backward, "odometer_problem")
    assert len(flags) == 1 and flags[0]["unexplained_km"] is None
    stalled = [unit(2, "problem", None, problem="odometer_stalled", counting=False)]
    assert len(flags_of(stalled, "odometer_problem")) == 1
    text = flag_text("odometer_problem", flags[0]["facts"])
    assert "-" not in text and "backward" in text


def exceeds(i):
    return unit(i, "problem", None, problem="gps_exceeds_odometer", counting=False, surplus=30.0)


def test_gps_exceeds_odometer_rules():
    three = [exceeds(0), exceeds(1), exceeds(2)]
    found = kinds(three)
    assert "gps_exceeds_odometer" in found and "distance_persistent" not in found
    mixed = [unit(0, "gap", 12), exceeds(1), unit(2, "gap", 12), unit(3, "gap", 12)]
    found = kinds(mixed)
    assert "distance_persistent" in found and "gps_exceeds_odometer" not in found
    broken = [exceeds(0), exceeds(1), unit(2, "ok"), exceeds(3)]
    assert "gps_exceeds_odometer" not in kinds(broken)
    flag = flags_of(three, "gps_exceeds_odometer")[0]
    assert flag["facts"]["surplus_km"] == 90.0 and flag["unexplained_km"] is None


def test_repeating_pattern_rule_does_what_the_design_says():
    three_cycles = pattern_units("GGOGGOGGO")[:8]
    flags = flags_of(three_cycles, "distance_repeating")
    assert len(flags) == 1 and flags[0]["first_as_of"] == START + timedelta(days=7)
    assert "distance_persistent" not in kinds(three_cycles)
    assert "distance_repeating" not in kinds(pattern_units("GGOGGO"))
    singles = pattern_units("GOOGOOGOOGOOGOOGOOGOO")
    assert "distance_repeating" not in kinds(singles)
    assert kinds(pattern_units("GGOGG")) == set()


def test_episode_grows_and_closes():
    units = pattern_units("GGGGGG")
    flags = flags_of(units, "distance_persistent")
    assert len(flags) == 1
    assert len(flags[0]["evidence_days"]) == 6 and flags[0]["unexplained_km"] == 72.0
    two = replace(Settings(), persistence_days=2)
    assert len(flags_of(pattern_units("GGOGG"), "distance_persistent", two)) == 1
    assert len(flags_of(pattern_units("GGOOOOOGG"), "distance_persistent", two)) == 2


def test_interval_counts_as_one_unit():
    interval = unit(2, "gap", 40.0, odo=300.0, interval=True, days=3)
    flags = flags_of([interval, unit(3, "gap", 12), unit(4, "gap", 12)], "distance_persistent")
    assert len(flags) == 1 and len(flags[0]["evidence_days"]) == 5
    assert flags_of([interval, unit(3, "gap", 12)], "distance_persistent") == []


def test_held_days_are_skipped_in_the_real_pass_and_counted_in_the_shadow_pass():
    units = [unit(0, "gap", 12), unit(1, "gap", 12, held=True), unit(2, "gap", 12), unit(3, "gap", 12)]
    assert "distance_persistent" in kinds(units)
    two = [unit(0, "gap", 12), unit(1, "gap", 12, held=True), unit(2, "gap", 12)]
    assert "distance_persistent" not in kinds(two)
    shadow = build_distance_flags(two, Settings(), START + timedelta(days=3), shadow=True)
    assert {e["kind"] for e in shadow} == {"distance_persistent"}


def test_units_come_from_day_and_interval_rows():
    day = SimpleNamespace(
        day=START, interval_id=None, counts_for_persistence=True, state="energy_pending",
        problem="none", fleet_hold=None, excess_km=1.0, odo_km=100.0, gps_surplus_km=None,
        coverage="all_movement",
    )
    inside = SimpleNamespace(**{**day.__dict__, "day": START + timedelta(days=1), "interval_id": 1})
    interval = SimpleNamespace(
        start_day=START + timedelta(days=1), end_day=START + timedelta(days=3), days=3, state="gap",
        problem="none", excess_km=40.0, odo_km=300.0, gps_surplus_km=None, coverage="all_movement",
    )
    units = build_units([day, inside], [interval])
    assert [u["interval"] for u in units] == [False, True]
    assert units[0]["state"] == "ok" and units[0]["counting"]
    assert len(units[1]["days"]) == 3 and units[1]["counting"]


def add_pattern(session, owner, car, letters, start=START, per_day=100.0, gap_gps=88.0, first=1000.0, baseline=True):
    if baseline:
        session.add(
            OdometerReading(
                owner_id=owner.id,
                vehicle_id=car.id,
                recorded_at=datetime.combine(start - timedelta(days=1), datetime.min.time()) + timedelta(hours=12),
                reading_km=first,
            )
        )
    total = first
    for i, c in enumerate(letters):
        day = start + timedelta(days=i)
        total += per_day
        if c == "N":
            continue
        noon = datetime.combine(day, datetime.min.time()) + timedelta(hours=12)
        session.add(OdometerReading(owner_id=owner.id, vehicle_id=car.id, recorded_at=noon, reading_km=total))
        if c == "S":
            continue
        session.add(
            GpsTrip(
                owner_id=owner.id,
                vehicle_id=car.id,
                started_at=noon - timedelta(hours=4),
                ended_at=noon - timedelta(hours=3),
                distance_km=gap_gps if c == "G" else per_day,
                source="platform",
            )
        )
    session.flush()


def run_rebuild(session, owner, car, when=datetime(2026, 12, 1, 9), reason="data_changed"):
    session.commit()
    rebuild(session, owner.id, {car.id}, None, when, reason)
    session.commit()


def stored_flags(session, car=None, kind="distance_persistent"):
    query = select(Flag).order_by(Flag.id)
    if kind is not None:
        query = query.where(Flag.kind == kind)
    if car is not None:
        query = query.where(Flag.vehicle_id == car.id)
    return list(session.scalars(query))


def test_flag_grows_with_same_id_and_raised_at(session):
    owner, car = seed_car(session)
    add_pattern(session, owner, car, "GGGGGG")
    first = datetime(2026, 12, 1, 9)
    run_rebuild(session, owner, car, first)
    flag = stored_flags(session)[0]
    assert flag.kind == "distance_persistent" and len(flag.evidence_days) == 6
    assert flag.unexplained_km == 72.0 and flag.raised_at == first
    flag_id = flag.id
    noon = datetime(2026, 11, 7, 12)
    session.add(OdometerReading(owner_id=owner.id, vehicle_id=car.id, recorded_at=noon, reading_km=1700))
    session.add(
        GpsTrip(owner_id=owner.id, vehicle_id=car.id, started_at=noon - timedelta(hours=4),
                ended_at=noon - timedelta(hours=3), distance_km=88, source="platform")
    )
    run_rebuild(session, owner, car, datetime(2026, 12, 2, 9))
    flags = stored_flags(session)
    assert len(flags) == 1 and flags[0].id == flag_id and flags[0].raised_at == first
    assert flags[0].last_as_of == date(2026, 11, 7)
    assert flags[0].unexplained_km == 84.0 and len(flags[0].evidence_days) == 7


def test_service_two_gap_ok_two_gap_and_scattered(session):
    owner, car = seed_car(session)
    add_pattern(session, owner, car, "GGOGG")
    run_rebuild(session, owner, car)
    assert stored_flags(session) == []


def test_interval_in_the_database_counts_once(session):
    owner, car = seed_car(session)
    add_pattern(session, owner, car, "NNGGG")
    run_rebuild(session, owner, car)
    flags = stored_flags(session)
    assert len(flags) == 1
    assert len(flags[0].evidence_days) == 5


def test_reset_event_removes_odometer_flag(session):
    owner, car = seed_car(session)
    add_pattern(session, owner, car, "OOO")
    session.add(
        OdometerReading(owner_id=owner.id, vehicle_id=car.id, recorded_at=datetime(2026, 11, 4, 12), reading_km=50)
    )
    session.commit()
    run_rebuild(session, owner, car)
    assert [f.kind for f in stored_flags(session, kind=None)] == ["odometer_problem"]
    assert stored_flags(session, kind=None)[0].unexplained_km is None
    session.add(
        VehicleEvent(owner_id=owner.id, vehicle_id=car.id, kind="odometer_reset",
                     effective_at=datetime(2026, 11, 4, 8), note="")
    )
    run_rebuild(session, owner, car, datetime(2026, 12, 2, 9))
    flags = stored_flags(session, kind=None)
    assert flags[0].status == "withdrawn" and flags[0].withdrawn_reason == "data_changed"


def test_withdrawal_keeps_the_row_and_is_stable(session):
    owner, car = seed_car(session)
    add_pattern(session, owner, car, "OGGGO")
    run_rebuild(session, owner, car)
    flag = stored_flags(session)[0]
    assert flag.status in ("open", "ended")
    trip = session.scalars(
        select(GpsTrip).where(GpsTrip.started_at == datetime(2026, 11, 3, 8))
    ).one()
    trip.distance_km = 100
    when = datetime(2026, 12, 3, 9)
    run_rebuild(session, owner, car, when)
    flags = stored_flags(session)
    assert len(flags) == 1 and flags[0].status == "withdrawn"
    assert flags[0].withdrawn_at == when and flags[0].withdrawn_reason == "data_changed"
    run_rebuild(session, owner, car, datetime(2026, 12, 4, 9))
    again = stored_flags(session)
    assert len(again) == 1 and again[0].withdrawn_at == when and again[0].id == flags[0].id


def test_merge_leaves_the_earlier_flag_and_withdraws_the_other(session):
    owner, car = seed_car(session)
    add_pattern(session, owner, car, "GGGOOOOOGGG")
    run_rebuild(session, owner, car)
    flags = stored_flags(session)
    assert len(flags) == 2
    for trip in session.scalars(select(GpsTrip)):
        if date(2026, 11, 4) <= trip.started_at.date() <= date(2026, 11, 8):
            trip.distance_km = 88
    run_rebuild(session, owner, car, datetime(2026, 12, 2, 9))
    flags = stored_flags(session)
    assert len(flags) == 2
    kept, other = flags
    assert kept.status != "withdrawn" and kept.id == flags[0].id
    assert other.status == "withdrawn" and other.withdrawn_reason == "merged"
    assert other.superseded_by_id == kept.id


def test_rebuild_twice_gives_identical_flags(session):
    owner, car = seed_car(session)
    add_pattern(session, owner, car, "GGGGOOGGGO")
    run_rebuild(session, owner, car)

    def dump():
        return [
            (f.id, f.kind, f.raised_at, f.updated_at, f.evidence_days, f.explanation, f.status)
            for f in stored_flags(session, kind=None)
        ]

    before = dump()
    run_rebuild(session, owner, car, datetime(2026, 12, 9, 9))
    assert dump() == before


def numbers(text):
    return {float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)}


def fact_numbers(value):
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return set()
    if isinstance(value, (int, float)):
        return {float(value)}
    if isinstance(value, dict):
        return set().union(*[fact_numbers(v) for v in value.values()]) if value else set()
    if isinstance(value, list):
        return set().union(*[fact_numbers(v) for v in value]) if value else set()
    return set()


def test_wording_uses_only_numbers_from_facts():
    units = pattern_units("GGGGGGG")
    for kind in ("distance_persistent",):
        flag = flags_of(units, kind)[0]
        text = flag_text(flag["code"], flag["facts"])
        assert numbers(text) <= fact_numbers(flag["facts"])
    drip = [unit(i, "ok", 8.0, odo=120.0) for i in range(7)]
    flag = flags_of(drip, "distance_cumulative")[0]
    text = flag_text(flag["code"], flag["facts"])
    assert numbers(text) <= fact_numbers(flag["facts"])
    repeating = flags_of(pattern_units("GGOGGOGGO")[:8], "distance_repeating")[0]
    text = flag_text(repeating["code"], repeating["facts"])
    assert numbers(text) <= fact_numbers(repeating["facts"])
    for flag in (repeating, flag):
        text = flag_text(flag["code"], flag["facts"]).lower()
        assert "theft" not in text and "steal" not in text and "driver" not in text


def test_paid_only_and_offline_wording():
    units = [unit(i, "gap", 12, coverage="paid_only") for i in range(3)]
    flag = flags_of(units, "distance_persistent")[0]
    assert "empty running" in flag_text(flag["code"], flag["facts"])
    offline = [unit(1, "gap", 20, problem="tracker_offline"), unit(2, "gap", 20, problem="tracker_offline")]
    flag = flags_of(offline, "tracker_offline")[0]
    flag["facts"]["heartbeat"] = False
    assert "cause is unknown" not in flag_text(flag["code"], flag["facts"])


def test_flags_api_lists_only_the_callers(client, auth):
    add_vehicles(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    with client.session_factory() as s:
        owner = s.scalars(select(Owner).where(Owner.name == "A Cabs")).one()
        car = s.scalars(select(Vehicle)).one()
        s.add(
            Flag(
                owner_id=owner.id, vehicle_id=car.id, kind="distance_persistent", status="open",
                first_as_of=START, last_as_of=START, window_start=START, window_end=START,
                code="persistent", facts={}, explanation="x", raised_at=datetime(2026, 12, 1),
                updated_at=datetime(2026, 12, 1),
            )
        )
        s.commit()
        flag_id = s.scalars(select(Flag.id)).one()
    assert len(client.get("/flags", headers=auth).json()) == 1
    assert client.get("/flags", headers=other).json() == []
    assert client.get(f"/flags/{flag_id}", headers=auth).status_code == 200
    assert client.get(f"/flags/{flag_id}", headers=other).status_code == 404
    assert client.get("/flags").status_code == 401
