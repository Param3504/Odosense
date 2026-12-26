from datetime import datetime

from sqlalchemy import select

from app.config import Settings
from app.engine.filltime import check_fill_times
from app.models import EnergyEvent, EnergyEventResult, EnergyEventTimeReview, EnergyWindow, Flag
from test_energy import ev, at
from test_upload import add_source, add_vehicles, auth, make_owner, post

ENERGY_HEADER = "registration,occurred_at,event_type,energy_type,quantity,unit,is_full\n"
TRIP_HEADER = "registration,started_at,ended_at,distance_km,source\n"


def odometer_text(registration="KA01AA0001"):
    return "registration,recorded_at,reading_km\n" + "".join(
        f"{registration},2026-11-{n:02d}T12:00:00,{1000 + 100 * (n - 1)}\n" for n in range(1, 11)
    )


def trips_text(registration="KA01AA0001"):
    return TRIP_HEADER + "".join(
        f"{registration},2026-11-{n:02d}T10:00:00,2026-11-{n:02d}T11:00:00,100,platform\n"
        for n in range(2, 11)
    )


def petrol_fills(time, registration="KA01AA0001"):
    return ENERGY_HEADER + (
        f"{registration},2026-11-01T08:00:00,refuel,petrol,30,litre,true\n"
        f"{registration},2026-11-04T{time},refuel,petrol,16.7,litre,true\n"
        f"{registration},2026-11-07T08:00:00,refuel,petrol,16.7,litre,true\n"
    )


def scene(client, auth, time="10:30:00", with_trips=True):
    add_vehicles(client, auth)
    add_source(client, auth, "platform", "all_movement")
    post(client, auth, "odometer", odometer_text())
    if with_trips:
        post(client, auth, "trips", trips_text())
    post(client, auth, "energy", petrol_fills(time))
    with client.session_factory() as s:
        return s.scalars(select(EnergyEvent).where(EnergyEvent.occurred_at == datetime(2026, 11, 4, *map(int, time.split(":"))))).one().id


def result_of(client, event_id):
    with client.session_factory() as s:
        return s.scalars(select(EnergyEventResult).where(EnergyEventResult.energy_event_id == event_id)).one()


def report(client, auth):
    return client.get("/fleet/report", headers=auth).json()


def time_review(client, auth, event_id, **body):
    return client.post(f"/energy-events/{event_id}/time", json=body, headers=auth)


def test_r1_a_fill_inside_a_trip_is_noted_with_the_trip_times_and_one_near_the_edge_is_not(client, auth):
    event = scene(client, auth, "10:30:00")
    row = result_of(client, event)
    assert row.time_note is True and row.time_state == "noted"
    assert row.time_trip_started_at == datetime(2026, 11, 4, 10) and row.time_trip_ended_at == datetime(2026, 11, 4, 11)
    assert row.time_trip_source == "platform"


def test_r1_within_the_margin_of_a_trip_start_gives_no_note(client, auth):
    event = scene(client, auth, "10:05:00")
    row = result_of(client, event)
    assert row.time_note is False and row.time_state is None and row.time_trip_started_at is None


def test_r1_the_margin_edge_and_a_setting_change(client, auth):
    event = scene(client, auth, "10:10:00")
    assert result_of(client, event).time_note is False
    assert client.put("/settings", json={"fill_trip_margin_min": 5}, headers=auth).status_code == 200
    assert result_of(client, event).time_note is True
    for bad in (-1, 121):
        refused = client.put("/settings", json={"fill_trip_margin_min": bad}, headers=auth)
        assert refused.status_code == 422 and "from 0 to 120" in refused.json()["errors"][0]["message"]
    assert client.put("/settings", json={"fill_trip_margin_min": 0}, headers=auth).status_code == 200
    assert client.put("/settings", json={"fill_trip_margin_min": 120}, headers=auth).status_code == 200


def test_r2_a_car_with_no_trips_has_no_note(client, auth):
    event = scene(client, auth, "10:30:00", with_trips=False)
    assert result_of(client, event).time_note is False
    assert report(client, auth)["checks"]["fill_inside_trip"] == []


def snapshot(client):
    with client.session_factory() as s:
        windows = [(w.energy_type, w.state, w.reason, w.used_qty, w.gap_qty) for w in s.scalars(select(EnergyWindow).order_by(EnergyWindow.id))]
        flags = sorted((f.kind, f.status, f.first_as_of, f.last_as_of) for f in s.scalars(select(Flag)))
    return windows, flags


def test_r3_the_note_changes_no_window_state_and_no_flag(client, auth):
    event = scene(client, auth, "10:30:00")
    assert result_of(client, event).time_note is True
    with_note = snapshot(client)
    assert time_review(client, auth, event, status="corrected", corrected_at="2026-11-04T09:00:00").status_code == 200
    assert result_of(client, event).time_note is False
    without_note = snapshot(client)
    assert with_note[0] == without_note[0]
    assert [(k, st) for k, st, *_ in with_note[1]] == [(k, st) for k, st, *_ in without_note[1]]


