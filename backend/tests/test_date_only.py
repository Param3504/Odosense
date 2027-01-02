from datetime import datetime, timedelta

from sqlalchemy import func, select

from app.config import Settings
from app.engine.energy import build_energy
from app.models import DecisionLog, EnergyEvent, EnergyTimeMeaning, Flag, Owner
from app.services.time_meaning import spans_for
from test_energy import at, car, ev, reading
from test_notes import report
from test_time_meaning import ONE
from test_upload import add_vehicles, auth, make_owner, post

HEADER = "registration,occurred_at,event_type,quantity,unit,source\n"
CAR = "KA01AA0001"
NOTE = "the card file has dates only"


def dates_file(*rows):
    return HEADER + "".join(f"{CAR},{day},refuel,{qty},litre,{source}\n" for day, qty, source in rows)


def declare(client, auth, source="card", meaning="date_only", **extra):
    return client.post(
        f"/energy-sources/{source}/time-meaning", json={"meaning": meaning, "note": NOTE, **extra}, headers=auth
    )


def events(client):
    with client.session_factory() as s:
        return list(s.scalars(select(EnergyEvent).order_by(EnergyEvent.id)))


def test_1_a_date_only_file_from_an_undeclared_source_is_refused_whole_and_says_what_to_do(client, auth):
    add_vehicles(client, auth)
    response = post(client, auth, "energy", dates_file(("2026-11-02", 30, "card"), ("2026-11-04", 20, "fuelpass")))
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "date_format" and detail["column"] == "occurred_at" and detail["line"] == 2
    assert detail["sources"] == ["card", "fuelpass"]
    assert "Sources in this file with dates only: card, fuelpass." in detail["message"]
    assert "record it as 'date only' or 'posted date' (Fleet and sources) and send the file again. Nothing was loaded." in detail["message"]
    assert events(client) == []


def test_2_declaring_ahead_needs_a_note_a_valid_lag_and_is_logged_once(client, auth):
    blank = client.post("/energy-sources/card/time-meaning", json={"meaning": "date_only", "note": " "}, headers=auth)
    assert blank.status_code == 422
    bad = declare(client, auth, lag_days=2)
    assert bad.status_code == 422 and "lag_days" in str(bad.json()["detail"]).lower()
    assert client.post("/energy-sources/card/time-meaning", json={"meaning": "posted_date", "note": NOTE, "lag_days": 15}, headers=auth).status_code == 422
    done = declare(client, auth)
    assert done.status_code == 200 and done.json()["meaning"] == "date_only" and done.json()["lag_days"] is None
    with client.session_factory() as s:
        entry = s.scalars(select(DecisionLog).where(DecisionLog.kind == "energy_time_meaning")).one()
        assert entry.note == NOTE and entry.effect["after"] == "date_only" and entry.effect["before"] == "not_stated"
        assert s.scalars(select(EnergyTimeMeaning)).one().owner_id == entry.owner_id
    assert declare(client, auth).status_code == 409
    other_kind = declare(client, auth, source="hpcl", meaning="end")
    assert other_kind.status_code == 404


def test_3_the_same_file_loads_and_each_fill_is_stored_without_a_time(client, auth):
    add_vehicles(client, auth)
    declare(client, auth)
    response = post(client, auth, "energy", dates_file(("2026-11-02", 30, "card"), ("2026-11-04", 20, "card")))
    assert response.status_code == 200 and response.json()["loaded"] == 2
    rows = events(client)
    assert [r.time_stated for r in rows] == [False, False]
    assert [r.occurred_at for r in rows] == [datetime(2026, 11, 2), datetime(2026, 11, 4)]
    body = report(client, auth, end="2026-11-10")["checks"]["energy_time_meanings"]["items"][0]
    assert body["source"] == "card" and body["meaning"] == "date_only" and body["fills_not_checked"] == 2
    assert body["check_text"] == "fill time not checked: date only"


def test_3b_a_held_fill_is_shown_with_its_date_and_never_a_time(client, auth):
    add_vehicles(client, auth)
    assert client.patch("/vehicles/1", json={"capacity_qty": 40}, headers=auth).status_code == 200
    declare(client, auth)
    post(client, auth, "energy", dates_file(("2026-11-02", 90, "card")))
    row = report(client, auth, end="2026-11-10")["checks"]["fills_held"][0]
    assert row["occurred_at"] == "2026-11-02" and row["time_stated"] is False
    assert "T00:00" not in str(row)


def daily_readings():
    return [reading(datetime(2026, 10, 31, 12) + timedelta(days=i), 1000 + 100 * i) for i in range(8)]


def window_of(events_list, span_map=None, readings=None, settings=None):
    found, _, _ = build_energy(
        events_list, [], readings if readings is not None else daily_readings(), [], car(eff=18.0), settings or Settings(), None, spans=span_map
    )
    return [w for w in found if w["closed_at"] is not None][0]


def test_4_a_gap_that_flags_with_exact_times_is_uncertain_when_the_fills_carry_only_a_date():
    first, second = ev(1, at(1, 13), 30), ev(2, at(3, 13), 19.1)
    exact = window_of([first, second])
    assert exact["state"] == "gap" and 7.9 < exact["gap_qty"] < 8.1
    day = lambda d: (datetime(2026, 11, d), datetime(2026, 11, d + 1))
    dated = window_of(
        [ev(1, at(1, 0), 30), ev(2, at(3, 0), 19.1)], {1: day(1), 2: day(3)}
    )
    assert dated["state"] == "uncertain" and dated["boundary_time_stated"] is False
    assert dated["expected_uncertainty_qty"] > exact["expected_uncertainty_qty"]
    assert dated["boundary_sources"] == ["manual"]


