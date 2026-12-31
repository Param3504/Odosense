import json
from datetime import date, timedelta

from sqlalchemy import func, select

from app.models import DecisionLog, Flag, PeerComparison
from test_notes import report
from test_summary import summary
from test_upload import add_vehicles, auth, make_owner, post

ODO = "registration,recorded_at,reading_km\n"
TRIPS = "registration,started_at,ended_at,distance_km,source\n"
PLATES = ("KA01AA0001", "MH12BB0202", "DL09CC4343", "TN22DD5656", "GJ05EE7878", "UP32FF9090")
FIRST = date(2026, 11, 1)


def source(client, auth, name="app", coverage="paid_only", priority=100):
    body = {"name": name, "coverage": coverage, "priority": priority, "note": "paid trips only"}
    assert client.post("/sources", json=body, headers=auth).status_code == 201


def day_text(plate, gps_by_day, name="app", start=FIRST, hour=10, empty=0.15):
    odo = ODO
    trips = TRIPS
    reading = 1000
    for index, gps in enumerate(gps_by_day):
        day = start + timedelta(days=index)
        reading += round(max(gps, 1) * (1 + empty))
        odo += f"{plate},{day.isoformat()}T20:00:00,{reading}\n"
        if gps:
            trips += f"{plate},{day.isoformat()}T{hour:02d}:00:00,{day.isoformat()}T{hour:02d}:30:00,{gps},{name}\n"
    return odo, trips


def load(client, auth, plate, gps_by_day, name="app", start=FIRST, hour=10, empty=0.15):
    odo, trips = day_text(plate, gps_by_day, name, start, hour, empty)
    assert post(client, auth, "odometer", odo).status_code == 200
    assert post(client, auth, "trips", trips).status_code == 200


def fleet(client, auth, empties, days=30, plates=PLATES):
    add_vehicles(client, auth, tuple(f"{p},Dzire,petrol,18,km/l" for p in plates))
    source(client, auth)
    for plate, empty in zip(plates, empties):
        load(client, auth, plate, [100] * days, empty=empty)


def section(client, auth):
    return report(client, auth)["checks"]["peer_empty_running"]


def by_plate(client, auth):
    return {c["registration"]: c for c in section(client, auth)["cars"]}


def test_ay1_the_odd_car_out_is_noted_with_every_figure_and_no_flag(client, auth):
    fleet(client, auth, (0.15, 0.15, 0.15, 0.15, 0.35))
    cars = by_plate(client, auth)
    odd = cars["GJ05EE7878"]
    assert odd["state"] == "noted" and odd["peer_count"] == 4
    assert abs(odd["ratio"] - 0.35) < 0.02 and abs(odd["peer_median_ratio"] - 0.15) < 0.02
    assert 2.0 < odd["multiple"] < 2.7
    assert [c["state"] for p, c in cars.items() if p != "GJ05EE7878"] == ["compared"] * 4
    text = odd["text"]
    assert text.startswith(f"GJ05EE7878: over {odd['days']} days from {odd['window_start']} to {odd['window_end']}")
    assert f"{odd['peer_count']} paid-only cars are at" in text and "nothing here says why" in text.lower()
    assert "times as high" in text and "driver" not in text.lower()
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Flag).where(Flag.kind.like("%peer%"))) == 0
    assert report(client, auth)["headline"]["waiting_for_you"]["total"] == 0


def test_ay2_three_paid_only_cars_are_too_few_to_compare(client, auth):
    fleet(client, auth, (0.15, 0.15, 0.5), plates=PLATES[:3])
    body = section(client, auth)
    assert all(c["state"] == "too_few_cars" and c["text"] == "" for c in body["cars"])
    assert body["text"] == (
        "3 paid-only cars have enough days; at least 4 are needed to compare them with each other. "
        "Nothing was compared."
    )


def test_ay3_a_car_with_ten_days_is_too_few_days_and_is_not_a_peer(client, auth):
    fleet(client, auth, (0.15,) * 4, days=30, plates=PLATES[:4])
    add_vehicles(client, auth, ("GJ05EE7878,Dzire,petrol,18,km/l",))
    load(client, auth, "GJ05EE7878", [100] * 10, start=FIRST + timedelta(days=20))
    cars = by_plate(client, auth)
    assert cars["GJ05EE7878"]["state"] == "too_few_days" and cars["GJ05EE7878"]["days"] < 14
    assert cars["GJ05EE7878"]["ratio"] is None and cars["GJ05EE7878"]["text"] == ""
    assert all(c["peer_count"] == 3 for p, c in cars.items() if c["state"] == "compared")


def test_ay4_the_peer_median_is_floored_at_the_tolerance(client, auth):
    fleet(client, auth, (0.02, 0.02, 0.02, 0.02, 0.15))
    first = by_plate(client, auth)["GJ05EE7878"]
    assert first["state"] == "compared" and first["floor_ratio"] > first["peer_median_ratio"]
    assert abs(first["peer_median_ratio"] - 0.02) < 0.01


