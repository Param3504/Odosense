import json
from dataclasses import replace
from datetime import datetime, timedelta

from sqlalchemy import func, select

from app.config import Settings
from app.db import Base
from app.models import (
    DailyReconciliation,
    EnergyEvent,
    EnergyEventResult,
    EnergyWindow,
    Flag,
    GpsTrip,
    OdometerReading,
    Owner,
    TripSource,
    Vehicle,
)
from app.services.flags import run_flag_pass
from app.services.rebuild import rebuild
from test_checked import window_row
from test_energy import add_event
from test_fleet import CHECK_START, add_series, outage_series
from test_flagging import START, add_pattern, fact_numbers, numbers
from test_ratio import api_car, make_car, noisy
from shownless import plain
from test_upload import auth, make_owner

NOW = datetime(2026, 12, 1, 9)


def build(client, specs, coverage="all_movement", now=NOW, settings=None, start=START, owner_name="A Cabs"):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner).where(Owner.name == owner_name)).one()
        if s.scalars(select(TripSource).where(TripSource.owner_id == owner.id)).first() is None:
            s.add(TripSource(owner_id=owner.id, name="platform", coverage=coverage))
        cars = []
        count = len(list(s.scalars(select(Vehicle).where(Vehicle.owner_id == owner.id))))
        for i, spec in enumerate(specs):
            car = make_car(s, owner, f"KA{owner.id:02d}AA{count + i + 1:04d}")
            cars.append(car)
            letters, extra = spec if isinstance(spec, tuple) else (spec, None)
            add_pattern(s, owner, car, letters, start=start)
            if extra:
                extra(s, owner, car)
        s.commit()
        rebuild(s, owner.id, {c.id for c in cars}, None, now, "data_changed", settings=settings)
        s.commit()
        return [c.id for c in cars]


def report(client, auth, **params):
    response = client.get("/fleet/report", params=params, headers=auth)
    assert response.status_code == 200
    return response.json()


def two_fills_without_distance(session, owner, car):
    add_event(session, owner, car, datetime(2026, 11, 2, 13), 20, odo=1200)
    add_event(session, owner, car, datetime(2026, 11, 2, 14), 20, odo=1200)


def test_flagged_cars_come_first_with_figures_and_no_driver_field(client, auth):
    ids = build(client, ["OOO", ("OOO", two_fills_without_distance), "GGG"])
    body = report(client, auth)
    assert body["week_start"] == "2026-10-28" and body["week_end"] == "2026-11-03"
    order = [c["vehicle_id"] for c in body["cars"]]
    assert order[:2] == [ids[1], ids[2]] or order[:2] == [ids[2], ids[1]]
    assert order[2] == ids[0]
    by_id = {c["vehicle_id"]: c for c in body["cars"]}
    assert by_id[ids[2]]["flagged"] and by_id[ids[2]]["unexplained_km"] == 36.0
    assert by_id[ids[2]]["unexplained_energy"] is None
    assert by_id[ids[1]]["unexplained_energy"] == {"value": 20.0, "value_shown": "20.00", "unit": "litre"}
    clean = by_id[ids[0]]
    assert clean["flagged"] is False and clean["flags"] == [] and clean["unexplained_km"] is None
    assert clean["state_counts"]["ok"] == 3 and clean["sources"] == {"trips": ["platform"], "odometer": "manual"}
    assert set(clean["state_counts"]) >= {"ok", "gap", "problem", "no_data", "interval", "energy_pending", "calibrating"}
    assert "driver" not in json.dumps(body).lower()


def test_every_number_in_wording_comes_from_facts_or_stored_counts(client, auth):
    build(client, [("OOO", two_fills_without_distance), "GGGGGG"] + ["SSS"] * 5)
    body = report(client, auth)
    assert body["notices"]
    for notice in body["notices"]:
        allowed = {float(notice["cars_affected"]), float(notice["cars_assessed"]), float(notice["run_days"])}
        assert numbers(notice["message"]) <= allowed
    ids = [f["id"] for car in body["cars"] for f in car["flags"] + car["held"]]
    assert len(ids) >= 5
    for flag_id in ids:
        detail = client.get(f"/flags/{flag_id}", headers=auth).json()
        assert numbers(detail["explanation"]) <= fact_numbers(detail["facts"])


