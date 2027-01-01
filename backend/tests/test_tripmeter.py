import json
from shownless import no_period
from datetime import datetime, timedelta

from sqlalchemy import func, select

from app.config import Settings
from app.db import Base
from app.engine.tripmeter import Point, find_trip_meter
from app.models import Flag, OdometerReading, OdometerReadingResult, Owner, Vehicle, VehicleEvent
from app.services.rebuild import rebuild
from test_readings import NOW, at, days_of, results_of, review, scene
from test_report import report
from test_upload import auth, make_owner


def base(count=12):
    return [100000.0 + 100 * i for i in range(count)]


def lows(*pairs):
    figures = base()
    for index, km in pairs:
        figures[index] = km
    return figures


THREE = ((3, 35.0), (6, 140.0), (9, 60.0))


def run(client, figures, **kwargs):
    return scene(client, figures, [100.0] * (len(figures) - 1), **kwargs)


def kinds(client):
    with client.session_factory() as s:
        return [f.kind for f in s.scalars(select(Flag))]


def note_rows(client, auth):
    return report(client, auth)["checks"]["odometer_trip_meter"]


def test_ar1_three_lows_on_separate_days_are_one_trip_meter_note_and_no_backward_day(client, auth):
    car_id, ids = run(client, lows(*THREE))
    body = report(client, auth)
    notes = body["checks"]["odometer_trip_meter"]
    assert len(notes) == 1
    note = notes[0]
    assert note["count"] == 3 and note["dates"] == ["2026-11-04", "2026-11-07", "2026-11-10"]
    assert [r["reading_km"] for r in note["readings"]] == [35.0, 140.0, 60.0]
    assert note["level_km"] == 100200.0
    assert note["text"] == (
        "KA01AA0001: 3 readings look like a trip meter (figures 35.0 to 140.0 km against an odometer near "
        "100200.0 km) on 2026-11-04, 2026-11-07, 2026-11-10. They are held out of the odometer series; "
        "nothing was changed."
    )
    stored = results_of(client, car_id)
    assert [(r.state, r.hold_reason) for r in stored] == [("held", "trip_meter")] * 3
    assert all(r.used_km is None for r in stored)
    days = days_of(client, car_id)
    assert all(r.problem != "odometer_backward" for r in days.values())
    assert "odometer_problem" not in kinds(client)
    held = body["checks"]["odometer_readings_held"]
    assert [h["hold_reason"] for h in held] == ["trip_meter"] * 3
    assert no_period(body["headline"]["odometer_trip_meter"]) == {
        "count": 1,
        "cars": [{"vehicle_id": car_id, "registration": "KA01AA0001"}],
    }
    assert {"kind": "readings_held", "count": 3} in body["headline"]["waiting_for_you"]["items"]
    assert all(days[d].reason == "reading_held" for d in (4, 5, 7, 8, 10, 11) if days[d].state == "interval")


def test_ar2_two_lows_in_a_row_keep_todays_behaviour(client, auth):
    car_id, ids = run(client, lows((4, 35.0), (5, 50.0)))
    assert note_rows(client, auth) == []
    days = days_of(client, car_id)
    assert days[5].problem == "odometer_backward"
    assert "odometer_problem" in kinds(client)
    assert results_of(client, car_id) == []


def test_ar3_three_lows_that_never_come_back_keep_odometer_backward(client, auth):
    car_id, ids = run(client, lows((9, 35.0), (10, 50.0), (11, 60.0)))
    assert note_rows(client, auth) == []
    assert days_of(client, car_id)[10].problem == "odometer_backward"
    assert "odometer_problem" in kinds(client)


def test_ar3_one_low_at_the_end_of_the_series_is_backward_as_before(client, auth):
    car_id, ids = run(client, lows((11, 35.0)))
    assert note_rows(client, auth) == []
    assert days_of(client, car_id)[12].problem == "odometer_backward"


def test_ar4_a_reset_event_between_means_no_low_reading(client, auth):
    car_id, ids = run(client, lows(*THREE))
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(VehicleEvent(owner_id=owner.id, vehicle_id=car_id, kind="odometer_reset", effective_at=at(4, 6)))
        s.commit()
        rebuild(s, owner.id, {car_id}, None, NOW, "data_changed")
        s.commit()
    assert note_rows(client, auth) == []
    assert all(r.hold_reason != "trip_meter" for r in results_of(client, car_id))


def held_ids(client, car_id):
    return [r.odometer_reading_id for r in results_of(client, car_id) if r.state == "held"]