def test_ay4_a_car_above_the_floor_multiple_is_noted(client, auth):
    fleet(client, auth, (0.02, 0.02, 0.02, 0.02, 0.25))
    odd = by_plate(client, auth)["GJ05EE7878"]
    assert odd["state"] == "noted"
    assert "read as 10.0 percent, the usual tolerance" in odd["text"]


def mixed_text(plate, switch_day, days=30):
    odo = ODO
    chip = TRIPS
    app = TRIPS
    reading = 1000
    for index in range(days):
        day = FIRST + timedelta(days=index)
        paid = index >= switch_day
        reading += 135 if paid else 100
        odo += f"{plate},{day.isoformat()}T20:00:00,{reading}\n"
        line = f"{plate},{day.isoformat()}T10:00:00,{day.isoformat()}T10:30:00,100,{'app' if paid else 'chip'}\n"
        if paid:
            app += line
        else:
            chip += line
    return odo, chip, app


def test_ay5_only_the_paid_only_days_of_a_mixed_car_count(client, auth):
    fleet(client, auth, (0.05,) * 4, days=30, plates=PLATES[:4])
    add_vehicles(client, auth, ("GJ05EE7878,Dzire,petrol,18,km/l",))
    source(client, auth, name="chip", coverage="all_movement", priority=1)
    odo, chip, app = mixed_text("GJ05EE7878", 16)
    assert post(client, auth, "odometer", odo).status_code == 200
    assert post(client, auth, "trips", chip).status_code == 200
    assert post(client, auth, "trips", app).status_code == 200
    car = by_plate(client, auth)["GJ05EE7878"]
    assert car["state"] == "noted"
    assert car["days"] == 14
    assert car["paid_km"] == 1400
    assert car["unexplained_km"] == 14 * 35
    assert abs(car["ratio"] - 0.35) < 1e-9
    assert abs(car["peer_median_ratio"] - 0.05) < 0.01 and car["peer_count"] == 4
    assert abs(car["floor_ratio"] - 0.10) < 1e-9
    assert abs(car["multiple"] - 3.5) < 1e-6


def test_ay6_a_paid_only_car_with_no_paid_km_shows_no_zero_and_changes_no_other_figure(client, auth):
    fleet(client, auth, (0.15,) * 4, plates=PLATES[:4])
    before = {c["registration"]: c for c in section(client, auth)["cars"]}
    add_vehicles(client, auth, ("TS08XX1212,Dzire,petrol,18,km/l",))
    odo = ODO
    trips = TRIPS
    for index in range(30):
        day = FIRST + timedelta(days=index)
        odo += f"TS08XX1212,{day.isoformat()}T20:00:00,{1000 + 100 * index}\n"
        trips += f"TS08XX1212,{day.isoformat()}T10:00:00,{day.isoformat()}T10:30:00,0,app\n"
    assert post(client, auth, "odometer", odo).status_code == 200
    assert post(client, auth, "trips", trips).status_code == 200
    body = section(client, auth)
    silent = next(c for c in body["cars"] if c["registration"] == "TS08XX1212")
    assert silent["state"] == "no_paid_km"
    assert silent["ratio"] is None and silent["paid_km"] is None and silent["text"] == ""
    assert silent["peer_median_ratio"] is None and silent["multiple"] is None
    after = {c["registration"]: c for c in body["cars"]}
    for plate in PLATES[:4]:
        assert after[plate]["peer_median_ratio"] == before[plate]["peer_median_ratio"]
        assert after[plate]["peer_count"] == before[plate]["peer_count"] == 3
    assert body["text"] == ""
    car = next(c for c in summary(client, auth)["cars"] if c["registration"] == "TS08XX1212")
    assert car["peer"]["state"] == "no_paid_km" and car["peer"]["ratio"] is None and car["peer"]["text"] == ""
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Flag).where(Flag.kind.like("%peer%"))) == 0
    assert report(client, auth)["headline"]["waiting_for_you"]["total"] == 0


def test_ay6_a_retired_car_is_left_out_of_the_comparison(client, auth):
    fleet(client, auth, (0.15,) * 5)
    retired = next(c["id"] for c in client.get("/vehicles", headers=auth).json() if c["registration"] == PLATES[0])
    assert client.post(f"/vehicles/{retired}/retire", json={"retired_on": "2026-11-30"}, headers=auth).status_code == 200
    cars = by_plate(client, auth)
    assert PLATES[0] not in cars and len(cars) == 4