def test_steady_ratio_wording_numbers_are_in_the_facts(client, auth):
    car_id = api_car(client, noisy(27))
    flags = client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json()
    assert flags
    for flag in flags:
        detail = client.get(f"/flags/{flag['id']}", headers=auth).json()
        assert numbers(detail["explanation"]) <= fact_numbers(detail["facts"])
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    assert numbers(report(client, auth)["cars"][0]["steady_ratio"]["applied_text"]) == {12.0}


def test_flag_detail_paid_only_wording_and_held_flags_under_the_notice(client, auth):
    settings = replace(Settings(), calibration_days=7, baseline_lag_days=0)
    ids = build(client, ["OOOOOOOGGG"], coverage="paid_only", settings=settings)
    flag = client.get("/flags", params={"vehicle_id": ids[0]}, headers=auth).json()[0]
    detail = client.get(f"/flags/{flag['id']}", headers=auth).json()
    assert "empty running" in detail["explanation"] and len(detail["evidence_days"]) == 3


def test_held_flags_are_listed_under_their_notice(client, auth):
    ids = build(client, ["SSS"] * 4 + ["GGG"])
    assert client.put("/settings", json={"notice_standing_days": 2}, headers=auth).status_code == 200
    body = report(client, auth)
    assert [n["kind"] for n in body["notices"]] == ["notice"] * 3
    assert [n["run_days"] for n in body["notices"]] == [1, 2, 3]
    assert [n["standing"] for n in body["notices"]] == [False, True, True]
    held = {f["id"] for c in body["cars"] for f in c["held"]}
    assert len(held) == 4
    assert set(body["notices"][-1]["held_flags"]) == held
    for car in body["cars"]:
        assert not any(f["suppressed_by_notice"] for f in car["flags"])
        for flag in car["held"]:
            assert flag["held_label"] == "GPS missing or very low"
    own = next(c for c in body["cars"] if c["vehicle_id"] == ids[4])
    assert own["flagged"] and own["held"] == []
    assert body["cars"][0]["vehicle_id"] == ids[4]


def test_report_carries_settings_rebuild_time_withdrawn_flags_and_settling(client, auth):
    build(client, ["GGG"], now=datetime(2026, 12, 10, 12), start=datetime(2026, 12, 8).date())
    body = report(client, auth)
    assert body["rebuilt_at"] == "2026-12-10T12:00:00"
    car = body["cars"][0]
    assert car["settling_days"] == 1 and car["settling_label"] == "data may still arrive"
    assert car["flags"] == [] and car["steady_ratio"]["status"] == "insufficient"
    keys = {i["key"] for i in body["settings_in_force"]}
    assert {"tol_abs_km", "tol_pct", "persistence_days", "window_days", "gps_lost_share", "settling_days",
            "steady_ratio_days", "steady_ratio_min", "steady_ratio_max", "steady_ratio_band",
            "steady_ratio_stable"} <= keys
    assert all(i["overridden"] is False for i in body["settings_in_force"])
    client.put("/settings", json={"tol_abs_km": 7, "note": "checked"}, headers=auth)
    items = {i["key"]: i for i in report(client, auth)["settings_in_force"]}
    assert items["tol_abs_km"]["value"] == 7 and items["tol_abs_km"]["overridden"] is True


def test_withdrawn_flags_of_the_week_carry_reason_and_note(client, auth):
    car_id = api_car(client, noisy(27))
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    body = report(client, auth, end="2026-11-27")
    car = body["cars"][0]
    assert car["flags"] == [] and len(car["withdrawn"]) == 2
    assert all(w["withdrawn_reason"] == "data_changed" and "steady ratio" in w["withdrawn_note"] for w in car["withdrawn"])
    assert car["steady_ratio"]["status"] == "confirmed" and "12.0 percent" in car["steady_ratio"]["applied_text"]
    assert body["rebuilt_at"] is not None
    assert car["sources"]["trips"] == ["platform"]


