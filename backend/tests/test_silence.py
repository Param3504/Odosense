from sqlalchemy import func, select

from shownless import no_period
from app.models import DecisionLog, HoldMark, OdometerSilence, Upload
from app.notes import NOTE_REGISTER
from test_notes import report
from test_summary import summary
from shownless import plain
from test_upload import add_source, add_vehicles, auth, make_owner, post

PLATE = "KA01AA0001"
ODO = "registration,recorded_at,reading_km\n"
TRIPS = "registration,started_at,ended_at,distance_km,source\n"
ENERGY = "registration,occurred_at,event_type,energy_type,quantity,unit\n"
AS_OF = "2026-11-30"


def readings(plate, last_day, first_day=1):
    return ODO + "".join(
        f"{plate},2026-11-{d:02d}T20:00:00,{1000 + 100 * d}\n" for d in range(first_day, last_day + 1)
    )


def trips(plate, first_day, last_day, km=50):
    return TRIPS + "".join(
        f"{plate},2026-11-{d:02d}T08:00:00,2026-11-{d:02d}T09:30:00,{km},gps\n" for d in range(first_day, last_day + 1)
    )


def fills(plate, days, qty=30, energy="petrol", unit="litre"):
    return ENERGY + "".join(f"{plate},2026-11-{d:02d}T13:00:00,refuel,{energy},{qty},{unit}\n" for d in days)


def scene(client, auth, last_reading=10):
    add_vehicles(client, auth)
    add_source(client, auth, "gps", "all_movement")
    assert post(client, auth, "odometer", readings(PLATE, last_reading)).status_code == 200
    assert post(client, auth, "trips", trips(PLATE, 1, 30)).status_code == 200
    assert post(client, auth, "energy", fills(PLATE, [3, 10, 17, 24])).status_code == 200


def silent(client, auth, as_of=AS_OF):
    return report(client, auth, as_of=as_of)


def test_bi1_a_car_with_trips_and_fills_and_no_reading_for_20_days_is_named(client, auth):
    scene(client, auth)
    body = silent(client, auth)
    cars = body["checks"]["odometer_silent"]["cars"]
    assert len(cars) == 1
    car = cars[0]
    assert car["registration"] == PLATE and car["silent_days"] == 20 and car["last_reading_on"] == "2026-11-10"
    assert car["trips"] == 20 and car["gps_km"] == 1000
    assert plain(car["fills"]) == [{"unit": "litre", "quantity": 60.0, "count": 2}]
    assert car["latest_activity_on"] == "2026-11-30"
    assert car["text"] == (
        f"{PLATE}: no odometer reading for 20 days (last on 2026-11-10). In that time GPS shows 1000.0 km in "
        "20 trips and fills of 60.00 litre (through 2026-11-30). These days and windows are not judged."
    )
    head = body["headline"]["odometer_silent"]
    assert head["cars"] == [{"vehicle_id": car["vehicle_id"], "registration": PLATE, "silent_days": 20}]
    assert head["text"] == f"No odometer reading for {PLATE} (20 days). Its distance and energy are not judged."
    row = body["cars"][0]
    assert row["odometer_silent"] is True and row["odometer_silent_text"] == car["text"]
    unchecked = body["headline"]["not_fully_checked"]["cars"][0]
    assert unchecked["items"] == [{"kind": "odometer_silent", "count": 1, "oldest_waiting_days": 20}]
    assert unchecked["text"] == "not fully checked: no odometer readings for 20 days"
    assert all(r["state"] != "ok" for r in client.get(f"/vehicles/{car['vehicle_id']}/days", headers=auth).json()["days"][12:])


def test_bi2_a_car_with_a_recent_reading_is_not_named(client, auth):
    scene(client, auth, last_reading=25)
    body = silent(client, auth)
    assert body["checks"]["odometer_silent"] == {"cars": [], "text": ""}
    assert no_period(body["headline"]["odometer_silent"]) == {"cars": [], "text": ""}
    assert body["cars"][0]["odometer_silent"] is False and body["cars"][0]["odometer_silent_text"] is None


def test_bi3_a_car_with_trips_and_no_reading_ever_is_named_from_its_first_activity(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth, "gps", "all_movement")
    post(client, auth, "trips", trips(PLATE, 5, 30))
    car = silent(client, auth)["checks"]["odometer_silent"]["cars"][0]
    assert car["silent_days"] == 25 and car["last_reading_on"] is None
    assert "(none yet)" in car["text"] and "no fills" in car["text"]
    assert car["trips"] == 26


