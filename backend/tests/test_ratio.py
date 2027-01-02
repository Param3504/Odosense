from dataclasses import replace
from datetime import date, datetime, timedelta

from sqlalchemy import select

from app.config import Settings
from app.engine.flagging import build_distance_flags
from app.engine.ratio import propose_ratio
from app.models import (
    DailyReconciliation,
    Flag,
    GpsTrip,
    OdometerReading,
    Owner,
    TripSource,
    Vehicle,
)
from app.services.rebuild import rebuild
from app.timeutil import now_ist
from test_distance import at, reading, run, trip
from test_flagging import START, add_pattern, stored_flags, unit
from test_upload import auth, make_owner

DEC8 = date(2026, 12, 8)


def make_car(session, owner, registration="KA01AA0001"):
    car = Vehicle(
        owner_id=owner.id,
        registration=registration,
        model="Dzire",
        energy_type="petrol",
        baseline_efficiency=18,
        efficiency_unit="km/l",
    )
    session.add(car)
    session.flush()
    return car


def add_days(session, owner, car, gps, per_day=100.0, start=START, first=1000.0, baseline=True):
    if baseline:
        session.add(
            OdometerReading(
                owner_id=owner.id,
                vehicle_id=car.id,
                recorded_at=datetime.combine(start - timedelta(days=1), datetime.min.time())
                + timedelta(hours=12),
                reading_km=first,
            )
        )
    total = first
    for i, value in enumerate(gps):
        noon = datetime.combine(start + timedelta(days=i), datetime.min.time()) + timedelta(hours=12)
        total += per_day
        session.add(OdometerReading(owner_id=owner.id, vehicle_id=car.id, recorded_at=noon, reading_km=total))
        if value:
            session.add(
                GpsTrip(
                    owner_id=owner.id,
                    vehicle_id=car.id,
                    started_at=noon - timedelta(hours=4),
                    ended_at=noon - timedelta(hours=3),
                    distance_km=value,
                    source="platform",
                )
            )
    session.flush()


def seed_owner(session, name="Seed Cabs"):
    owner = Owner(name=name)
    session.add(owner)
    session.flush()
    session.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
    session.flush()
    return owner


def rebuild_all(session, owner, now=datetime(2026, 12, 20, 9), settings=None):
    session.commit()
    ids = set(session.scalars(select(Vehicle.id).where(Vehicle.owner_id == owner.id)))
    rebuild(session, owner.id, ids, None, now, "data_changed", settings=settings)
    session.commit()


def day_rows(session, car):
    return list(
        session.scalars(
            select(DailyReconciliation)
            .where(DailyReconciliation.vehicle_id == car.id, DailyReconciliation.state != "no_data")
            .order_by(DailyReconciliation.day)
        )
    )


def test_settling_marks_only_the_last_day_and_holds_back_the_flag(session):
    owner = seed_owner(session)
    car = make_car(session, owner)
    add_pattern(session, owner, car, "GGG", start=DEC8)
    rebuild_all(session, owner, datetime(2026, 12, 10, 12))
    rows = day_rows(session, car)
    assert [r.settling for r in rows] == [False, False, True]
    assert rows[2].state == "gap" and rows[2].counts_for_persistence is True
    assert stored_flags(session) == []
    rebuild_all(session, owner, datetime(2026, 12, 11, 12))
    assert [r.settling for r in day_rows(session, car)] == [False, False, False]
    assert len(stored_flags(session)) == 1


def test_settling_days_zero_switches_it_off(session):
    owner = seed_owner(session)
    car = make_car(session, owner)
    add_pattern(session, owner, car, "GGG", start=DEC8)
    rebuild_all(session, owner, datetime(2026, 12, 10, 12), settings=replace(Settings(), settling_days=0))
    assert [r.settling for r in day_rows(session, car)] == [False, False, False]
    assert len(stored_flags(session)) == 1


