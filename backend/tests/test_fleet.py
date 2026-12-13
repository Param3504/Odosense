from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.config import Settings
from app.engine.explain import flag_text
from app.engine.fleet import build_fleet
from app.engine.flagging import build_distance_flags, build_energy_flags
from app.models import (
    DailyReconciliation,
    Device,
    DeviceSeen,
    EnergyEvent,
    Flag,
    FleetNotice,
    GpsTrip,
    OdometerReading,
    Owner,
    TripSource,
    Vehicle,
)
from app.services.rebuild import rebuild
from test_flagging import add_pattern, numbers, fact_numbers, pattern_units, stored_flags, unit
from test_distance import seed_car
from test_energy import add_event, upload_held_case
from test_upload import add_vehicles, auth, make_owner, post

D0 = date(2026, 11, 1)


def row(vehicle_id, offset, problem="none", counts=True, state="ok", odo_km=100.0, gps_km=None):
    if gps_km is None:
        gps_km = 0.0 if problem in ("tracker_offline", "gps_shortfall") else odo_km
    return SimpleNamespace(
        vehicle_id=vehicle_id,
        day=D0 + timedelta(days=offset),
        problem=problem,
        counts_for_persistence=counts,
        state=state,
        odo_km=odo_km,
        gps_km=gps_km,
    )


def day_rows(count, affected, offset=0, problem="tracker_offline"):
    return [
        row(v, offset, problem if v in affected else "none", state="gap" if v in affected else "ok")
        for v in range(1, count + 1)
    ]


def test_notice_lists_affected_cars_and_holds_only_them():
    notices, holds = build_fleet(day_rows(5, {1, 2, 3, 4}), Settings(), D0)
    assert len(notices) == 1
    notice = notices[0]
    assert notice["kind"] == "notice" and notice["vehicle_ids"] == [1, 2, 3, 4]
    assert notice["cars_affected"] == 4 and notice["cars_assessed"] == 5
    assert set(holds) == {(v, D0) for v in (1, 2, 3, 4)}
    assert set(holds.values()) == {"gps_loss"}


def test_two_of_five_gives_no_notice():
    notices, holds = build_fleet(day_rows(5, {1, 2}), Settings(), D0)
    assert notices == [] and holds == {}


def test_offline_and_shortfall_are_one_family():
    rows = day_rows(5, {1, 2}) + []
    rows = [
        row(1, 0, "tracker_offline", state="gap"),
        row(2, 0, "gps_shortfall", state="gap"),
        row(3, 0, "gps_shortfall", state="gap"),
        row(4, 0),
        row(5, 0),
    ]
    notices, holds = build_fleet(rows, Settings(), D0)
    assert len(notices) == 1 and notices[0]["problem"] == "gps_loss" and len(holds) == 3


def test_non_counting_cars_are_not_assessed():
    rows = day_rows(5, {1, 2, 3})
    rows[3] = row(4, 0, counts=False, state="no_data")
    rows[4] = row(5, 0, counts=False, state="interval")
    notices, _ = build_fleet(rows, Settings(), D0)
    assert notices[0]["cars_assessed"] == 3 and notices[0]["cars_affected"] == 3


def test_standing_runs_and_run_counts():
    rows = []
    for offset in range(8):
        rows += day_rows(5, {1, 2, 3, 4}, offset)
    notices, _ = build_fleet(rows, Settings(), D0 + timedelta(days=7))
    standing = [n["run_days"] for n in notices if n["standing"]]
    assert standing == [7, 8] and all(n["run_start"] == D0 for n in notices)
    assert [n["run_days"] for n in notices] == list(range(1, 9))
    quick = replace(Settings(), notice_standing_days=3)
    notices, _ = build_fleet(rows, quick, D0 + timedelta(days=7))
    assert [n["standing"] for n in notices][:4] == [False, False, True, True]
    assert "lasted 7 days" in notices[6]["message"]


def test_new_run_after_a_clean_day_restarts():
    rows = day_rows(5, {1, 2, 3, 4}, 0) + day_rows(5, set(), 1) + day_rows(5, {1, 2, 3, 4}, 2)
    notices, _ = build_fleet(rows, Settings(), D0 + timedelta(days=2))
    assert [(n["run_start"], n["run_days"]) for n in notices] == [(D0, 1), (D0 + timedelta(days=2), 1)]
    assert "ended after 1 days" in notices[0]["message"]