def test_5_no_fill_is_called_inside_a_trip_and_the_source_row_says_so(client, auth):
    add_vehicles(client, auth)
    declare(client, auth)
    post(
        client,
        auth,
        "trips",
        "registration,started_at,ended_at,distance_km,source\n" + f"{CAR},2026-11-02T00:10:00,2026-11-02T23:40:00,60,platform\n",
    )
    post(client, auth, "energy", dates_file(("2026-11-02", 30, "card")))
    body = report(client, auth, end="2026-11-10")
    assert body["checks"]["fill_inside_trip"] == []
    assert body["checks"]["energy_time_meanings"]["items"][0]["check_text"] == "fill time not checked: date only"


def test_6_two_fills_of_one_car_on_one_day_make_the_window_between_them_not_assessable():
    day = (datetime(2026, 11, 2), datetime(2026, 11, 3))
    window = window_of(
        [ev(1, at(2, 0), 30), ev(2, at(2, 0), 5)],
        {1: day, 2: day},
    )
    assert window["state"] == "not_assessable" and window["reason"] == "time_not_stated"
    consecutive = window_of(
        [ev(1, at(2, 0), 30), ev(2, at(4, 0), 5)],
        {1: day, 2: (datetime(2026, 11, 4), datetime(2026, 11, 5))},
    )
    assert consecutive["reason"] != "time_not_stated"


def test_7_a_posted_date_with_a_lag_spans_more_days_and_without_one_says_the_lag_is_not_stated(client, auth, session):
    owner = Owner(name="Z Cabs", token_hash="x")
    session.add(owner)
    session.flush()
    session.add(EnergyTimeMeaning(owner_id=owner.id, source="card", meaning="posted_date", lag_days=2, set_at=datetime(2026, 11, 1)))
    session.flush()
    fill = ev(1, at(5, 0), 10)
    fill.time_stated = False
    fill.source = "card"
    found = spans_for(session, owner.id, [fill])[1]
    assert found == (datetime(2026, 11, 3), datetime(2026, 11, 6))
    session.query(EnergyTimeMeaning).delete()
    session.add(EnergyTimeMeaning(owner_id=owner.id, source="card", meaning="date_only", set_at=datetime(2026, 11, 1)))
    session.flush()
    assert spans_for(session, owner.id, [fill])[1] == (datetime(2026, 11, 5), datetime(2026, 11, 6))
    add_vehicles(client, auth)
    assert declare(client, auth, source="post", meaning="posted_date").status_code == 200
    item = [i for i in report(client, auth)["checks"]["energy_time_meanings"]["items"] if i["source"] == "post"][0]
    assert item["check_text"] == "fill time not checked: posted date; posting lag not stated, read as one day"
    assert declare(client, auth, source="post", meaning="posted_date", lag_days=2).status_code == 200
    item = [i for i in report(client, auth)["checks"]["energy_time_meanings"]["items"] if i["source"] == "post"][0]
    assert item["lag_days"] == 2 and item["check_text"] == "fill time not checked: posted date"


def test_7b_a_wider_span_gives_a_wider_boundary_uncertainty():
    first = (datetime(2026, 11, 1), datetime(2026, 11, 2))
    narrow = window_of(
        [ev(1, at(1, 0), 30), ev(2, at(5, 0), 19.1)], {1: first, 2: (datetime(2026, 11, 5), datetime(2026, 11, 6))}
    )
    wide = window_of(
        [ev(1, at(1, 0), 30), ev(2, at(5, 0), 19.1)], {1: first, 2: (datetime(2026, 11, 3), datetime(2026, 11, 6))}
    )
    assert narrow["reason"] != "time_not_stated" and wide["reason"] != "time_not_stated"
    assert wide["uncertainty_km"] > narrow["uncertainty_km"]
    assert wide["expected_uncertainty_qty"] > narrow["expected_uncertainty_qty"]


def test_8_a_full_time_for_a_date_only_source_is_bad_value_for_that_row_only(client, auth):
    add_vehicles(client, auth)
    declare(client, auth)
    text = HEADER + f"{CAR},2026-11-02,refuel,30,litre,card\n{CAR},2026-11-04T09:30:00,refuel,20,litre,card\n"
    body = post(client, auth, "energy", text).json()
    assert body["loaded"] == 1 and body["rejected"] == 1
    assert any("this source is recorded as date only; the row has a time" in i["reason"] for i in body["issues"])
    assert len(events(client)) == 1


def test_9_a_charger_source_recorded_as_end_still_needs_its_rows_first(client, auth):
    add_vehicles(client, auth, rows=("KA01AA0001,Nexon,ev,6,km/kWh",))
    assert declare(client, auth, source="charger", meaning="end").status_code == 404
    post(client, auth, "energy", ONE + f"{CAR},2026-11-02T06:10:00,charge,30,kWh,true,wall,charger\n")
    assert declare(client, auth, source="charger", meaning="end").status_code == 200


def test_10_another_owner_is_not_affected_and_the_log_entry_is_never_updated(client, auth):
    add_vehicles(client, auth)
    declare(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    add_vehicles(client, other)
    refused = post(client, other, "energy", dates_file(("2026-11-02", 30, "card")))
    assert refused.status_code == 422
    with client.session_factory() as s:
        before = [(e.id, e.note, e.decided_at) for e in s.scalars(select(DecisionLog))]
        assert s.scalar(select(func.count()).select_from(Flag)) == 0
    assert declare(client, auth, source="card", meaning="posted_date", lag_days=1).status_code == 200
    with client.session_factory() as s:
        after = [(e.id, e.note, e.decided_at) for e in s.scalars(select(DecisionLog))]
    assert after[: len(before)] == before and len(after) == len(before) + 1