def test_settling_days_two_marks_two_days(session):
    owner = seed_owner(session)
    car = make_car(session, owner)
    add_pattern(session, owner, car, "OGGG", start=DEC8)
    rebuild_all(session, owner, datetime(2026, 12, 11, 12), settings=replace(Settings(), settling_days=2))
    assert [r.settling for r in day_rows(session, car)] == [False, False, True, True]
    assert stored_flags(session) == []


def test_settling_day_shows_in_the_days_api(client, auth):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        car = make_car(s, owner)
        add_pattern(s, owner, car, "GGG", start=DEC8)
        s.commit()
        rebuild(s, owner.id, {car.id}, None, datetime(2026, 12, 10, 12), "data_changed")
        s.commit()
        car_id = car.id
    days = client.get(f"/vehicles/{car_id}/days", headers=auth).json()["days"]
    days = [d for d in days if d["state"] != "no_data"]
    assert [d["settling"] for d in days] == [False, False, True]
    assert days[2]["state"] == "gap" and days[2]["settling_label"] == "data may still arrive"
    assert days[0]["settling_label"] is None and "steady_ratio" in days[0]


def test_late_data_never_raises_or_withdraws_a_flag(session):
    owner = seed_owner(session)
    car = make_car(session, owner)
    add_pattern(session, owner, car, "GGS", start=DEC8)
    rebuild_all(session, owner, datetime(2026, 12, 10, 12))
    assert session.scalars(select(Flag)).all() == []
    noon = datetime(2026, 12, 10, 12)
    session.add(
        GpsTrip(owner_id=owner.id, vehicle_id=car.id, started_at=noon - timedelta(hours=4),
                ended_at=noon - timedelta(hours=3), distance_km=100, source="platform")
    )
    rebuild_all(session, owner, datetime(2026, 12, 10, 14))
    assert session.scalars(select(Flag)).all() == []
    assert day_rows(session, car)[2].state == "ok"


def test_an_unresolved_gap_flags_once_the_period_has_passed(session):
    owner = seed_owner(session)
    car = make_car(session, owner)
    add_pattern(session, owner, car, "GGS", start=DEC8)
    rebuild_all(session, owner, datetime(2026, 12, 10, 12))
    assert stored_flags(session) == []
    rebuild_all(session, owner, datetime(2026, 12, 11, 12))
    assert len(stored_flags(session)) == 1


def test_an_old_gap_is_never_settling(session):
    owner = seed_owner(session)
    car = make_car(session, owner)
    add_pattern(session, owner, car, "GGGOOOO", start=date(2026, 12, 1))
    rebuild_all(session, owner, datetime(2026, 12, 7, 12))
    rows = day_rows(session, car)
    assert [r.settling for r in rows] == [False] * 6 + [True]
    assert len(stored_flags(session)) == 1


def settling(u):
    u["settling"] = True
    return u


def test_settling_days_neither_count_nor_break_a_run():
    units = [unit(0, "gap", 12), unit(1, "gap", 12), settling(unit(2, "gap", 12)), unit(3, "gap", 12)]
    found = {e["kind"] for e in build_distance_flags(units, Settings(), units[-1]["day"])}
    assert "distance_persistent" in found
    units = [unit(0, "gap", 12), unit(1, "gap", 12), settling(unit(2, "ok", 0.0)), unit(3, "gap", 12)]
    found = {e["kind"] for e in build_distance_flags(units, Settings(), units[-1]["day"])}
    assert "distance_persistent" in found
    units = [unit(0, "gap", 12), unit(1, "gap", 12), settling(unit(2, "gap", 12))]
    assert build_distance_flags(units, Settings(), units[-1]["day"]) == []


def test_fleet_pass_still_reads_settling_days(session):
    from test_fleet import holds_of, seed_specs

    owner, cars = seed_specs(session, [("SSS", 0)] * 4 + [("GGG", 88.0)], now=datetime(2026, 11, 3, 12))
    assert len(holds_of(session)) == 12