def test_small_fleets_get_a_note_that_holds_nothing():
    notices, holds = build_fleet(day_rows(2, {1, 2}), Settings(), D0)
    assert len(notices) == 1 and notices[0]["kind"] == "note" and holds == {}
    assert notices[0]["message"].startswith("all your cars show this today; likely a data issue")
    notices, holds = build_fleet(day_rows(1, {1}), Settings(), D0)
    assert notices == [] and holds == {}
    rows = day_rows(3, {1, 2})
    rows[2] = row(3, 0, counts=False, state="no_data")
    notices, holds = build_fleet(rows, Settings(), D0)
    assert [n["kind"] for n in notices] == ["note"] and holds == {}
    notices, _ = build_fleet(day_rows(2, {1}), Settings(), D0)
    assert notices == []


def seed_fleet(session, patterns):
    owner, first = seed_car(session)
    cars = [first]
    for i in range(1, len(patterns)):
        car = Vehicle(
            owner_id=owner.id,
            registration=f"KA01AA00{i + 1:02d}",
            model="Dzire",
            energy_type="petrol",
            baseline_efficiency=18,
            efficiency_unit="km/l",
        )
        session.add(car)
        session.flush()
        cars.append(car)
    for car, letters in zip(cars, patterns):
        add_pattern(session, owner, car, letters)
    session.commit()
    rebuild(session, owner.id, {c.id for c in cars}, None, datetime(2026, 12, 1, 9), "data_changed")
    session.commit()
    return owner, cars


def flags_for(session, car, kind="distance_persistent"):
    return [f for f in stored_flags(session, car, kind=kind)]


def test_held_flags_are_stored_and_the_notice_row_is_written(session):
    owner, cars = seed_fleet(session, ["SSS"] * 4 + ["OOO"])
    notices = list(session.scalars(select(FleetNotice).order_by(FleetNotice.day)))
    assert [n.kind for n in notices] == ["notice"] * 3
    assert notices[0].cars_affected == 4 and notices[0].cars_assessed == 5
    holds = session.scalars(select(DailyReconciliation).where(DailyReconciliation.fleet_hold.is_not(None))).all()
    assert len(holds) == 12 and all(h.counts_for_persistence for h in holds)
    assert all(h.reason != "fleet_issue" for h in holds)
    for car in cars[:4]:
        flag = flags_for(session, car)[0]
        assert flag.suppressed_by_notice and flag.held_state == "held"
        assert flag.unexplained_km == 300.0 and "Held back by a fleet notice" in flag.explanation
    assert flags_for(session, cars[4]) == []


def test_a_car_that_is_not_affected_is_not_held_even_with_a_real_gap():
    rows = day_rows(5, {1, 2, 3, 4})
    rows[4] = row(5, 0, "none", state="gap")
    notices, holds = build_fleet(rows, Settings(), D0)
    assert notices[0]["vehicle_ids"] == [1, 2, 3, 4]
    assert (5, D0) not in holds


def test_notice_ends_and_held_flags_move_to_held_ended(client, auth):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        s.flush()
        cars = []
        for i in range(5):
            car = Vehicle(owner_id=owner.id, registration=f"KA01AA00{i + 1:02d}", model="Dzire",
                          energy_type="petrol", baseline_efficiency=18, efficiency_unit="km/l")
            s.add(car)
            s.flush()
            cars.append(car)
        patterns = ["SSSSSS", "SSSOOO", "SSSOOO", "SSSOOO", "OOOOOO"]
        for car, letters in zip(cars, patterns):
            add_pattern(s, owner, car, letters)
        s.commit()
        rebuild(s, owner.id, {c.id for c in cars}, None, datetime(2026, 12, 1, 9), "data_changed")
        s.commit()
        ids = [c.id for c in cars]
    notices = client.get("/fleet/notices", headers=auth).json()
    assert [n["day"] for n in notices] == ["2026-11-01", "2026-11-02", "2026-11-03"]
    assert [n["open"] for n in notices] == [False, False, False]
    assert notices[2]["run_days"] == 3 and notices[2]["run_start"] == "2026-11-01"
    assert "ended after 3 days" in notices[2]["message"]
    held = client.get(
        "/flags", params={"held": True, "kind": "distance_persistent"}, headers=auth
    ).json()
    assert {f["vehicle_id"] for f in held} == set(ids[1:4])
    assert all(f["held_state"] == "held_ended" and f["unexplained_km"] == 300.0 for f in held)
    assert {f["id"] for f in held} <= set(notices[2]["held_flags"])
    own = client.get("/flags", params={"vehicle_id": ids[0], "kind": "distance_persistent"}, headers=auth).json()
    assert len(own) == 1 and own[0]["suppressed_by_notice"] is False
    assert own[0]["first_as_of"] == "2026-11-06"
    assert client.get("/fleet/notices", params={"from": "2026-11-02", "to": "2026-11-02"}, headers=auth).json()[0]["day"] == "2026-11-02"


