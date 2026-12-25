from datetime import datetime, timedelta, timezone

import pytest

from app.auth import hash_token
from app.models import GpsTrip, Owner, Upload
from app.timeutil import day_start, ist_day, to_ist

VEHICLE_HEADER = "registration,model,energy_type,baseline_efficiency,efficiency_unit\n"


def make_owner(client, name, token):
    with client.session_factory() as s:
        s.add(Owner(name=name, token_hash=hash_token(token)))
        s.commit()
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def auth(client):
    return make_owner(client, "A Cabs", "token-a")


def post(client, auth, kind, text, name="f.csv"):
    return client.post(
        f"/uploads/{kind}", files={"file": (name, text.encode("utf-8"), "text/csv")}, headers=auth
    )


def add_vehicles(client, auth, rows=("KA01AA0001,Dzire,petrol,18,km/l",)):
    response = post(client, auth, "vehicles", VEHICLE_HEADER + "\n".join(rows) + "\n")
    assert response.status_code == 200
    return response.json()


def add_source(client, auth, name="platform", coverage="paid_only"):
    return client.post(
        "/sources", json={"name": name, "coverage": coverage, "note": "paid trips only"}, headers=auth
    )


TRIP_HEADER = "registration,started_at,ended_at,distance_km,source\n"


def test_same_trips_file_twice_loads_once(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth)
    text = TRIP_HEADER + (
        "KA01AA0001,2026-11-01T08:00:00,2026-11-01T09:00:00,20,platform\n"
        "KA01AA0001,2026-11-01T10:00:00,2026-11-01T11:00:00,25,platform\n"
    )
    first = post(client, auth, "trips", text).json()
    second = post(client, auth, "trips", text).json()
    assert first["loaded"] == 2 and first["duplicates"] == 0
    assert second["loaded"] == 0 and second["duplicates"] == 2
    assert {i["category"] for i in second["issues"]} == {"duplicate"}
    assert first["vehicles_affected"] and first["rebuilt_from"] == "2026-11-01"


def test_litre_on_ev_rejected_others_load(client, auth):
    add_vehicles(
        client,
        auth,
        ("KA01AA0001,Dzire,petrol,18,km/l", "KA02EV0002,Tigor EV,ev,6.5,km/kWh"),
    )
    header = "registration,occurred_at,event_type,energy_type,quantity,unit\n"
    text = header + (
        "KA01AA0001,2026-11-01T08:00:00,refuel,petrol,20,litre\n"
        "KA02EV0002,2026-11-01T09:00:00,charge,ev,30,litre\n"
        "KA02EV0002,2026-11-01T10:00:00,charge,ev,30,kWh\n"
    )
    report = post(client, auth, "energy", text).json()
    assert report["loaded"] == 2 and report["rejected"] == 1
    issue = report["issues"][0]
    assert issue["row"] == 3 and issue["category"] == "rejected"
    assert "litre" in issue["reason"] and "ev" in issue["reason"]


def test_energy_type_must_fit_vehicle(client, auth):
    add_vehicles(client, auth)
    header = "registration,occurred_at,event_type,energy_type,quantity,unit\n"
    report = post(
        client, auth, "energy", header + "KA01AA0001,2026-11-01T08:00:00,refuel,cng,5,kg\n"
    ).json()
    assert report["rejected"] == 1 and "does not fit" in report["issues"][0]["reason"]


def test_hybrid_may_log_petrol_and_cng(client, auth):
    add_vehicles(client, auth, ("KA03HY0003,Hybrid,hybrid,20,km/l",))
    header = "registration,occurred_at,event_type,energy_type,quantity,unit\n"
    text = header + (
        "KA03HY0003,2026-11-01T08:00:00,refuel,petrol,10,litre\n"
        "KA03HY0003,2026-11-01T09:00:00,refuel,cng,5,kg\n"
        "KA03HY0003,2026-11-01T10:00:00,refuel,diesel,5,litre\n"
    )
    report = post(client, auth, "energy", text).json()
    assert report["loaded"] == 2 and report["rejected"] == 1


def test_measure_point_only_for_ev(client, auth):
    add_vehicles(client, auth, ("KA02EV0002,Tigor EV,ev,6.5,km/kWh", "KA01AA0001,Dzire,petrol,18,km/l"))
    header = "registration,occurred_at,event_type,quantity,unit,measure_point\n"
    text = header + (
        "KA02EV0002,2026-11-01T09:00:00,charge,30,kWh,wall\n"
        "KA01AA0001,2026-11-01T09:00:00,refuel,30,litre,wall\n"
    )
    report = post(client, auth, "energy", text).json()
    assert report["loaded"] == 1 and report["rejected"] == 1