def noisy(count, centre=88.0):
    return [centre + (i % 3) - 1 for i in range(count)]


def seed_proposed(session, gps=None, per_day=100.0, name="Seed Cabs"):
    owner = seed_owner(session, name)
    car = make_car(session, owner)
    add_days(session, owner, car, gps if gps is not None else noisy(27), per_day=per_day)
    rebuild_all(session, owner)
    return owner, car


def test_a_steady_twelve_percent_car_gets_a_proposal_and_keeps_its_flags(session):
    owner, car = seed_proposed(session)
    from app.models import SteadyRatio

    stored = session.scalars(select(SteadyRatio).where(SteadyRatio.vehicle_id == car.id)).one()
    assert stored.status == "proposed" and abs(stored.proposed_ratio - 0.12) < 0.005
    assert stored.days_used == 20
    flags = stored_flags(session, car)
    assert len(flags) == 1
    assert "confirm it" in flags[0].explanation and "12.0 percent" in flags[0].explanation
    assert flags[0].facts["steady_ratio_days"] == 20


def rows_for(count, ratio, **extra):
    base = date(2026, 11, 1)
    out = []
    for i in range(count):
        values = ratio[i] if isinstance(ratio, list) else ratio
        row = {
            "day": base + timedelta(days=i),
            "interval_index": None,
            "coverage": "all_movement",
            "counts_for_persistence": True,
            "odo_km": 100.0,
            "gps_km": 100.0 - values * 100.0,
            "unexplained_km": values * 100.0,
            "problem": "none",
        }
        row.update(extra)
        out.append(row)
    return out


LATEST = date(2026, 12, 30)


def test_ratio_statuses():
    settings = Settings()
    assert propose_ratio(rows_for(13, 0.12), settings, LATEST)["status"] == "insufficient"
    assert propose_ratio(rows_for(20, 0.02), settings, LATEST)["status"] == "none"
    assert propose_ratio(rows_for(20, 0.25), settings, LATEST)["status"] == "out_of_range"
    scattered = propose_ratio(rows_for(20, [0.0, 0.05, 0.10, 0.15, 0.20] * 4), settings, LATEST)
    assert scattered["status"] == "unstable"
    proposed = propose_ratio(rows_for(20, 0.12), settings, LATEST)
    assert proposed["status"] == "proposed" and proposed["proposed_ratio"] == 0.12


def test_lost_gps_and_paid_only_days_are_not_used():
    settings = Settings()
    lost = rows_for(5, 1.0, problem="tracker_offline", gps_km=0.0)
    paid = rows_for(5, 0.5, coverage="paid_only")
    short = rows_for(5, 0.9, problem="gps_shortfall", gps_km=10.0)
    clean = rows_for(20, 0.12)
    result = propose_ratio(clean + lost + paid + short, settings, LATEST)
    assert result["status"] == "proposed" and abs(result["proposed_ratio"] - 0.12) < 0.001
    assert result["days_used"] == 20


def test_recent_days_inside_the_lag_are_not_used():
    result = propose_ratio(rows_for(20, 0.12), Settings(), date(2026, 11, 20))
    assert result["days_used"] == 13 and result["status"] == "insufficient"


EARLY = START - timedelta(days=80)


def api_car(client, gps, per_day=100.0, registration="KA01AA0001", owner_name="A Cabs", start=START):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner).where(Owner.name == owner_name)).one()
        if s.scalars(select(TripSource).where(TripSource.owner_id == owner.id)).first() is None:
            s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        car = make_car(s, owner, registration)
        add_days(s, owner, car, gps, per_day=per_day, start=start)
        s.commit()
        rebuild(s, owner.id, {car.id}, None, datetime(2026, 12, 20, 9), "data_changed")
        s.commit()
        return car.id