def test_r4_a_corrected_time_outside_the_trip_clears_the_note_and_moves_the_event(client, auth):
    event = scene(client, auth, "10:30:00")
    response = time_review(client, auth, event, status="corrected", corrected_at="2026-11-04T08:00:00")
    assert response.status_code == 200
    body = response.json()
    assert body["time_note"] is False and body["time_state"] == "corrected"
    row = result_of(client, event)
    assert row.time_used_at == datetime(2026, 11, 4, 8) and row.time_note is False
    with client.session_factory() as s:
        assert s.get(EnergyEvent, event).occurred_at == datetime(2026, 11, 4, 10, 30)
        assert s.scalars(select(EnergyEventTimeReview)).one().corrected_at == datetime(2026, 11, 4, 8)
    assert report(client, auth)["checks"]["fill_inside_trip"] == []


def test_r4_a_corrected_time_across_midnight_reorders_the_event_in_the_walk(client, auth):
    event = scene(client, auth, "10:30:00")
    time_review(client, auth, event, status="corrected", note="checked", corrected_at="2026-11-05T08:00:00")
    with client.session_factory() as s:
        window = s.scalars(select(EnergyWindow).where(EnergyWindow.closed_at == datetime(2026, 11, 5, 8))).first()
    assert window is not None


def test_r4_confirmed_keeps_the_note_marked_confirmed(client, auth):
    event = scene(client, auth, "10:30:00")
    response = time_review(client, auth, event, status="confirmed", note="clock is right")
    assert response.status_code == 200 and response.json()["time_note"] is True
    row = result_of(client, event)
    assert row.time_state == "confirmed" and row.time_note is True
    listed = report(client, auth)["checks"]["fill_inside_trip"]
    assert len(listed) == 1 and listed[0]["state"] == "confirmed"
    client.post("/rebuild", headers=auth)
    assert result_of(client, event).time_state == "confirmed"


def test_r5_review_errors(client, auth):
    event = scene(client, auth, "10:30:00")
    other = make_owner(client, "B Cabs", "token-b")
    assert time_review(client, other, event, status="confirmed").status_code == 404
    assert time_review(client, auth, 99999, status="confirmed").status_code == 404
    assert time_review(client, auth, event, status="corrected").status_code == 422
    assert time_review(client, auth, event, status="maybe").status_code == 422
    with client.session_factory() as s:
        quiet = s.scalars(select(EnergyEvent).where(EnergyEvent.occurred_at == datetime(2026, 11, 7, 8))).one().id
    assert time_review(client, auth, quiet, status="confirmed").status_code == 409
    with client.session_factory() as s:
        assert s.scalar(select(EnergyEventTimeReview)) is None


def test_r6_an_ev_charge_is_checked_the_same_way(client, auth):
    post(client, auth, "vehicles", "registration,model,energy_type,baseline_efficiency,efficiency_unit\nKA02EV0001,Tiago,ev,6,km/kWh\n")
    add_source(client, auth, "platform", "all_movement")
    post(client, auth, "odometer", odometer_text("KA02EV0001"))
    post(client, auth, "trips", trips_text("KA02EV0001"))
    text = "registration,occurred_at,event_type,energy_type,quantity,unit,is_full\n" + (
        "KA02EV0001,2026-11-01T08:00:00,charge,ev,20,kWh,true\n"
        "KA02EV0001,2026-11-04T10:30:00,charge,ev,20,kWh,true\n"
    )
    assert post(client, auth, "energy", text).json()["loaded"] == 2
    with client.session_factory() as s:
        event = s.scalars(select(EnergyEvent).where(EnergyEvent.occurred_at == datetime(2026, 11, 4, 10, 30))).one()
        row = s.scalars(select(EnergyEventResult).where(EnergyEventResult.energy_event_id == event.id)).one()
    assert row.time_note is True and row.time_trip_ended_at == datetime(2026, 11, 4, 11)


def test_r7_the_report_lists_the_note_with_the_wording(client, auth):
    event = scene(client, auth, "10:30:00")
    listed = report(client, auth)["checks"]["fill_inside_trip"]
    assert len(listed) == 1
    row = listed[0]
    assert row["event_id"] == event and row["occurred_at"] == "2026-11-04T10:30:00"
    assert row["trip_started_at"] == "2026-11-04T10:00:00" and row["trip_ended_at"] == "2026-11-04T11:00:00"
    assert row["text"].startswith(
        "A fill was recorded at 2026-11-04T10:30:00 while the car's trips show it moving "
        "(2026-11-04T10:00:00 to 2026-11-04T11:00:00). Check the time."
    )
    other = make_owner(client, "B Cabs", "token-b")
    assert report(client, other)["checks"]["fill_inside_trip"] == []
    assert "driver" not in str(row).lower()


def test_r_pure_check_uses_trips_from_any_source_and_leaves_input_events_alone():
    trips = [
        type("T", (), {"started_at": at(4, 10), "ended_at": at(4, 11), "source": "chip"})(),
    ]
    events = [ev(1, at(4, 10, 30), 10), ev(2, at(4, 12), 10)]
    used, fields = check_fill_times(events, trips, [], Settings())
    assert used == events
    assert fields[1]["time_note"] is True and fields[1]["time_trip_source"] == "chip"
    assert fields[2]["time_note"] is False