def test_report_is_owner_scoped_and_needs_a_token(client, auth):
    build(client, ["GGG"])
    other = make_owner(client, "B Cabs", "token-b")
    assert client.get("/fleet/report").status_code == 401
    assert client.get("/fleet/report", headers=other).json()["cars"] == []
    flag_id = client.get("/flags", headers=auth).json()[0]["id"]
    assert client.get(f"/flags/{flag_id}", headers=other).status_code == 404
    build(client, ["OOO"], owner_name="B Cabs")
    mine = {c["registration"] for c in report(client, auth)["cars"]}
    theirs = {c["registration"] for c in report(client, other)["cars"]}
    assert mine and theirs and not (mine & theirs)


def test_checks_block_says_unchecked_only_where_the_data_say_so(client, auth):
    ids = build(client, ["OOO", "OOO"])
    body = report(client, auth)
    checks = {c["vehicle_id"]: c for c in body["checks"]["capacity"]}
    assert checks[ids[0]]["capacity_recorded"] is False and checks[ids[0]]["status"] == "unchecked"
    assert body["checks"]["shared_meters"] == "unchecked"
    client.patch(f"/vehicles/{ids[0]}", json={"capacity_qty": 40}, headers=auth)
    body = report(client, auth)
    checks = {c["vehicle_id"]: c for c in body["checks"]["capacity"]}
    assert checks[ids[0]]["capacity_recorded"] is True and checks[ids[0]]["status"] == "checked"
    assert checks[ids[1]]["status"] == "unchecked"
    cars = {c["vehicle_id"]: c for c in body["cars"]}
    assert cars[ids[0]]["capacity_recorded"] is True


def test_empty_report_and_explicit_end(client, auth):
    body = report(client, auth)
    assert body["cars"] == [] and body["week_start"] is None
    build(client, ["GGGGGG"])
    early = report(client, auth, end="2026-11-03")
    assert early["week_end"] == "2026-11-03" and early["cars"][0]["flags"][0]["first_as_of"] == "2026-11-03"


def held_high_fleet(client):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        s.flush()
        series_list = [outage_series(10, 100.0)] * 3 + [outage_series(10, 300.0), [(100.0, 100.0)] * 13]
        cars = []
        for i, series in enumerate(series_list):
            car = Vehicle(owner_id=owner.id, registration=f"KA01AA00{i + 1:02d}", model="Dzire",
                          energy_type="petrol", baseline_efficiency=18, efficiency_unit="km/l")
            s.add(car)
            s.flush()
            cars.append(car)
            add_series(s, owner, car, series)
        s.commit()
        rebuild(s, owner.id, {c.id for c in cars}, None, datetime(2026, 12, 20, 9), "data_changed")
        s.commit()
        return [c.id for c in cars]


def named(block):
    return [(c["vehicle_id"], c["registration"]) for c in block["cars"]]


def test_j1_headline_names_flagged_and_watched_cars_in_report_order(client, auth):
    ids = build(client, ["O" * 21, "O" * 18 + "GGG", "GGO" * 7, "G" * 21])
    body = report(client, auth)
    head = body["headline"]
    flagged = [c for c in body["cars"] if c["flagged"]]
    watched = [c for c in body["cars"] if c["watch"] and not c["flagged"]]
    assert head["cars_flagged"]["count"] == len(flagged) == 2
    assert named(head["cars_flagged"]) == [(c["vehicle_id"], c["registration"]) for c in flagged]
    assert head["cars_watched"]["count"] == len(watched) == 1
    assert named(head["cars_watched"]) == [(c["vehicle_id"], c["registration"]) for c in watched]
    assert watched[0]["vehicle_id"] == ids[2]
    assert not {c["vehicle_id"] for c in flagged} & {c["vehicle_id"] for c in watched}
    assert head["held_odometer_high"] == {"count": 0, "cars": [], "period_text": "this week"}
    assert head["week_start"] == body["week_start"] and head["week_end"] == body["week_end"]
    assert head["rebuilt_at"] == body["rebuilt_at"] and head["estimated_value_total"] is None
    assert head["standing_notices"] == 0
    assert "driver" not in json.dumps(body).lower()


def test_j1_headline_lists_a_held_high_odometer_car_that_is_not_flagged(client, auth):
    ids = held_high_fleet(client)
    body = report(client, auth)
    head = body["headline"]
    assert named(head["held_odometer_high"]) == [(ids[3], "KA01AA0004")]
    assert head["held_odometer_high"]["count"] == 1
    assert head["cars_flagged"]["count"] == 0 and ids[3] not in {c["vehicle_id"] for c in head["cars_flagged"]["cars"]}
    assert [n["standing"] for n in body["notices"] if n["kind"] == "notice"].count(True) == head["standing_notices"]
    assert "driver" not in json.dumps(body).lower()