def days_of(client, auth, car_id):
    rows = client.get(
        f"/vehicles/{car_id}/days", params={"from": "2026-06-01", "to": "2026-12-31"}, headers=auth
    ).json()["days"]
    return [r for r in rows if r["state"] != "no_data"]


def test_confirmation_applies_the_ratio_and_withdraws_the_old_flag(client, auth):
    car_id = api_car(client, noisy(27))
    assert client.post(f"/vehicles/{car_id}/steady-ratio", json={"ratio": 0.5}, headers=auth).status_code == 422
    before = client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json()
    assert len(before) == 2 and all(f["status"] != "withdrawn" for f in before)
    response = client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "normal for this car"}, headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "confirmed" and abs(body["confirmed_ratio"] - 0.12) < 0.005 and body["note"] == "normal for this car"
    rows = days_of(client, auth, car_id)
    assert all(r["steady_ratio"] == body["confirmed_ratio"] for r in rows)
    assert all(r["state"] == "ok" for r in rows)
    assert all(r["unexplained_km"] in (11.0, 12.0, 13.0) for r in rows)
    assert all(r["excess_km"] <= 1.0 for r in rows)
    flags = client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json()
    assert len(flags) == 2 and all(f["status"] == "withdrawn" for f in flags)
    assert all(f["withdrawn_reason"] == "data_changed" and "steady ratio" in f["withdrawn_note"] for f in flags)
    restored = client.delete(f"/vehicles/{car_id}/steady-ratio", headers=auth)
    assert restored.status_code == 200 and restored.json()["confirmed_ratio"] is None
    rows = days_of(client, auth, car_id)
    assert all(r["steady_ratio"] is None and r["state"] == "gap" for r in rows)
    flags = client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json()
    assert sorted(f["status"] for f in flags) == ["open", "open"] and all(f["raised_times"] == 2 for f in flags)


def test_confirm_without_a_proposal_is_409_and_delete_without_one_is_404(client, auth):
    car_id = api_car(client, [88.0] * 10)
    assert client.get(f"/vehicles/{car_id}/steady-ratio", headers=auth).json()["status"] == "insufficient"
    assert client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth).status_code == 409
    assert client.delete(f"/vehicles/{car_id}/steady-ratio", headers=auth).status_code == 404


def test_flag_text_says_a_ratio_is_applied(client, auth):
    car_id = api_car(client, noisy(27))
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = s.get(Vehicle, car_id)
        add_days(s, owner, car, [60.0, 60.0, 60.0], start=START + timedelta(days=27), first=3700.0, baseline=False)
        s.commit()
    client.post("/rebuild", headers=auth)
    flags = [f for f in client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json() if f["status"] != "withdrawn"]
    assert len(flags) == 1 and "confirmed steady difference of 12.0 percent" in flags[0]["explanation"]


def test_a_leak_on_top_of_the_ratio_is_a_gap_on_the_extra_only(client, auth):
    car_id = api_car(client, noisy(27))
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = s.get(Vehicle, car_id)
        add_days(s, owner, car, [68.0], start=START + timedelta(days=27), first=3700.0, baseline=False)
        s.commit()
    client.post("/rebuild", headers=auth)
    rows = days_of(client, auth, car_id)
    last = rows[-1]
    assert last["state"] == "gap" and last["unexplained_km"] == 32.0
    assert abs(last["excess_km"] - 20.0) < 0.5
    assert all(r["state"] == "ok" for r in rows[:-1])


def test_a_changed_ratio_is_reported_and_the_confirmed_one_stops_applying(client, auth):
    car_id = api_car(client, noisy(27), start=EARLY)
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = s.get(Vehicle, car_id)
        add_days(s, owner, car, [82.0] * 100, start=EARLY + timedelta(days=27), first=3700.0, baseline=False)
        s.commit()
    client.post("/rebuild", headers=auth)
    body = client.get(f"/vehicles/{car_id}/steady-ratio", headers=auth).json()
    assert body["status"] == "changed"
    assert abs(body["confirmed_ratio"] - 0.12) < 0.005 and abs(body["proposed_ratio"] - 0.18) < 0.005
    assert body["applying"] is False and body["review_state"] == "outside_band"
    rows = days_of(client, auth, car_id)
    assert all(r["steady_ratio"] is None for r in rows)
    assert client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth).json()["status"] == "confirmed"


