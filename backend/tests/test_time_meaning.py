from datetime import datetime

from sqlalchemy import func, select

from app.config import Settings
from app.engine.filltime import check_fill_times
from app.models import DecisionLog, EnergyEvent, EnergyNotCounted, EnergyTimeMeaning, EnergyWindow, Flag
from app.services import decisions
from test_fill_time import odometer_text
from test_notes import report
from test_upload import add_source, add_vehicles, auth, post

EV_CAR = ("KA01AA0001,Nexon,ev,6,km/kWh",)
TRIP_HEADER = "registration,started_at,ended_at,distance_km,source\n"
BOTH = "registration,occurred_at,started_at,event_type,quantity,unit,is_full,measure_point,source\n"
ONE = "registration,occurred_at,event_type,quantity,unit,is_full,measure_point,source\n"


def trips(start, end, day="2026-11-02"):
    return TRIP_HEADER + f"KA01AA0001,{day}T{start},{day}T{end},60,platform\n"


def ev_scene(client, auth, trip=("05:45:00", "07:30:00")):
    add_vehicles(client, auth, rows=EV_CAR)
    add_source(client, auth, "platform", "all_movement")
    post(client, auth, "odometer", odometer_text())
    post(client, auth, "trips", trips(*trip))


def notes(client, auth):
    return report(client, auth, end="2026-11-10")["checks"]["fill_inside_trip"]


def both_times(client, auth, started="2026-11-01T22:10:00", ended="2026-11-02T06:10:00"):
    text = BOTH + f"KA01AA0001,{ended},{started},charge,30,kWh,true,wall,charger\n"
    return post(client, auth, "energy", text)


def one_time(client, auth, when="2026-11-02T06:10:00"):
    text = ONE + f"KA01AA0001,{when},charge,30,kWh,true,wall,charger\n"
    return post(client, auth, "energy", text)


def set_meaning(client, auth, meaning, note="the charger prints the end time"):
    return client.post("/energy-sources/charger/time-meaning", json={"meaning": meaning, "note": note}, headers=auth)


def test_by0_before_the_change_a_row_has_one_time_and_nothing_says_which_it_is():
    from types import SimpleNamespace

    trip = SimpleNamespace(started_at=datetime(2026, 11, 2, 6, 0), ended_at=datetime(2026, 11, 2, 8, 0), source="x")
    found = []
    for when in (datetime(2026, 11, 2, 6, 10), datetime(2026, 11, 2, 6, 11), datetime(2026, 11, 1, 22, 10)):
        _, fields = check_fill_times([SimpleNamespace(id=1, occurred_at=when)], [trip], [], Settings())
        found.append(fields[1]["time_note"])
    assert found == [False, True, False]


def test_by1_an_overnight_session_that_overlaps_a_trip_is_one_data_note_and_no_flag(client, auth):
    ev_scene(client, auth)
    assert both_times(client, auth).status_code == 200
    found = notes(client, auth)
    assert len(found) == 1
    assert "charging overlaps a trip" in found[0]["text"]
    assert "2026-11-01T22:10:00" in found[0]["text"] and "2026-11-02T06:10:00" in found[0]["text"]
    assert found[0]["trip_started_at"] == "2026-11-02T05:45:00" and found[0]["session_started_at"] == "2026-11-01T22:10:00"
    with client.session_factory() as s:
        assert [f.kind for f in s.scalars(select(Flag)) if f.kind.startswith("energy")] == []
        event = s.scalars(select(EnergyEvent)).one()
        assert event.occurred_at == datetime(2026, 11, 2, 6, 10) and event.session_started_at == datetime(2026, 11, 1, 22, 10)


def test_by1_an_overlap_of_no_more_than_the_margin_is_not_noted(client, auth):
    ev_scene(client, auth, trip=("06:00:00", "07:30:00"))
    both_times(client, auth)
    assert notes(client, auth) == []


def test_by2_a_session_with_trips_only_between_07_and_08_has_no_note(client, auth):
    ev_scene(client, auth, trip=("07:00:00", "08:00:00"))
    both_times(client, auth)
    assert notes(client, auth) == []


def test_by3_one_time_with_the_source_meaning_end_names_the_end_time(client, auth):
    ev_scene(client, auth, trip=("06:00:00", "07:30:00"))
    one_time(client, auth, "2026-11-02T06:40:00")
    assert set_meaning(client, auth, "end").status_code == 200
    found = notes(client, auth)
    assert len(found) == 1 and "The end time of this charge" in found[0]["text"] and found[0]["time_meaning"] == "end"
    assert set_meaning(client, auth, "start", "the other charger prints the start").status_code == 200
    assert "The start time of this charge" in notes(client, auth)[0]["text"]