def test_j1_standing_notices_are_counted_for_the_week(client, auth):
    build(client, ["SSS"] * 4 + ["GGG"])
    client.put("/settings", json={"notice_standing_days": 2}, headers=auth)
    body = report(client, auth)
    assert body["headline"]["standing_notices"] == 2


def test_j1_evidence_days_are_the_stored_day_rows_newest_first(client, auth):
    ids = build(client, ["OOGGGGG"])
    car = report(client, auth)["cars"][0]
    flag = next(f for f in car["flags"] if f["kind"] == "distance_persistent")
    evidence = flag["evidence"]
    assert evidence["total_days"] == len(flag["evidence_days"]) == 5 and evidence["truncated"] is False
    assert evidence["windows"] == [] and evidence["events"] == []
    days = [d["day"] for d in evidence["days"]]
    assert days == sorted(flag["evidence_days"], reverse=True)
    with client.session_factory() as s:
        stored = {r.day.isoformat(): r for r in s.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id == ids[0]))}
    for entry in evidence["days"]:
        row = stored[entry["day"]]
        assert plain(entry) == {
            "day": entry["day"],
            "odo_km": row.odo_km,
            "gps_km": row.gps_km,
            "unexplained_km": row.unexplained_km,
            "excess_km": row.excess_km,
            "state": row.state,
            "problem": row.problem,
            "reason": row.reason,
        }
    assert all(entry["state"] == "gap" for entry in evidence["days"])


def test_j1_evidence_is_cut_at_60_days_and_says_so(client, auth):
    build(client, ["G" * 70], now=datetime(2027, 2, 1, 9))
    car = report(client, auth, end="2027-01-09")["cars"][0]
    flag = next(f for f in car["flags"] if f["kind"] == "distance_persistent")
    evidence = flag["evidence"]
    assert evidence["total_days"] == 70 and evidence["truncated"] is True and len(evidence["days"]) == 60
    assert evidence["days"][0]["day"] == "2027-01-09" and evidence["days"][-1]["day"] == "2026-11-11"


def test_j1_an_energy_flag_carries_windows_with_units_and_held_events_carry_events(client, auth):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = Vehicle(owner_id=owner.id, registration="KA01AA0009", model="Dzire", energy_type="petrol",
                      baseline_efficiency=18, efficiency_unit="km/l")
        s.add(car)
        s.flush()
        s.add_all([window_row(owner.id, car.id, 27, 6.0), window_row(owner.id, car.id, 29, 6.0)])
        event = EnergyEvent(owner_id=owner.id, vehicle_id=car.id, occurred_at=datetime(2026, 11, 29, 13),
                            event_type="refuel", energy_type="petrol", is_full=True, quantity=80.0,
                            unit="litre", odometer_km=None, source="manual")
        s.add(event)
        s.flush()
        s.add(EnergyEventResult(owner_id=owner.id, vehicle_id=car.id, energy_event_id=event.id, window_id=None,
                                quantity_used=80.0, unit="litre", held=True, held_reason="over_capacity",
                                capacity_effective_qty=40.0))
        s.flush()
        run_flag_pass(s, owner.id, Settings(), datetime(2026, 11, 30).date(), datetime(2026, 12, 1), "data_changed", None, False)
        s.commit()
        event_id = event.id
    body = report(client, auth, end="2026-11-30")
    flags = {f["kind"]: f for f in body["cars"][0]["flags"]}
    gap = flags["energy_gap"]["evidence"]
    assert len(gap["windows"]) == 2 and gap["events"] == []
    for window in gap["windows"]:
        assert window["unit"] == "litre" and window["gap_qty"] == 6.0 and window["state"] == "gap"
        assert {k for k in window if not k.endswith("_shown")} == {"id", "energy_type", "unit", "opened_at", "closed_at", "used_qty", "expected_qty",
                               "gap_qty", "gap_pct", "distance_km", "uncertainty_km", "state", "reason", "is_estimate",
                                   "less_certain_reason"}
    held = flags["energy_event_held"]["evidence"]
    assert plain(held["events"]) == [
        {"id": event_id, "occurred_at": "2026-11-29T13:00:00", "quantity": 80.0, "unit": "litre", "reason": "over_capacity"}
    ]