def test_open_notice_is_marked_open(client, auth):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        s.flush()
        cars = []
        for i in range(3):
            car = Vehicle(owner_id=owner.id, registration=f"KA01AA00{i + 1:02d}", model="Dzire",
                          energy_type="petrol", baseline_efficiency=18, efficiency_unit="km/l")
            s.add(car)
            s.flush()
            cars.append(car)
            add_pattern(s, owner, car, "OSS")
        s.commit()
        rebuild(s, owner.id, {c.id for c in cars}, None, datetime(2026, 12, 1, 9), "data_changed")
        s.commit()
    notices = client.get("/fleet/notices", headers=auth).json()
    assert [n["open"] for n in notices] == [False, True]
    other = make_owner(client, "B Cabs", "token-b")
    assert client.get("/fleet/notices", headers=other).json() == []


def test_small_fleet_flags_are_never_suppressed(session):
    owner, cars = seed_fleet(session, ["SSS", "SSS"])
    notices = list(session.scalars(select(FleetNotice)))
    assert {n.kind for n in notices} == {"note"} and len(notices) == 3
    assert session.scalars(select(DailyReconciliation).where(DailyReconciliation.fleet_hold.is_not(None))).all() == []
    for car in cars:
        flag = flags_for(session, car)[0]
        assert flag.suppressed_by_notice is False


def gw(id, close, state="gap", gap=6.0, **extra):
    base = dict(
        id=id, energy_type="petrol", unit="litre", state=state, closed_at=datetime(2026, 11, close, 12),
        close_day=date(2026, 11, close), open_day=date(2026, 11, close - 1), gap_qty=gap,
        net_gap_qty=None, net_state=None, netted_with_id=None, no_distance=False, used_qty=20.0,
        expected_qty=14.0, measure_point=None, estimate_suspect=None, open_basis="full_fill",
    )
    base.update(extra)
    return SimpleNamespace(**base)


def energy_flags(windows, results=(), latest=date(2026, 11, 30), settings=None):
    return build_energy_flags(list(windows), list(results), settings or Settings(), latest)


def kinds_of(flags, kind):
    return [f for f in flags if f["kind"] == kind]


def test_energy_gap_needs_two_windows_in_a_row():
    assert kinds_of(energy_flags([gw(1, 3)]), "energy_gap") == []
    flags = kinds_of(energy_flags([gw(1, 3), gw(2, 5)]), "energy_gap")
    assert len(flags) == 1 and flags[0]["unexplained_energy"] == 12.0 and flags[0]["energy_unit"] == "litre"
    assert flags[0]["first_as_of"] == date(2026, 11, 5)


def test_uncertain_and_no_distance_windows_neither_count_nor_break():
    middle = gw(2, 5, state="uncertain")
    assert len(kinds_of(energy_flags([gw(1, 3), middle, gw(3, 7)]), "energy_gap")) == 1
    no_distance = gw(2, 5, no_distance=True)
    assert len(kinds_of(energy_flags([gw(1, 3), no_distance, gw(3, 7)]), "energy_gap")) == 1
    broken = gw(2, 5, state="ok", gap=0.0)
    assert kinds_of(energy_flags([gw(1, 3), broken, gw(3, 7)]), "energy_gap") == []