def test_cap_rejects_eleventh_and_reupload_is_clean(client, auth):
    rows = tuple(f"KA01AA{n + 1:04d},Dzire,petrol,18,km/l" for n in range(11))
    text = VEHICLE_HEADER + "\n".join(rows) + "\n"
    first = post(client, auth, "vehicles", text).json()
    assert first["loaded"] == 10 and first["rejected"] == 1
    assert first["issues"][0]["row"] == 12
    assert first["issues"][0]["reason"] == "fleet limit of 10 cars reached"
    second = post(client, auth, "vehicles", text).json()
    assert second["loaded"] == 0 and second["duplicates"] == 10
    assert second["rejected"] == 0 and second["held"] == 1
    third = post(client, auth, "vehicles", VEHICLE_HEADER + "\n".join(rows[:10]) + "\n").json()
    assert third["loaded"] == 0 and third["rejected"] == 0 and third["duplicates"] == 10
    assert len(client.get("/vehicles", headers=auth).json()) == 10


def test_vehicle_efficiency_unit_must_fit_type(client, auth):
    report = post(
        client, auth, "vehicles", VEHICLE_HEADER + "KA01AA0001,Dzire,cng,18,km/l\n"
    ).json()
    assert report["rejected"] == 1 and "km/l" in report["issues"][0]["reason"]


def test_overlapping_trip_same_car_and_source(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth)
    add_source(client, auth, "fleetapp", "all_movement")
    post(
        client, auth, "trips", TRIP_HEADER + "KA01AA0001,2026-11-01T08:00:00,2026-11-01T09:00:00,20,platform\n"
    )
    text = TRIP_HEADER + (
        "KA01AA0001,2026-11-01T08:30:00,2026-11-01T09:30:00,20,platform\n"
        "KA01AA0001,2026-11-01T08:30:00,2026-11-01T09:30:00,20,fleetapp\n"
    )
    report = post(client, auth, "trips", text).json()
    assert report["overlaps"] == 1 and report["loaded"] == 1
    assert report["issues"][0]["category"] == "overlap" and report["issues"][0]["row"] == 2


def test_conflicting_trip_is_kept_as_stored(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth)
    line = "KA01AA0001,2026-11-01T08:00:00,2026-11-01T09:00:00,%s,platform\n"
    post(client, auth, "trips", TRIP_HEADER + line % 20)
    report = post(client, auth, "trips", TRIP_HEADER + line % 30).json()
    assert report["loaded"] == 0 and report["issues"][0]["category"] == "conflict"


def test_trip_row_rules(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth)
    text = TRIP_HEADER + (
        "KA01AA0001,2026-11-01T09:00:00,2026-11-01T08:00:00,5,platform\n"
        "KA01AA0001,2026-11-01T08:00:00,2026-11-01T09:00:00,-5,platform\n"
        "KA01AA0001,2026-11-01T10:00:00,2026-11-01T10:20:00,500,platform\n"
        "NOPE,2026-11-01T08:00:00,2026-11-01T09:00:00,5,platform\n"
        "KA01AA0001,2026-11-01T08:00:00,2026-11-01T09:00:00,5,unknown\n"
        "KA01AA0001,2026-11-01T08:00:00,2026-11-01T09:00:00,5,platform\n"
    )
    report = post(client, auth, "trips", text).json()
    assert report["rejected"] == 4 and report["loaded"] == 2
    assert [i["row"] for i in report["issues"]] == [2, 3, 5, 6]
    assert report["issues"][0]["reason"] == "ended_at before started_at"


def test_row_error_reports_file_line_number(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth)
    text = TRIP_HEADER + (
        "KA01AA0001,2026-11-01T08:00:00,2026-11-01T09:00:00,5,platform\n"
        "\n"
        "KA01AA0001,2026-11-01T10:00:00,2026-11-01T11:00:00,-5,platform\n"
    )
    report = post(client, auth, "trips", text).json()
    assert report["issues"][0]["row"] == 4
    assert report["rows_total"] == 2


def test_missing_required_column_returns_422_and_loads_nothing(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth)
    response = post(
        client, auth, "trips", "registration,started_at,ended_at,source\nKA01AA0001,2026-11-01T08:00:00,2026-11-01T09:00:00,platform\n"
    )
    assert response.status_code == 422 and "distance_km" in response.json()["detail"]
    with client.session_factory() as s:
        assert s.query(GpsTrip).count() == 0
        assert s.query(Upload).filter_by(kind="trips").count() == 0