def test_j1_held_and_withdrawn_flags_carry_evidence(client, auth):
    ids = held_high_fleet(client)
    held = [f for c in report(client, auth)["cars"] if c["vehicle_id"] == ids[3] for f in c["held"]]
    assert held and all(f["suppressed_by_notice"] and f["evidence"]["total_days"] >= 1 for f in held)
    assert any(f["evidence"]["days"] for f in held)


def test_j1_withdrawn_rows_carry_reason_and_evidence(client, auth):
    car_id = api_car(client, noisy(27))
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    car = report(client, auth, end="2026-11-27")["cars"][0]
    assert car["withdrawn"]
    for row in car["withdrawn"]:
        assert row["withdrawn_reason"] == "data_changed"
        assert row["evidence"]["total_days"] >= 1 and row["evidence"]["days"]


def test_j1_an_empty_report_has_a_zero_headline_and_owners_do_not_mix(client, auth):
    body = report(client, auth)
    head = body["headline"]
    assert head["cars_flagged"] == {"count": 0, "cars": [], "period_text": "this week"} and head["cars_watched"] == {"count": 0, "cars": [], "period_text": "this week"}
    assert head["held_odometer_high"] == {"count": 0, "cars": [], "period_text": "this week"} and head["standing_notices"] == 0
    build(client, ["GGG"])
    other = make_owner(client, "B Cabs", "token-b")
    build(client, ["GGG", "OOO"], owner_name="B Cabs")
    mine = report(client, auth)["headline"]["cars_flagged"]
    theirs = report(client, other)["headline"]["cars_flagged"]
    assert mine["count"] == 1 and theirs["count"] == 1
    assert not {c["vehicle_id"] for c in mine["cars"]} & {c["vehicle_id"] for c in theirs["cars"]}
    assert report(client, make_owner(client, "C Cabs", "token-c"))["headline"]["cars_flagged"]["count"] == 0


def test_j1_reading_the_report_writes_nothing(client, auth):
    build(client, ["GGG", "GGO" * 7, ("OOO", two_fills_without_distance)])

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    first = report(client, auth)
    second = report(client, auth)
    assert counts() == before
    assert first == second


def extend_series(session, owner, car, series, offset, first):
    total = first
    for i, (odo, gps) in enumerate(series):
        noon = datetime.combine(CHECK_START + timedelta(days=offset + i), datetime.min.time()) + timedelta(hours=12)
        total += odo
        session.add(OdometerReading(owner_id=owner.id, vehicle_id=car.id, recorded_at=noon, reading_km=total))
        if gps:
            session.add(
                GpsTrip(
                    owner_id=owner.id,
                    vehicle_id=car.id,
                    started_at=noon - timedelta(hours=4),
                    ended_at=noon - timedelta(hours=3),
                    distance_km=gps,
                    source="platform",
                )
            )
    session.flush()


def mixed_fleet(client, first, others, count=4):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        s.flush()
        cars = []
        for i, series in enumerate([first] + [others] * count):
            car = Vehicle(owner_id=owner.id, registration=f"KA01AA00{i + 1:02d}", model="Dzire",
                          energy_type="petrol", baseline_efficiency=18, efficiency_unit="km/l")
            s.add(car)
            s.flush()
            cars.append(car)
            add_series(s, owner, car, series)
        s.commit()
        rebuild(s, owner.id, {c.id for c in cars}, None, datetime(2026, 12, 30, 9), "data_changed")
        s.commit()
        return [c.id for c in cars]


def add_more(client, ids, series_by_car, offset):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        for car_id, series in zip(ids, series_by_car):
            car = s.get(Vehicle, car_id)
            last = s.scalars(
                select(OdometerReading.reading_km)
                .where(OdometerReading.vehicle_id == car_id)
                .order_by(OdometerReading.recorded_at.desc())
            ).first()
            extend_series(s, owner, car, series, offset, last)
        s.commit()
        rebuild(s, owner.id, set(ids), None, datetime(2026, 12, 30, 9), "data_changed")
        s.commit()