def test_ar5_a_corrected_reading_joins_the_series_and_the_note_count_drops(client, auth):
    car_id, ids = run(client, lows(*THREE))
    first, second, third = ids[3], ids[6], ids[9]
    done = review(client, auth, first, status="corrected", corrected_km=100420.0, note="checked")
    assert done.status_code == 200
    assert set(held_ids(client, car_id)) == {second, third}
    notes = note_rows(client, auth)
    assert len(notes) == 1 and notes[0]["count"] == 2
    assert review(client, auth, second, status="corrected", corrected_km=100620.0, note="checked").status_code == 200
    assert note_rows(client, auth)[0]["count"] == 1
    assert review(client, auth, third, status="corrected", corrected_km=100920.0, note="checked").status_code == 200
    assert note_rows(client, auth) == []
    assert report(client, auth)["headline"]["odometer_trip_meter"]["count"] == 0


def test_ar6_confirming_one_puts_it_back_and_the_day_shows_backward(client, auth):
    car_id, ids = run(client, lows(*THREE))
    first, second, third = ids[3], ids[6], ids[9]
    assert review(client, auth, first, status="confirmed").status_code == 200
    assert set(held_ids(client, car_id)) == {second, third}
    assert note_rows(client, auth)[0]["count"] == 2
    days = days_of(client, car_id)
    assert any(r.problem == "odometer_backward" for r in days.values())


def test_ar7_stored_readings_are_never_changed(client, auth):
    figures = lows(*THREE)
    car_id, ids = run(client, figures)
    review(client, auth, ids[3], status="corrected", corrected_km=100300.0, note="checked")
    with client.session_factory() as s:
        stored = {r.id: r.reading_km for r in s.scalars(select(OdometerReading))}
    assert [stored[i] for i in ids] == figures


def test_ar8_two_owners_reads_write_nothing_and_no_accusing_words(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    car_id, ids = run(client, lows(*THREE))
    assert report(client, other)["checks"]["odometer_trip_meter"] == []

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    body = report(client, auth)
    assert counts() == before
    text = json.dumps(body).lower()
    for word in ("driver", "tampering", "theft"):
        assert word not in text


def test_ar9_one_isolated_reading_is_still_a_wrong_reading(client, auth):
    car_id, ids = scene(client, [1000, 1020, 1200], [100, 100])
    stored = results_of(client, car_id)
    assert [(r.state, r.hold_reason) for r in stored] == [("held", "wrong_reading")]
    held = report(client, auth)["checks"]["odometer_readings_held"]
    assert held[0]["hold_reason"] == "wrong_reading"
    assert report(client, auth)["checks"]["odometer_trip_meter"] == []


def test_ar10_a_second_rebuild_gives_the_same_rows(client, auth):
    car_id, ids = run(client, lows(*THREE))
    first = [(r.odometer_reading_id, r.state, r.hold_reason, r.level_km, r.used_km) for r in results_of(client, car_id)]
    client.post("/rebuild", headers=auth)
    second = [(r.odometer_reading_id, r.state, r.hold_reason, r.level_km, r.used_km) for r in results_of(client, car_id)]
    assert first == second and len(first) == 3


def test_ar_fewer_lows_than_the_minimum_or_spread_over_the_period_are_not_a_pattern(client, auth):
    car_id, ids = run(client, lows((3, 35.0), (9, 60.0)))
    assert note_rows(client, auth) == []
    assert client.put("/settings", json={"trip_meter_min_count": 2}, headers=auth).status_code == 200
    notes = note_rows(client, auth)
    assert len(notes) == 1 and notes[0]["count"] == 2


def point(i, km, reviewed=False):
    return Point(i, datetime(2026, 11, 1, 12) + timedelta(days=i), km, km, reviewed)


def test_ar_the_pure_function_needs_the_count_inside_the_period():
    settings = Settings()
    series = [point(i, 100000.0 + 100 * i) for i in range(40)]
    for i in (3, 20, 37):
        series[i] = point(i, 35.0)
    assert find_trip_meter(series, [], Vehicle(), settings) == []
    series = [point(i, 100000.0 + 100 * i) for i in range(40)]
    for i in (3, 9, 15):
        series[i] = point(i, 35.0)
    found = find_trip_meter(series, [], Vehicle(), settings)
    assert [f["id"] for f in found] == [3, 9, 15]
    assert find_trip_meter(series, [], Vehicle(), Settings(trip_meter_low_share=0.0000001)) == []


def test_ar_settings_have_defaults_and_ranges(client, auth):
    items = {i["key"]: i for i in client.get("/settings", headers=auth).json()}
    assert items["trip_meter_low_share"]["default"] == 0.5
    assert items["trip_meter_min_count"]["default"] == 3 and items["trip_meter_period_days"]["default"] == 30
    for key, value in (("trip_meter_low_share", 0.95), ("trip_meter_min_count", 1), ("trip_meter_period_days", 5)):
        assert client.put("/settings", json={key: value}, headers=auth).status_code == 422