def test_odometer_upload_rules_and_duplicates(client, auth):
    add_vehicles(client, auth)
    header = "registration,recorded_at,reading_km,source\n"
    text = header + (
        "KA01AA0001,2026-11-01T06:00:00,1000,chip\n"
        "KA01AA0001,2026-11-01T06:00:00,-4,chip\n"
    )
    first = post(client, auth, "odometer", text).json()
    assert first["loaded"] == 1 and first["rejected"] == 1
    again = post(client, auth, "odometer", header + "KA01AA0001,2026-11-01T06:00:00,1000,chip\n").json()
    assert again["duplicates"] == 1


def test_offset_times_convert_to_ist_on_upload(client, auth):
    add_vehicles(client, auth)
    header = "registration,recorded_at,reading_km\n"
    report = post(client, auth, "odometer", header + "KA01AA0001,2026-11-01T20:00:00+00:00,1000\n").json()
    assert report["rebuilt_from"] == "2026-11-02"


def test_device_serial_resolves_within_owner(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    add_vehicles(client, auth)
    add_vehicles(client, other)
    header = "registration,recorded_at,reading_km,device_serial\n"
    assert post(client, auth, "odometer", header + "KA01AA0001,2026-11-01T06:00:00,10,CHIP-1\n").json()["loaded"] == 1
    report = post(client, other, "odometer", header + "KA01AA0001,2026-11-01T06:00:00,10,CHIP-1\n").json()
    assert report["rejected"] == 1 and report["loaded"] == 0


def test_unknown_columns_ignored_and_bom_accepted(client, auth):
    text = "﻿" + VEHICLE_HEADER.strip() + ",driver\nKA01AA0001,Dzire,petrol,18,km/l,Ravi\n"
    assert post(client, auth, "vehicles", text).json()["loaded"] == 1


def test_oversize_and_row_limit_return_413(client, auth):
    big = VEHICLE_HEADER + "x" * (5 * 1024 * 1024)
    assert post(client, auth, "vehicles", big).status_code == 413
    many = VEHICLE_HEADER + "a,b,c,d,e\n" * 50001
    assert post(client, auth, "vehicles", many).status_code == 413


def test_non_utf8_file_returns_422(client, auth):
    response = client.post(
        "/uploads/vehicles", files={"file": ("f.csv", b"\xff\xfe\x00bad", "text/csv")}, headers=auth
    )
    assert response.status_code == 422


def test_unknown_kind_is_404(client, auth):
    assert post(client, auth, "nothing", "a\n").status_code == 404
    assert post(client, auth, "device_seen", "a\n").status_code == 422


def test_owner_b_cannot_see_owner_a_vehicles(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    add_vehicles(client, auth)
    assert len(client.get("/vehicles", headers=auth).json()) == 1
    assert client.get("/vehicles", headers=other).json() == []


def test_same_registration_in_two_owners_is_independent(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    add_vehicles(client, auth)
    assert add_vehicles(client, other)["loaded"] == 1


def test_trips_cannot_use_another_owners_source(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    add_vehicles(client, other)
    add_source(client, auth)
    report = post(
        client, other, "trips", TRIP_HEADER + "KA01AA0001,2026-11-01T08:00:00,2026-11-01T09:00:00,5,platform\n"
    ).json()
    assert report["rejected"] == 1


def test_no_token_or_bad_token_returns_401(client, auth):
    assert client.get("/vehicles").status_code == 401
    assert client.get("/vehicles", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/sources").status_code == 401
    assert client.post("/uploads/vehicles", files={"file": ("f.csv", b"a")}).status_code == 401


def test_vehicles_listing_carries_energy_unit(client, auth):
    add_vehicles(
        client,
        auth,
        ("KA01AA0001,Dzire,petrol,18,km/l", "KA02CG0002,Dzire CNG,cng,22,km/kg", "KA02EV0003,Tigor,ev,6.5,km/kWh"),
    )
    units = {v["registration"]: v["energy_unit"] for v in client.get("/vehicles", headers=auth).json()}
    assert units == {"KA01AA0001": "litre", "KA02CG0002": "kg", "KA02EV0003": "kWh"}


def test_sources_create_list_duplicate_and_isolation(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    assert add_source(client, auth).status_code == 201
    assert add_source(client, auth).status_code == 409
    assert add_source(client, other).status_code == 201
    assert add_source(client, auth, "x", "bad").status_code == 422
    assert [s["name"] for s in client.get("/sources", headers=auth).json()] == ["platform"]


def test_to_ist_converts_utc_and_leaves_naive_unchanged():
    assert to_ist(datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)) == datetime(2026, 1, 1, 5, 30)
    naive = datetime(2026, 1, 1, 8, 15)
    assert to_ist(naive) == naive
    offset = datetime(2026, 1, 1, 23, 0, tzinfo=timezone(timedelta(hours=-5)))
    assert to_ist(offset) == datetime(2026, 1, 2, 9, 30)


def test_ist_day_and_day_start():
    assert ist_day(datetime(2026, 1, 1, 20, 0, tzinfo=timezone.utc)).isoformat() == "2026-01-02"
    assert day_start(ist_day(datetime(2026, 1, 2, 1, 0))) == datetime(2026, 1, 2)


def test_cli_creates_owner_with_working_token(tmp_path, monkeypatch, capsys):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app import cli
    from app.db import init_db

    engine = create_engine(f"sqlite:///{tmp_path}/cli.db")
    monkeypatch.setattr(cli, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(cli, "init_db", lambda: init_db(engine))
    assert cli.main(["app.cli", "create-owner", "Zed"]) == 0
    token = capsys.readouterr().out.strip()
    with sessionmaker(bind=engine)() as s:
        owner = s.query(Owner).one()
    assert owner.token_hash == hash_token(token) and token not in owner.token_hash
    assert cli.main(["app.cli"]) == 2


def test_device_seen_duplicate_unknown_and_cross_owner(client, auth):
    add_vehicles(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    header = "registration,device_serial,seen_on\n"
    text = header + (
        "KA01AA0001,CHIP-1,2026-11-01\n"
        "KA01AA0001,CHIP-1,2026-11-01\n"
        "NOPE,CHIP-1,2026-11-02\n"
        "KA01AA0001,CHIP-1,2026-02-30\n"
    )
    report = post(client, auth, "device_seen", text).json()
    assert report["loaded"] == 1 and report["duplicates"] == 1 and report["rejected"] == 2
    rows = {i["row"]: i for i in report["issues"]}
    assert rows[3]["category"] == "duplicate"
    assert rows[4]["category"] == "rejected" and "unknown registration" in rows[4]["reason"]
    assert rows[5]["category"] == "rejected"
    foreign = post(client, other, "device_seen", header + "KA01AA0001,CHIP-1,2026-11-03\n").json()
    assert foreign["loaded"] == 0 and foreign["rejected"] == 1


def test_vehicle_events_rules(client, auth):
    add_vehicles(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    header = "registration,kind,effective_at,device_serial,note\n"
    text = header + (
        "KA01AA0001,odometer_reset,2026-11-02T06:00:00,,cluster replaced\n"
        "KA01AA0001,odometer_reset,2026-11-02T06:00:00,,cluster replaced\n"
        "KA01AA0001,odometer_reset,2026-11-02T06:00:00,,different note\n"
        "KA01AA0001,tracker_swap,2026-11-03T06:00:00,,swap\n"
        "NOPE,odometer_reset,2026-11-03T06:00:00,,x\n"
        "KA01AA0001,tracker_swap,2026-11-03T06:00:00,CHIP-9,swap\n"
        "KA01AA0001,teleport,2026-11-03T06:00:00,,x\n"
    )
    report = post(client, auth, "vehicle_events", text).json()
    assert report["loaded"] == 2 and report["duplicates"] == 1 and report["rejected"] == 3
    by_row = {i["row"]: i for i in report["issues"]}
    assert by_row[3]["category"] == "duplicate"
    assert by_row[4]["category"] == "conflict"
    assert by_row[5]["category"] == "rejected" and "device_serial" in by_row[5]["reason"]
    assert by_row[6]["category"] == "rejected"
    assert by_row[8]["category"] == "rejected"
    foreign = post(
        client, other, "vehicle_events", header + "KA01AA0001,odometer_reset,2026-11-04T06:00:00,,x\n"
    ).json()
    assert foreign["loaded"] == 0 and foreign["rejected"] == 1


def test_swap_with_other_owners_device_is_rejected(client, auth):
    add_vehicles(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    add_vehicles(client, other, ("KA09ZZ0009,Dzire,petrol,18,km/l",))
    post(client, other, "device_seen", "registration,device_serial,seen_on\nKA09ZZ0009,CHIP-B,2026-11-01\n")
    report = post(
        client,
        auth,
        "vehicle_events",
        "registration,kind,effective_at,device_serial\nKA01AA0001,tracker_swap,2026-11-03T06:00:00,CHIP-B\n",
    ).json()
    assert report["loaded"] == 0 and report["rejected"] == 1


def test_vehicles_file_accepts_odometer_max_km(client, auth):
    header = VEHICLE_HEADER.strip() + ",odometer_max_km\n"
    text = header + "KA01AA0001,Dzire,petrol,18,km/l,1000000\nKA01AA0002,Dzire,petrol,18,km/l,0\n"
    report = post(client, auth, "vehicles", text).json()
    assert report["loaded"] == 1 and report["rejected"] == 1
    assert client.get("/vehicles", headers=auth).json()[0]["odometer_max_km"] == 1000000
    again = post(client, auth, "vehicles", header + "KA01AA0001,Dzire,petrol,18,km/l,1000000\n").json()
    assert again["duplicates"] == 1


def test_device_seen_feeds_offline_state(client, auth):
    add_vehicles(client, auth)
    vid = client.get("/vehicles", headers=auth).json()[0]["id"]
    post(
        client,
        auth,
        "odometer",
        "registration,recorded_at,reading_km\n"
        "KA01AA0001,2026-11-01T12:00:00,0\nKA01AA0001,2026-11-02T12:00:00,100\n",
    )
    post(client, auth, "device_seen", "registration,device_serial,seen_on\nKA01AA0001,CHIP-1,2026-11-01\n")
    row = client.get(f"/vehicles/{vid}/days", headers=auth).json()["days"][-1]
    assert row["problem"] == "tracker_offline"
    assert row["revision_count"] == 1 and row["revisions"][0]["old_problem"] == "gps_shortfall"


def test_l7_charge_level_is_checked_and_stored_and_idempotent(client, auth):
    from app.models import EnergyEvent
    from sqlalchemy import select

    add_vehicles(client, auth, ("KA01AA0001,Dzire,petrol,18,km/l", "KA02EV0002,Tigor EV,ev,6.5,km/kWh"))
    header = "registration,occurred_at,event_type,energy_type,quantity,unit,charge_level\n"
    text = header + (
        "KA02EV0002,2026-11-01T09:00:00,charge,ev,30,kWh,101\n"
        "KA02EV0002,2026-11-01T10:00:00,charge,ev,30,kWh,-1\n"
        "KA01AA0001,2026-11-01T11:00:00,refuel,petrol,20,litre,80\n"
        "KA02EV0002,2026-11-01T12:00:00,charge,ev,30,kWh,100.5\n"
        "KA02EV0002,2026-11-01T13:00:00,charge,ev,30,kWh,80\n"
        "KA02EV0002,2026-11-02T13:00:00,charge,ev,30,kWh,0\n"
        "KA02EV0002,2026-11-03T13:00:00,charge,ev,30,kWh,\n"
    )
    first = post(client, auth, "energy", text).json()
    assert first["loaded"] == 3 and first["rejected"] == 4
    rejected = {i["row"]: i["reason"] for i in first["issues"] if i["category"] == "rejected"}
    assert set(rejected) == {2, 3, 4, 5}
    assert "0 to 100" in rejected[2] and "0 to 100" in rejected[3]
    assert "ev only" in rejected[4] and "0 to 100" in rejected[5]
    with client.session_factory() as s:
        levels = [e.charge_level_pct for e in s.scalars(select(EnergyEvent).order_by(EnergyEvent.occurred_at))]
    assert levels == [80.0, 0.0, None]
    second = post(client, auth, "energy", text).json()
    assert second["loaded"] == 0 and second["duplicates"] == 3
    changed = post(client, auth, "energy", header + "KA02EV0002,2026-11-01T13:00:00,charge,ev,30,kWh,90\n").json()
    assert changed["loaded"] == 0 and changed["issues"][0]["category"] == "conflict"


def test_l7_a_file_without_a_charge_level_column_still_loads(client, auth):
    add_vehicles(client, auth, ("KA02EV0002,Tigor EV,ev,6.5,km/kWh",))
    header = "registration,occurred_at,event_type,energy_type,quantity,unit\n"
    assert post(client, auth, "energy", header + "KA02EV0002,2026-11-01T09:00:00,charge,ev,30,kWh\n").json()["loaded"] == 1