def watch_then_outage():
    car = [(100.0, 93.0)] * 18 + [(100.0, 0.0)] * 3 + [(100.0, 85.0)] * 2
    others = [(100.0, 100.0)] * 18 + [(100.0, 0.0)] * 5
    return car, others


def test_j3_5_a_watch_row_reappears_when_its_notice_ends(client, auth):
    car, others = watch_then_outage()
    ids = mixed_fleet(client, car, others)
    assert client.put("/settings", json={"cum_min_units": 3}, headers=auth).status_code == 200
    during = report(client, auth)
    first = next(c for c in during["cars"] if c["vehicle_id"] == ids[0])
    assert [f["kind"] for f in first["held"]] == ["distance_persistent"]
    assert [w for w in first["watch"] if w["status"] == "open"] == []
    add_more(client, ids, [[(100.0, 93.0)] * 6] + [[(100.0, 100.0)] * 6] * 4, 23)
    after = report(client, auth, end="2026-11-29")
    first = next(c for c in after["cars"] if c["vehicle_id"] == ids[0])
    assert first["held"] and first["held"][0]["suppressed_by_notice"]
    open_rows = [w for w in first["watch"] if w["status"] == "open"]
    assert [w["kind"] for w in open_rows] == ["distance_cumulative"]
    assert open_rows[0]["running_km"] is not None and open_rows[0]["running_km"] > 0
    assert first["flagged"] is False
    assert ids[0] in {c["vehicle_id"] for c in after["headline"]["cars_watched"]["cars"]}
    with client.session_factory() as s:
        statuses = {f.status for f in s.scalars(select(Flag).where(Flag.vehicle_id == ids[0], Flag.kind == "distance_persistent"))}
    assert statuses == {"ended"}


def test_j3_1_a_held_only_car_is_under_held_and_not_under_flags(client, auth):
    ids = held_high_fleet(client)
    body = report(client, auth)
    head = body["headline"]
    by_id = {c["vehicle_id"]: c for c in body["cars"]}
    for car_id in ids[:4]:
        car = by_id[car_id]
        assert car["flags"] == [] and car["flagged"] is False
        assert car["held"] and all(f["held_label"] == "GPS missing or very low" and f["evidence"]["total_days"] >= 1 for f in car["held"])
        assert all(f["suppressed_by_notice"] for f in car["held"])
    assert head["cars_flagged"]["count"] == sum(1 for c in body["cars"] if c["flags"]) == 0
    assert head["cars_held"]["count"] == sum(1 for c in body["cars"] if c["held"]) == 4
    assert named(head["cars_held"]) == [(c["vehicle_id"], c["registration"]) for c in body["cars"] if c["held"]]
    assert by_id[ids[4]]["held"] == []
    assert body["cars_flagged"] == head["cars_flagged"]["count"]
    assert "driver" not in json.dumps(body).lower()


def test_j3_2_a_car_can_be_flagged_and_held_at_once(client, auth):
    car = [(100.0, 100.0)] * 4 + [(100.0, 88.0)] * 4 + [(100.0, 100.0)] + [(100.0, 0.0)] * 3
    others = [(100.0, 100.0)] * 9 + [(100.0, 0.0)] * 3
    ids = mixed_fleet(client, car, others)
    body = report(client, auth)
    first = next(c for c in body["cars"] if c["vehicle_id"] == ids[0])
    assert len(first["flags"]) == 1 and len(first["held"]) == 1
    assert first["flags"][0]["suppressed_by_notice"] is False and first["held"][0]["suppressed_by_notice"] is True
    head = body["headline"]
    assert ids[0] in {c["vehicle_id"] for c in head["cars_flagged"]["cars"]}
    assert ids[0] in {c["vehicle_id"] for c in head["cars_held"]["cars"]}
    assert head["cars_flagged"]["count"] == 1 and head["cars_held"]["count"] == 5
    assert body["cars"][0]["vehicle_id"] == ids[0]


def long_cars(client, gps_by_car):
    ids = []
    for i, gps in enumerate(gps_by_car):
        ids.append(api_car(client, gps, registration=f"KA01AA00{i + 1:02d}"))
    return ids