def test_honest_seven_percent_car_is_flagged_by_the_cumulative_rule_until_confirmed(client, auth):
    car_id = api_car(client, [93.0] * 27)
    kinds = {f["kind"] for f in client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json()}
    assert "distance_cumulative" in kinds
    assert client.get(f"/vehicles/{car_id}/steady-ratio", headers=auth).json()["status"] == "proposed"
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    flags = client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json()
    assert flags and all(f["status"] == "withdrawn" for f in flags)


def test_a_drip_car_whose_own_seven_percent_is_confirmed_is_hidden(client, auth):
    car_id = api_car(client, [112.0] * 27, per_day=120.0)
    kinds = {f["kind"] for f in client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json()}
    assert "distance_cumulative" in kinds
    assert client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth).status_code == 200
    flags = client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json()
    assert all(f["status"] == "withdrawn" for f in flags)
    assert all(r["state"] == "ok" for r in days_of(client, auth, car_id))


def test_tolerance_is_the_larger_of_the_floor_and_the_share():
    def day_gap(odo, gps):
        days, _ = run([reading(at(1), 1000), reading(at(2), 1000 + odo)], [trip(at(2, 6), at(2, 7), gps)])
        return days[date(2026, 11, 2)]["state"]

    assert day_gap(400, 359) == "gap" and day_gap(400, 361) == "ok"
    assert day_gap(30, 24) == "gap" and day_gap(30, 25.1) == "ok"


def test_ratio_endpoints_are_owner_scoped(client, auth):
    car_id = api_car(client, noisy(27))
    other = make_owner(client, "B Cabs", "token-b")
    for call in (client.get, client.delete):
        assert call(f"/vehicles/{car_id}/steady-ratio", headers=other).status_code == 404
    assert client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=other).status_code == 404
    b_car = api_car(client, noisy(27), registration="KA02BB0001", owner_name="B Cabs")
    before = [(r["day"], r["state"], r["steady_ratio"]) for r in days_of(client, auth, car_id)]
    assert client.post(f"/vehicles/{b_car}/steady-ratio", json={"note": "checked"}, headers=other).status_code == 200
    after = [(r["day"], r["state"], r["steady_ratio"]) for r in days_of(client, auth, car_id)]
    assert before == after and all(item[2] is None for item in after)


def test_two_rebuilds_with_a_confirmation_give_identical_rows(client, auth):
    car_id = api_car(client, noisy(27))
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    first = days_of(client, auth, car_id)
    client.post("/rebuild", headers=auth)
    second = days_of(client, auth, car_id)
    assert first == second
    client.post("/rebuild", headers=auth)
    assert days_of(client, auth, car_id) == first


def test_settings_list_the_new_keys_and_cross_check_the_ratio_range(client, auth):
    items = {i["key"]: i for i in client.get("/settings", headers=auth).json()}
    keys = ("gps_lost_share", "settling_days", "steady_ratio_days", "steady_ratio_min",
            "steady_ratio_max", "steady_ratio_band", "steady_ratio_stable")
    ranges = {k: (items[k]["min"], items[k]["max"]) for k in keys}
    assert ranges == {
        "gps_lost_share": (0.05, 0.5), "settling_days": (0, 7), "steady_ratio_days": (7, 60),
        "steady_ratio_min": (0.01, 0.10), "steady_ratio_max": (0.05, 0.30),
        "steady_ratio_band": (0.01, 0.10), "steady_ratio_stable": (0.5, 1.0),
    }
    bad = client.put("/settings", json={"steady_ratio_min": 0.1, "steady_ratio_max": 0.05}, headers=auth)
    assert bad.status_code == 422 and "steady_ratio_min must be less than steady_ratio_max" in bad.json()["errors"][0]["message"]
    assert client.put("/settings", json={"settling_days": 8}, headers=auth).status_code == 422