def test_netted_pairs_count_once_and_only_when_the_net_is_a_gap():
    def pair(first_id, close, net_state):
        a = gw(first_id, close, state="netted", netted_with_id=first_id + 1, net_gap_qty=5.0, net_state=net_state)
        b = gw(first_id + 1, close + 1, state="netted", netted_with_id=first_id, net_gap_qty=5.0, net_state=net_state, gap=-6.0)
        return [a, b]

    flags = kinds_of(energy_flags(pair(1, 3, "gap") + [gw(3, 6)]), "energy_gap")
    assert len(flags) == 1 and flags[0]["unexplained_energy"] == 11.0
    assert kinds_of(energy_flags(pair(1, 3, "gap")), "energy_gap") == []
    assert kinds_of(energy_flags([gw(0, 2)] + pair(1, 3, "ok") + [gw(3, 6)]), "energy_gap") == []


def test_units_are_never_summed_across_cars():
    petrol = energy_flags([gw(1, 3), gw(2, 5)])
    kwh = energy_flags(
        [gw(3, 3, energy_type="ev", unit="kWh", gap=8.0), gw(4, 5, energy_type="ev", unit="kWh", gap=8.0, measure_point="wall")]
    )
    assert petrol[0]["energy_unit"] == "litre" and kwh[0]["energy_unit"] == "kWh"
    assert kwh[0]["facts"]["measure_point"] == "wall"
    assert "Measured at the wall" in flag_text(kwh[0]["code"], kwh[0]["facts"])


def result(event_id, day, quantity=20.0, no_distance=True, held=False, **extra):
    base = dict(
        energy_event_id=event_id, occurred_at=datetime(2026, 11, day, 12), held=held,
        no_distance=no_distance, quantity_used=quantity, unit="litre", reviewed=None,
        window_id=None, capacity_effective_qty=40.0,
    )
    base.update(extra)
    return SimpleNamespace(**base)


def test_energy_without_distance_is_raised_alone_and_silent_otherwise():
    flags = kinds_of(energy_flags([], [result(1, 4, 20.0)]), "energy_without_distance")
    assert len(flags) == 1 and flags[0]["unexplained_energy"] == 20.0 and flags[0]["energy_unit"] == "litre"
    assert numbers(flag_text(flags[0]["code"], flags[0]["facts"])) <= fact_numbers(flags[0]["facts"])
    assert kinds_of(energy_flags([], [result(1, 4, no_distance=False)]), "energy_without_distance") == []
    near = energy_flags([], [result(1, 4), result(2, 6)])
    assert len(kinds_of(near, "energy_without_distance")) == 1
    far = energy_flags([], [result(1, 4), result(2, 20)])
    assert len(kinds_of(far, "energy_without_distance")) == 2


def test_unverifiable_wording_depends_on_the_suspect_flag():
    window = gw(1, 3, state="unverifiable", closed_at=None, close_day=None, open_day=date(2026, 11, 1),
                gap=9.0, estimate_suspect=True)
    flag = kinds_of(energy_flags([window]), "energy_unverifiable")[0]
    assert flag["first_as_of"] == date(2026, 11, 16) and flag["unexplained_energy"] == 9.0
    text = flag_text(flag["code"], flag["facts"])
    assert text.startswith("Estimate only") and "cannot show a shortfall" not in text
    window.estimate_suspect = False
    flag = kinds_of(energy_flags([window]), "energy_unverifiable")[0]
    text = flag_text(flag["code"], flag["facts"])
    assert flag["unexplained_energy"] is None and "cannot show a shortfall" in text


def test_unverifiable_flag_is_withdrawn_when_a_full_fill_closes_the_window(session):
    owner, car = seed_car(session)
    for n in range(1, 21):
        session.add(OdometerReading(owner_id=owner.id, vehicle_id=car.id,
                                    recorded_at=datetime(2026, 11, n, 12), reading_km=1000 + 50 * n))
        session.add(GpsTrip(owner_id=owner.id, vehicle_id=car.id, started_at=datetime(2026, 11, n, 8),
                            ended_at=datetime(2026, 11, n, 9), distance_km=50, source="platform"))
    add_event(session, owner, car, datetime(2026, 11, 1, 13), 30, odo=1050)
    add_event(session, owner, car, datetime(2026, 11, 2, 13), 5, full=False)
    session.commit()
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 11, 25, 9), "data_changed")
    session.commit()
    flags = stored_flags(session, kind="energy_unverifiable")
    assert len(flags) == 1 and "cannot show a shortfall" in flags[0].explanation
    add_event(session, owner, car, datetime(2026, 11, 20, 13), 50, odo=2000)
    session.commit()
    when = datetime(2026, 11, 26, 9)
    rebuild(session, owner.id, {car.id}, None, when, "data_changed")
    session.commit()
    flag = stored_flags(session, kind="energy_unverifiable")[0]
    assert flag.status == "withdrawn" and flag.withdrawn_reason == "data_changed" and flag.withdrawn_at == when