def test_bi4_fills_in_two_units_stay_two_entries(client, auth):
    add_vehicles(client, auth, ("KA03HY0003,Hybrid,hybrid,20,km/l",))
    add_source(client, auth, "gps", "all_movement")
    post(client, auth, "odometer", readings("KA03HY0003", 5))
    text = ENERGY + (
        "KA03HY0003,2026-11-12T08:00:00,refuel,petrol,10,litre\n"
        "KA03HY0003,2026-11-14T08:00:00,refuel,cng,5,kg\n"
        "KA03HY0003,2026-11-16T08:00:00,refuel,petrol,10,litre\n"
    )
    post(client, auth, "energy", text)
    car = silent(client, auth)["checks"]["odometer_silent"]["cars"][0]
    assert plain(car["fills"]) == [
        {"unit": "kg", "quantity": 5.0, "count": 1},
        {"unit": "litre", "quantity": 20.0, "count": 2},
    ]
    assert "fills of 5.00 kg and 20.00 litre" in car["text"]


def test_bi5_a_new_reading_clears_the_line_and_the_interval_is_judged_as_one(client, auth):
    scene(client, auth)
    vid = client.get("/vehicles", headers=auth).json()[0]["id"]
    assert silent(client, auth)["checks"]["odometer_silent"]["cars"]
    assert post(client, auth, "odometer", readings(PLATE, 30, 11)).status_code == 200
    body = silent(client, auth)
    assert body["checks"]["odometer_silent"]["cars"] == []
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(OdometerSilence)) == 0
    days = {r["day"]: r for r in client.get(f"/vehicles/{vid}/days", headers=auth).json()["days"]}
    assert days["2026-11-20"]["state"] != "no_data"


def test_bi6_a_retired_car_is_not_named(client, auth):
    scene(client, auth)
    vid = client.get("/vehicles", headers=auth).json()[0]["id"]
    assert client.post(f"/vehicles/{vid}/retire", json={"retired_on": "2026-11-12"}, headers=auth).status_code == 200
    body = silent(client, auth)
    assert body["checks"]["odometer_silent"]["cars"] == []
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(OdometerSilence)) == 0


def test_bi7_a_future_dated_trip_does_not_make_a_car_silent(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth, "gps", "all_movement")
    post(client, auth, "odometer", readings(PLATE, 10))
    future = TRIPS + f"{PLATE},2027-06-01T08:00:00,2027-06-01T09:00:00,50,gps\n"
    post(client, auth, "trips", future)
    body = silent(client, auth, as_of="2026-12-28")
    assert body["checks"]["odometer_silent"]["cars"] == []
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(OdometerSilence)) == 0


def test_bi8_the_setting_has_a_range_and_raising_it_needs_a_note(client, auth):
    add_vehicles(client, auth)
    assert client.put("/settings", json={"odometer_silent_days": 2}, headers=auth).status_code == 422
    assert client.put("/settings", json={"odometer_silent_days": 91}, headers=auth).status_code == 422
    assert client.put("/settings", json={"odometer_silent_days": 20}, headers=auth).status_code == 422
    raised = client.put("/settings", json={"odometer_silent_days": 20, "note": "readings are monthly"}, headers=auth)
    assert raised.status_code == 200
    lowered = client.put("/settings", json={"odometer_silent_days": 10}, headers=auth)
    assert lowered.status_code == 200


def test_bi8_raising_the_setting_hides_a_silence_that_was_named(client, auth):
    scene(client, auth)
    assert silent(client, auth)["checks"]["odometer_silent"]["cars"]
    client.put("/settings", json={"odometer_silent_days": 30, "note": "monthly readings"}, headers=auth)
    assert silent(client, auth)["checks"]["odometer_silent"]["cars"] == []


def test_bi9_reads_write_nothing_owners_are_separate_and_the_register_lists_it(client, auth):
    scene(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (OdometerSilence, HoldMark, Upload, DecisionLog)]
    silent(client, auth)
    summary(client, auth)
    with client.session_factory() as s:
        after = [s.scalar(select(func.count()).select_from(t)) for t in (OdometerSilence, HoldMark, Upload, DecisionLog)]
    assert before == after
    assert report(client, other, as_of=AS_OF)["checks"]["odometer_silent"] == {"cars": [], "text": ""}
    assert "odometer_silent" in {e["kind"] for e in NOTE_REGISTER}


def test_bi_the_summary_and_the_csv_carry_the_line(client, auth):
    scene(client, auth)
    data = summary(client, auth, start="2026-11-01", end="2026-11-30")
    car = data["cars"][0]
    lines = [line for line in car["caveat_lines"] if line.startswith(f"{PLATE}: no odometer reading for ")]
    assert car["odometer_silent"] is True and len(lines) == 1
    csv = client.get("/fleet/summary.csv", params={"start": "2026-11-01", "end": "2026-11-30"}, headers=auth)
    assert csv.status_code == 200 and lines[0] in csv.content.decode("utf-8-sig")
    assert car["not_fully_checked_items"][0]["kind"] == "odometer_silent"