def test_by4_without_a_meaning_the_note_says_the_meaning_is_not_stated(client, auth):
    ev_scene(client, auth, trip=("06:00:00", "07:30:00"))
    one_time(client, auth, "2026-11-02T06:40:00")
    found = notes(client, auth)
    assert len(found) == 1 and "charge time meaning not stated" in found[0]["text"] and found[0]["time_meaning"] is None
    assert report(client, auth, end="2026-11-10")["checks"]["energy_time_meanings"]["items"] == [
        {
            "source": "charger",
            "meaning": "not_stated",
            "lag_days": None,
            "set_on": None,
            "note": None,
            "fills_not_checked": 0,
            "check_text": None,
        }
    ]


def test_by5_a_start_after_the_end_is_a_rejected_row_and_nothing_is_stored(client, auth):
    ev_scene(client, auth)
    body = both_times(client, auth, started="2026-11-02T07:00:00", ended="2026-11-02T06:10:00").json()
    assert body["rejected"] == 1 and body["loaded"] == 0
    assert any("started_at is after occurred_at" in str(i) for i in body["issues"])
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(EnergyEvent)) == 0


def test_by5_a_bad_started_at_is_a_rejected_row_too(client, auth):
    ev_scene(client, auth)
    response = both_times(client, auth, started="tomorrow")
    assert response.status_code == 422


def test_by6_setting_the_meaning_needs_a_note_and_writes_a_decision_entry(client, auth):
    ev_scene(client, auth)
    one_time(client, auth)
    blank = client.post("/energy-sources/charger/time-meaning", json={"meaning": "end", "note": " "}, headers=auth)
    assert blank.status_code == 422 and "a note is required: say why" in blank.text
    assert client.post("/energy-sources/charger/time-meaning", json={"meaning": "end"}, headers=auth).status_code == 422
    with client.session_factory() as s:
        assert s.scalars(select(EnergyTimeMeaning)).all() == []
        assert s.scalars(select(DecisionLog).where(DecisionLog.kind == "energy_time_meaning")).all() == []
    done = set_meaning(client, auth, "end")
    assert done.status_code == 200 and done.json()["meaning"] == "end"
    with client.session_factory() as s:
        entry = s.scalars(select(DecisionLog).where(DecisionLog.kind == "energy_time_meaning")).one()
        assert entry.choice == "end" and entry.note == "the charger prints the end time"
        assert entry.effect["before"] == "not_stated" and entry.effect["after"] == "end"
        assert decisions.decision_text(entry).endswith("Note: the charger prints the end time")
    again = set_meaning(client, auth, "end")
    assert again.status_code == 409
    other = client.post("/energy-sources/nowhere/time-meaning", json={"meaning": "end", "note": "x"}, headers=auth)
    assert other.status_code == 404
    assert client.post("/energy-sources/charger/time-meaning", json={"meaning": "middle", "note": "x"}, headers=auth).status_code == 422
    assert ("POST", "/energy-sources/{source}/time-meaning") in decisions.DECISION_ENDPOINTS


def test_by7_windows_and_flags_are_the_same_for_rows_without_started_at(client, auth):
    ev_scene(client, auth)
    text = ONE + (
        "KA01AA0001,2026-11-01T09:00:00,charge,30,kWh,true,wall,charger\n"
        "KA01AA0001,2026-11-05T09:00:00,charge,28,kWh,true,wall,charger\n"
    )
    post(client, auth, "energy", text)
    with client.session_factory() as s:
        before = [(w.opened_at, w.closed_at, w.used_qty, w.state) for w in s.scalars(select(EnergyWindow).order_by(EnergyWindow.id))]
    set_meaning(client, auth, "end")
    client.post("/rebuild", headers=auth)
    with client.session_factory() as s:
        after = [(w.opened_at, w.closed_at, w.used_qty, w.state) for w in s.scalars(select(EnergyWindow).order_by(EnergyWindow.id))]
        assert [f.kind for f in s.scalars(select(Flag)) if f.kind.startswith("energy")] == []
    assert before == after and before
    both_times(client, auth)
    with client.session_factory() as s:
        windows = list(s.scalars(select(EnergyWindow).order_by(EnergyWindow.id)))
        assert all(w.closed_at != datetime(2026, 11, 1, 22, 10) for w in windows)


def test_by_the_not_counted_row_keeps_its_session_start(client, auth):
    ev_scene(client, auth)
    text = (
        "registration,occurred_at,started_at,event_type,quantity,unit,is_full,measure_point,source,status\n"
        "KA01AA0001,2026-11-02T06:10:00,2026-11-01T22:10:00,charge,30,kWh,true,wall,charger,cancelled\n"
    )
    assert post(client, auth, "energy", text).status_code == 200
    with client.session_factory() as s:
        row = s.scalars(select(EnergyNotCounted)).one()
        assert row.session_started_at == datetime(2026, 11, 1, 22, 10)