def test_ay7_another_owners_cars_never_enter_the_median(client, auth):
    fleet(client, auth, (0.15, 0.15, 0.15, 0.15, 0.35))
    other = make_owner(client, "B Cabs", "token-b")
    add_vehicles(client, other, tuple(f"{p},Dzire,petrol,18,km/l" for p in ("PB10AA0001", "HR26BB0202")))
    source(client, other)
    for plate in ("PB10AA0001", "HR26BB0202"):
        load(client, other, plate, [30] * 30)
    assert by_plate(client, auth)["GJ05EE7878"]["peer_count"] == 4
    mine = section(client, other)
    assert {c["registration"] for c in mine["cars"]} == {"PB10AA0001", "HR26BB0202"}
    assert all(c["state"] == "too_few_cars" for c in mine["cars"])


def test_ay8_the_note_is_gone_when_the_figure_falls(client, auth):
    fleet(client, auth, (0.15, 0.15, 0.15, 0.15, 0.35))
    assert by_plate(client, auth)["GJ05EE7878"]["state"] == "noted"
    odo, trips = day_text("GJ05EE7878", [30] * 30, hour=13)
    assert post(client, auth, "trips", trips).status_code == 200
    car = by_plate(client, auth)["GJ05EE7878"]
    assert car["state"] == "compared" and car["text"] == ""
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(PeerComparison)) == 5


def test_ay9_settings_are_ranged_and_a_larger_multiple_removes_the_note(client, auth):
    fleet(client, auth, (0.15, 0.15, 0.15, 0.15, 0.35))
    assert by_plate(client, auth)["GJ05EE7878"]["state"] == "noted"
    for key, value in (("peer_min_cars", 2), ("peer_min_cars", 11), ("peer_multiple", 1.0), ("peer_days", 10), ("peer_days", 91)):
        assert client.put("/settings", json={key: value}, headers=auth).status_code == 422
    assert client.put("/settings", json={"peer_multiple": 3.0, "note": "checked"}, headers=auth).status_code == 200
    assert by_plate(client, auth)["GJ05EE7878"]["state"] == "compared"
    assert client.put("/settings", json={"peer_min_cars": 6, "note": "checked"}, headers=auth).status_code == 200
    assert all(c["state"] == "too_few_cars" for c in section(client, auth)["cars"])


def test_ay10_a_rebuild_writes_only_the_peer_table_and_a_read_writes_nothing(client, auth):
    fleet(client, auth, (0.15, 0.15, 0.15, 0.15, 0.35))
    with client.session_factory() as s:
        before = (
            s.scalar(select(func.count()).select_from(PeerComparison)),
            s.scalar(select(func.count()).select_from(DecisionLog)),
            s.scalar(select(func.count()).select_from(Flag)),
        )
        stored = [(r.vehicle_id, r.state, r.ratio) for r in s.scalars(select(PeerComparison).order_by(PeerComparison.id))]
    section(client, auth)
    summary(client, auth)
    assert client.get("/fleet/summary.csv", headers=auth).status_code == 200
    with client.session_factory() as s:
        after = (
            s.scalar(select(func.count()).select_from(PeerComparison)),
            s.scalar(select(func.count()).select_from(DecisionLog)),
            s.scalar(select(func.count()).select_from(Flag)),
        )
        assert [(r.vehicle_id, r.state, r.ratio) for r in s.scalars(select(PeerComparison).order_by(PeerComparison.id))] == stored
    assert before == after


def test_ay11_the_note_is_in_the_car_summary_and_the_csv_only_while_it_exists(client, auth):
    fleet(client, auth, (0.15, 0.15, 0.15, 0.15, 0.35))
    cars = {c["registration"]: c for c in summary(client, auth)["cars"]}
    odd = cars["GJ05EE7878"]
    assert odd["peer"]["state"] == "noted" and odd["peer"]["text"] in odd["caveat_lines"]
    assert cars[PLATES[0]]["peer"]["state"] == "compared" and cars[PLATES[0]]["peer"]["text"] not in cars[PLATES[0]]["caveat_lines"]
    csv_text = client.get("/fleet/summary.csv", headers=auth).content.decode("utf-8-sig")
    assert odd["peer"]["text"].split(":")[0] in csv_text and "nothing here says why" in csv_text.lower()
    client.put("/settings", json={"peer_multiple": 3.0, "note": "checked"}, headers=auth)
    again = client.get("/fleet/summary.csv", headers=auth).content.decode("utf-8-sig")
    assert "nothing here says why" not in again.lower()
    assert json.dumps(summary(client, auth)).lower().count("driver") == 0


def test_ay_a_car_that_is_not_paid_only_has_no_peer(client, auth):
    add_vehicles(client, auth)
    source(client, auth, name="chip", coverage="all_movement")
    load(client, auth, "KA01AA0001", [100] * 30, name="chip")
    assert section(client, auth) == {"cars": [], "text": ""}
    assert summary(client, auth)["cars"][0]["peer"] is None