def test_held_event_flag_is_withdrawn_by_a_review_and_kept_when_still_held(client, auth):
    vid = upload_held_case(client, auth)
    client.patch(f"/vehicles/{vid}", json={"capacity_qty": 40}, headers=auth)
    flags = client.get("/flags", params={"kind": "energy_event_held"}, headers=auth).json()
    assert len(flags) == 1 and "more than the car can hold" in flags[0]["explanation"]
    assert flags[0]["unexplained_energy"] is None
    event_id = client.get(f"/vehicles/{vid}/days", headers=auth).json()["held_events"][0]["event_id"]
    url = f"/energy-events/{event_id}/review"
    client.post(url, json={"status": "corrected", "corrected_quantity": 50}, headers=auth)
    flags = client.get("/flags", params={"kind": "energy_event_held"}, headers=auth).json()
    assert len(flags) == 1 and flags[0]["status"] == "open"
    client.post(url, json={"status": "confirmed"}, headers=auth)
    flags = client.get("/flags", params={"kind": "energy_event_held"}, headers=auth).json()
    assert len(flags) == 1 and flags[0]["status"] == "withdrawn" and flags[0]["withdrawn_reason"] == "reviewed"


def test_hybrid_car_gets_distance_flags_and_no_energy_flags(session):
    owner, car = seed_car(session)
    car.energy_type = "hybrid"
    car.efficiency_unit = "km/l"
    add_pattern(session, owner, car, "GGG")
    add_event(session, owner, car, datetime(2026, 11, 1, 13), 20, odo=1100)
    add_event(session, owner, car, datetime(2026, 11, 2, 13), 20, odo=1100)
    session.commit()
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 12, 1, 9), "data_changed")
    session.commit()
    kinds = {f.kind for f in stored_flags(session, kind=None)}
    assert "distance_persistent" in kinds
    assert not any(k.startswith("energy_") for k in kinds)


def seed_specs(session, specs, now=datetime(2026, 12, 1, 9)):
    owner, first = seed_car(session)
    cars = [first]
    for i in range(1, len(specs)):
        car = Vehicle(
            owner_id=owner.id,
            registration=f"KA01AA00{i + 1:02d}",
            model="Dzire",
            energy_type="petrol",
            baseline_efficiency=18,
            efficiency_unit="km/l",
        )
        session.add(car)
        session.flush()
        cars.append(car)
    for car, (letters, gps) in zip(cars, specs):
        add_pattern(session, owner, car, letters, gap_gps=gps)
    session.commit()
    rebuild(session, owner.id, {c.id for c in cars}, None, now, "data_changed")
    session.commit()
    return owner, cars


def seed_specs_api(client, specs):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        s.flush()
        cars = []
        for i, (letters, gps) in enumerate(specs):
            car = Vehicle(owner_id=owner.id, registration=f"KA01AA00{i + 1:02d}", model="Dzire",
                          energy_type="petrol", baseline_efficiency=18, efficiency_unit="km/l")
            s.add(car)
            s.flush()
            cars.append(car)
            add_pattern(s, owner, car, letters, gap_gps=gps)
        s.commit()
        rebuild(s, owner.id, {c.id for c in cars}, None, datetime(2026, 12, 1, 9), "data_changed")
        s.commit()
        return [c.id for c in cars]


def notices_of(session):
    return list(session.scalars(select(FleetNotice).order_by(FleetNotice.day)))


def holds_of(session):
    return list(
        session.scalars(select(DailyReconciliation).where(DailyReconciliation.fleet_hold.is_not(None)))
    )