def steady_of(client, auth, car_id):
    return client.get(f"/vehicles/{car_id}/steady-ratio", headers=auth).json()


def set_confirmed_at(client, car_id, moment, reviewed=None):
    with client.session_factory() as s:
        from app.models import SteadyRatioConfirmation

        row = s.scalars(select(SteadyRatioConfirmation).where(SteadyRatioConfirmation.vehicle_id == car_id)).one()
        row.confirmed_at = moment
        row.reviewed_at = reviewed
        s.commit()


def rebuild_at(client, car_id, now):
    with client.session_factory() as s:
        car = s.get(Vehicle, car_id)
        rebuild(s, car.owner_id, {car_id}, None, now, "data_changed")
        s.commit()


def test_i2_ignored_km_a_week_is_shown_before_and_after_confirming(client, auth):
    car_id = api_car(client, noisy(27))
    before = steady_of(client, auth, car_id)
    assert before["proposed_ignored_km_week"] == 84.0 and before["ignored_km_week"] is None
    assert before["review_state"] == "none" and before["reviewed_at"] is None
    assert client.post(f"/vehicles/{car_id}/steady-ratio", json={"ratio": 0.5}, headers=auth).status_code == 422
    after = client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth).json()
    assert after["ignored_km_week"] == 84.0 and after["review_state"] == "ok"


def test_i2_review_becomes_due_at_the_review_days_and_the_ratio_still_applies(client, auth):
    car_id = api_car(client, noisy(27))
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    confirmed = datetime(2026, 12, 1, 9)
    set_confirmed_at(client, car_id, confirmed)
    rebuild_at(client, car_id, confirmed + timedelta(days=60) - timedelta(minutes=1))
    assert steady_of(client, auth, car_id)["review_state"] == "ok"
    rebuild_at(client, car_id, confirmed + timedelta(days=60))
    assert steady_of(client, auth, car_id)["review_state"] == "due"
    rows = days_of(client, auth, car_id)
    assert all(r["steady_ratio"] is not None and r["state"] == "ok" for r in rows)
    body = client.get("/fleet/report", headers=auth).json()
    car = body["cars"][0]
    assert car["steady_ratio"]["review_state"] == "due" and car["steady_ratio"]["ignored_km_week"] == 84.0
    assert car["steady_ratio"]["confirmed_at"] == confirmed.isoformat()
    assert body["checks"]["ratio_reviews_due"] == [car_id]


def test_i2_a_review_resets_the_clock_and_changes_no_number(client, auth):
    car_id = api_car(client, noisy(27))
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    assert client.post(f"/vehicles/{car_id}/steady-ratio/review", json={"note": "checked"}, headers=auth).status_code == 409
    set_confirmed_at(client, car_id, now_ist() - timedelta(days=65))
    client.post("/rebuild", headers=auth)
    due = steady_of(client, auth, car_id)
    assert due["review_state"] == "due"
    reviewed = client.post(f"/vehicles/{car_id}/steady-ratio/review", json={"note": "still right"}, headers=auth)
    assert reviewed.status_code == 200
    body = reviewed.json()
    assert body["review_state"] == "ok" and body["reviewed_at"] is not None
    assert body["confirmed_ratio"] == due["confirmed_ratio"] and body["ignored_km_week"] == due["ignored_km_week"]
    assert client.post(f"/vehicles/{car_id}/steady-ratio/review", json={"note": "checked"}, headers=auth).status_code == 409
    other = make_owner(client, "B Cabs", "token-b")
    assert client.post(f"/vehicles/{car_id}/steady-ratio/review", json={"note": "checked"}, headers=other).status_code == 404