def test_j3_3_a_long_running_watch_row_is_stored_and_listed(client, auth):
    ids = long_cars(client, [[93.0] * 30, [92.0] * 30])
    body = report(client, auth)
    head = body["headline"]
    by_id = {c["vehicle_id"]: c for c in body["cars"]}
    long_row = by_id[ids[0]]["watch"][0]
    assert long_row["weeks_building"] == 3 and long_row["long_running"] is True
    with client.session_factory() as s:
        facts = s.get(Flag, long_row["id"]).facts
    assert facts["weeks_building"] == 3 and facts["long_running"] is True and facts["calendar_days"] == 25
    listed = head["long_running_watch"]
    assert [r["vehicle_id"] for r in listed] == [ids[1], ids[0]]
    for row in listed:
        assert set(plain(row)) == {"vehicle_id", "registration", "flag_id", "running_km", "weeks_building", "building_days"}
    assert listed[0]["running_km"] > listed[1]["running_km"]
    assert plain(listed[1]) == {
        "vehicle_id": ids[0],
        "registration": "KA01AA0001",
        "flag_id": long_row["id"],
        "running_km": long_row["running_km"],
        "weeks_building": 3,
        "building_days": long_row["building_days"],
    }
    assert "driver" not in json.dumps(body).lower()


def test_j3_3_a_short_watch_row_is_not_long_running_and_not_listed(client, auth):
    ids = long_cars(client, [[93.0] * 16])
    body = report(client, auth)
    row = body["cars"][0]["watch"][0]
    assert row["long_running"] is False and row["weeks_building"] == 1
    with client.session_factory() as s:
        facts = s.get(Flag, row["id"]).facts
    assert facts["weeks_building"] == 1 and facts["long_running"] is False
    assert body["headline"]["long_running_watch"] == []
    assert [c["vehicle_id"] for c in body["headline"]["cars_watched"]["cars"]] == ids


def test_j3_4_a_long_running_watch_car_is_watched_and_not_flagged(client, auth):
    ids = long_cars(client, [[93.0] * 30])
    body = report(client, auth)
    head = body["headline"]
    assert head["cars_flagged"]["count"] == 0
    assert [c["vehicle_id"] for c in head["cars_watched"]["cars"]] == ids
    assert [r["vehicle_id"] for r in head["long_running_watch"]] == ids


def test_j3_no_long_running_rows_gives_an_empty_list(client, auth):
    assert report(client, auth)["headline"]["long_running_watch"] == []
    build(client, ["OOO"])
    assert report(client, auth)["headline"]["long_running_watch"] == []


def test_j3_6_a_held_persistent_flag_names_the_building_gap_from_its_facts(client, auth):
    car, others = watch_then_outage()
    ids = mixed_fleet(client, car, others)
    assert client.put("/settings", json={"cum_min_units": 3}, headers=auth).status_code == 200
    body = report(client, auth)
    first = next(c for c in body["cars"] if c["vehicle_id"] == ids[0])
    flag = first["held"][0]
    detail = client.get(f"/flags/{flag['id']}", headers=auth).json()
    assert "small gap was also building on these days: " in detail["explanation"]
    assert detail["facts"]["building_gap_km"] > 0
    assert numbers(detail["explanation"]) <= fact_numbers(detail["facts"])


def test_j3_7_a_watch_row_under_an_open_unheld_persistent_flag_stays_hidden(client, auth):
    ids = build(client, ["OOOOOOOO" + "G" * 8])
    body = report(client, auth)
    car = body["cars"][0]
    assert [f["kind"] for f in car["flags"]] == ["distance_persistent"]
    with client.session_factory() as s:
        rows = list(s.scalars(select(Flag).where(Flag.vehicle_id == ids[0])))
    persistent = [f for f in rows if f.kind == "distance_persistent"]
    assert persistent[0].status == "open" and persistent[0].tier == "flag"
    assert [f.tier for f in rows if f.kind == "distance_cumulative"] in (["watch"], [])
    assert car["watch"] == []


def test_j3_8_no_get_writes_with_held_and_long_running_rows(client, auth):
    long_cars(client, [[93.0] * 30])

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    first = report(client, auth)
    second = report(client, auth)
    assert counts() == before and first == second