def test_e1_real_gap_with_working_gps_is_never_held_end_to_end(session):
    owner, cars = seed_specs(session, [("SSS", 0)] * 4 + [("GGG", 88.0)])
    notices = notices_of(session)
    assert len(notices) == 3 and {n.kind for n in notices} == {"notice"}
    assert all(n.vehicle_ids == [c.id for c in cars[:4]] for n in notices)
    assert all(n.cars_assessed == 5 and n.cars_affected == 4 for n in notices)
    assert all("GPS missing or very low" in n.message for n in notices)
    held_ids = {h.vehicle_id for h in holds_of(session)}
    assert held_ids == {c.id for c in cars[:4]}
    assert {h.fleet_hold for h in holds_of(session)} == {"gps_loss"}
    days = list(session.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id == cars[4].id)))
    shortfall = [d for d in days if d.problem == "gps_shortfall"]
    assert len(shortfall) == 3 and all(d.fleet_hold is None for d in days)
    own = flags_for(session, cars[4])
    assert len(own) == 1 and own[0].suppressed_by_notice is False and own[0].held_state is None
    assert own[0].unexplained_km == 36.0
    for car in cars[:4]:
        flag = flags_for(session, car)[0]
        assert flag.suppressed_by_notice and flag.held_state == "held"
    texts = [f.explanation for f in session.scalars(select(Flag))] + [n.message for n in notices]
    assert not any("gap" in t.lower() for t in texts)


def test_e1_share_boundary_and_the_setting_moves_the_notice(client, auth):
    ids = seed_specs_api(client, [("GGG", 20.0)] * 3 + [("OOO", 100.0)] * 2)
    notices = client.get("/fleet/notices", headers=auth).json()
    assert len(notices) == 3 and notices[0]["cars_affected"] == 3 and notices[0]["vehicle_ids"] == ids[:3]
    response = client.put("/settings", json={"gps_lost_share": 0.1}, headers=auth)
    assert response.status_code == 200
    assert client.get("/fleet/notices", headers=auth).json() == []
    assert client.put("/settings", json={"gps_lost_share": 0.2}, headers=auth).status_code == 200
    assert len(client.get("/fleet/notices", headers=auth).json()) == 3
    bad = client.put("/settings", json={"gps_lost_share": 0.6}, headers=auth)
    assert bad.status_code == 422 and "0.05 to 0.5" in bad.json()["errors"][0]["message"]


def test_e1_one_over_the_share_is_not_affected(client, auth):
    seed_specs_api(client, [("GGG", 21.0)] * 3 + [("OOO", 100.0)] * 2)
    assert client.get("/fleet/notices", headers=auth).json() == []


def test_e1_partial_shortfalls_do_not_make_a_notice_or_a_note(session):
    owner, cars = seed_specs(session, [("GGG", 88.0)] * 3 + [("SSS", 0)] * 2)
    assert notices_of(session) == [] and holds_of(session) == []
    for car in cars:
        assert len(flags_for(session, car)) == 1 and flags_for(session, car)[0].suppressed_by_notice is False


def test_e1_four_at_88_and_one_with_no_trips_gives_nothing(session):
    owner, cars = seed_specs(session, [("GGG", 88.0)] * 4 + [("SSS", 0)])
    assert notices_of(session) == [] and holds_of(session) == []


def test_e1_two_cars_with_no_trips_give_a_note_and_normal_flags(session):
    owner, cars = seed_specs(session, [("SSS", 0)] * 2)
    notices = notices_of(session)
    assert {n.kind for n in notices} == {"note"} and holds_of(session) == []
    assert all(n.message.startswith("all your cars show this today; likely a data issue") for n in notices)
    assert "GPS is missing or very low" in notices[0].message
    for car in cars:
        assert len(flags_for(session, car)) == 1


def test_e1_one_with_no_trips_and_one_at_88_gives_no_note(session):
    owner, cars = seed_specs(session, [("SSS", 0), ("GGG", 88.0)])
    assert notices_of(session) == []