def test_i2_a_moved_ratio_is_outside_the_band_at_once(client, auth):
    car_id = api_car(client, noisy(27), start=EARLY)
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = s.get(Vehicle, car_id)
        add_days(s, owner, car, [80.0] * 100, start=EARLY + timedelta(days=27), first=3700.0, baseline=False)
        s.commit()
    client.post("/rebuild", headers=auth)
    assert steady_of(client, auth, car_id)["review_state"] == "outside_band"
    refused = client.post(f"/vehicles/{car_id}/steady-ratio/review", json={"note": "checked"}, headers=auth)
    assert refused.status_code == 409
    assert refused.json()["detail"]["sentence"].endswith("moved: confirm the new figure or remove the old one. Nothing was changed.")
    assert client.get("/fleet/report", headers=auth).json()["checks"]["ratio_reviews_due"] == [car_id]
    confirmed = client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth).json()
    assert confirmed["status"] == "confirmed" and confirmed["review_state"] == "ok"
    removed = client.delete(f"/vehicles/{car_id}/steady-ratio", headers=auth).json()
    assert removed["review_state"] == "none" and removed["ignored_km_week"] is None


def test_i2_a_proposal_that_is_no_longer_offered_is_outside_the_band(client, auth):
    car_id = api_car(client, noisy(27), start=EARLY)
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = s.get(Vehicle, car_id)
        scattered = [100.0, 95.0, 90.0, 85.0, 80.0] * 8
        add_days(s, owner, car, scattered, start=EARLY + timedelta(days=27), first=3700.0, baseline=False)
        s.commit()
    client.post("/rebuild", headers=auth)
    body = steady_of(client, auth, car_id)
    assert body["status"] == "changed" and body["proposed_ratio"] is None
    assert body["review_state"] == "outside_band"


def test_i2_flag_text_states_the_km_a_week_taken_off_and_a_due_review(client, auth):
    from test_flagging import fact_numbers, numbers

    car_id = api_car(client, noisy(27))
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = s.get(Vehicle, car_id)
        add_days(s, owner, car, [60.0, 60.0, 60.0], start=START + timedelta(days=27), first=3700.0, baseline=False)
        s.commit()
    client.post("/rebuild", headers=auth)

    def live():
        rows = client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json()
        return [f for f in rows if f["status"] != "withdrawn"][0]

    flag = live()
    assert "This takes off about 84.0 km a week." in flag["explanation"]
    assert "due for review" not in flag["explanation"]
    set_confirmed_at(client, car_id, now_ist() - timedelta(days=65))
    client.post("/rebuild", headers=auth)
    flag = live()
    assert "The confirmed ratio is due for review and stops applying on" in flag["explanation"]
    detail = client.get(f"/flags/{flag['id']}", headers=auth).json()
    assert numbers(detail["explanation"]) <= fact_numbers(detail["facts"])


def test_i2_proposal_text_states_the_km_a_week_it_would_take_off(client, auth):
    car_id = api_car(client, noisy(27))
    rows = client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json()
    assert any("Confirming it would take off about 84.0 km a week." in f["explanation"] for f in rows)


def test_i2_the_two_new_settings_have_ranges(client, auth):
    items = {i["key"]: i for i in client.get("/settings", headers=auth).json()}
    assert (items["ratio_review_days"]["min"], items["ratio_review_days"]["max"]) == (14, 365)
    assert (items["ratio_ignore_days"]["min"], items["ratio_ignore_days"]["max"]) == (7, 90)
    bad = client.put("/settings", json={"ratio_review_days": 5, "ratio_ignore_days": 120}, headers=auth)
    assert bad.status_code == 422 and len(bad.json()["errors"]) == 2


def test_i2_two_rebuilds_give_the_same_review_figures(client, auth):
    car_id = api_car(client, noisy(27))
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    first = steady_of(client, auth, car_id)
    client.post("/rebuild", headers=auth)
    assert steady_of(client, auth, car_id) == first
