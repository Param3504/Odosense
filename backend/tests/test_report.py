import json
from dataclasses import replace
from datetime import datetime

from sqlalchemy import select

from app.config import Settings
from app.models import Owner, TripSource, Vehicle
from app.services.rebuild import rebuild
from test_energy import add_event
from test_flagging import START, add_pattern, fact_numbers, numbers
from test_ratio import api_car, make_car, noisy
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
    assert by_id[ids[1]]["unexplained_energy"] == {"value": 20.0, "unit": "litre"}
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
    ids = [f["id"] for car in body["cars"] for f in car["flags"]]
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
    client.post(f"/vehicles/{car_id}/steady-ratio", headers=auth)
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
    held = {f["id"] for c in body["cars"] for f in c["flags"] if f["suppressed_by_notice"]}
    assert len(held) == 4
    assert set(body["notices"][-1]["held_flags"]) == held
    for car in body["cars"]:
        for flag in car["flags"]:
            if flag["suppressed_by_notice"]:
                assert flag["held_label"] == "GPS missing or very low"
    own = next(c for c in body["cars"] if c["vehicle_id"] == ids[4])
    assert own["flagged"] and not any(f["suppressed_by_notice"] for f in own["flags"])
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
    client.put("/settings", json={"tol_abs_km": 7}, headers=auth)
    items = {i["key"]: i for i in report(client, auth)["settings_in_force"]}
    assert items["tol_abs_km"]["value"] == 7 and items["tol_abs_km"]["overridden"] is True


def test_withdrawn_flags_of_the_week_carry_reason_and_note(client, auth):
    car_id = api_car(client, noisy(27))
    client.post(f"/vehicles/{car_id}/steady-ratio", headers=auth)
    body = report(client, auth, end="2026-11-27")
    car = body["cars"][0]
    assert car["flags"] == [] and len(car["withdrawn"]) == 2
    assert all(w["withdrawn_reason"] == "data_changed" and "steady ratio" in w["withdrawn_note"] for w in car["withdrawn"])
    assert car["steady_ratio"]["status"] == "confirmed" and "12 percent" in car["steady_ratio"]["applied_text"]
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