def test_e1_pure_rows_follow_the_lost_gps_definition():
    rows = [
        row(1, 0, "tracker_offline", state="gap", odo_km=100.0, gps_km=0.0),
        row(2, 0, "tracker_offline", state="gap", odo_km=3.0, gps_km=0.0),
        row(3, 0, "tracker_offline", state="gap", odo_km=100.0, gps_km=60.0),
    ]
    notices, holds = build_fleet(rows, Settings(), D0)
    assert notices[0]["vehicle_ids"] == [1, 2, 3]
    zero = [row(v, 0, "gps_shortfall", state="gap", odo_km=0.0, gps_km=0.0) for v in (1, 2, 3)]
    assert build_fleet(zero, Settings(), D0) == ([], {})
    clean = [row(v, 0, "none", odo_km=100.0, gps_km=0.0) for v in (1, 2, 3)]
    assert build_fleet(clean, Settings(), D0) == ([], {})
    edge = [row(1, 0, "gps_shortfall", state="gap", gps_km=20.0), row(2, 0, "gps_shortfall", state="gap", gps_km=20.0),
            row(3, 0, "gps_shortfall", state="gap", gps_km=21.0)]
    notices, _ = build_fleet(edge, Settings(), D0)
    assert notices[0]["vehicle_ids"] == [1, 2]


CAUSE = "The cause is unknown"


def test_e1_cause_unknown_wording_on_a_car_without_a_heartbeat(session):
    owner, cars = seed_specs(session, [("GGG", 60.0)])
    flag = flags_for(session, cars[0])[0]
    assert CAUSE in flag.explanation
    lowered = flag.explanation.lower()
    for word in ("offline", "theft", "steal", "driver"):
        assert word not in lowered
    assert flag.facts["heartbeat"] is False and flag.facts["gps_shortfall_days"] == 3


def test_e1_a_car_with_heartbeat_rows_has_no_cause_unknown_sentence(session):
    owner, car = seed_car(session)
    device = Device(owner_id=owner.id, vehicle_id=car.id, kind="obd", serial="D1")
    session.add(device)
    session.flush()
    add_pattern(session, owner, car, "GGG", gap_gps=60.0)
    for i in range(3):
        session.add(DeviceSeen(owner_id=owner.id, vehicle_id=car.id, device_id=device.id,
                               seen_on=D0 + timedelta(days=i)))
    session.commit()
    rebuild(session, owner.id, {car.id}, None, datetime(2026, 12, 1, 9), "data_changed")
    session.commit()
    flag = flags_for(session, car)[0]
    assert CAUSE not in flag.explanation
    assert flag.facts["heartbeat"] is True and flag.facts["gps_shortfall_days"] == 3


def shortfall_units(units, indexes=None):
    for i, u in enumerate(units):
        if (indexes is None and u["state"] == "gap") or (indexes is not None and i in indexes):
            u["problem"] = "gps_shortfall"
    return units


def test_e1_cumulative_and_repeating_flags_carry_the_cause_unknown_sentence():
    drip = shortfall_units([unit(i, "ok", 8.0, odo=120.0) for i in range(7)], {1, 4})
    cumulative = [e for e in build_distance_flags(drip, Settings(), drip[-1]["day"], heartbeat=False)
                  if e["kind"] == "distance_cumulative"][0]
    assert cumulative["facts"]["gps_shortfall_days"] == 2 and cumulative["facts"]["heartbeat"] is False
    assert CAUSE in flag_text(cumulative["code"], cumulative["facts"])
    units = shortfall_units(pattern_units("GGOGGOGGO")[:8])
    repeating = [e for e in build_distance_flags(units, Settings(), units[-1]["day"], heartbeat=False)
                 if e["kind"] == "distance_repeating"][0]
    assert CAUSE in flag_text(repeating["code"], repeating["facts"])
    with_beat = [e for e in build_distance_flags(units, Settings(), units[-1]["day"], heartbeat=True)
                 if e["kind"] == "distance_repeating"][0]
    assert CAUSE not in flag_text(with_beat["code"], with_beat["facts"])
    plain = pattern_units("GGOGGOGGO")[:8]
    none = [e for e in build_distance_flags(plain, Settings(), plain[-1]["day"], heartbeat=False)
            if e["kind"] == "distance_repeating"][0]
    assert CAUSE not in flag_text(none["code"], none["facts"])


def test_e1_tracker_offline_text_has_no_cause_unknown_sentence():
    offline = [unit(1, "gap", 20, problem="tracker_offline"), unit(2, "gap", 20, problem="tracker_offline")]
    flag = [e for e in build_distance_flags(offline, Settings(), offline[-1]["day"], heartbeat=False)
            if e["kind"] == "tracker_offline"][0]
    assert CAUSE not in flag_text(flag["code"], flag["facts"])
