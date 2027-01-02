import pytest
from sqlalchemy import func, select

from app.models import (
    DecisionLog,
    EnergyEventOdometerReview,
    EnergyEventReview,
    EnergyEventTimeReview,
    OdometerReadingReview,
    OdometerStepReset,
)
from app.routers import energy as energy_router
from app.routers import readings as readings_router
from test_energy import typo_car, upload_held_case
from test_fill_time import scene as fill_scene
from test_fill_time import time_review
from test_readings import review, scene as reading_scene
from test_report import report
from test_steps import post as record_reset
from test_steps import run, stepped
from test_upload import auth, make_owner


def log(client, kind=None):
    with client.session_factory() as s:
        query = select(DecisionLog).order_by(DecisionLog.id)
        if kind:
            query = query.where(DecisionLog.kind == kind)
        return list(s.scalars(query))


def count(client, model):
    with client.session_factory() as s:
        return s.scalar(select(func.count()).select_from(model))


def held_fill(client, auth):
    vid = upload_held_case(client, auth)
    assert client.patch(f"/vehicles/{vid}", json={"capacity_qty": 40}, headers=auth).status_code == 200
    event = client.get(f"/vehicles/{vid}/days", headers=auth).json()["held_events"][0]["event_id"]
    return vid, event


def fill_review(client, auth, event, **body):
    return client.post(f"/energy-events/{event}/review", json=body, headers=auth)


def car_row(client, auth, vid):
    return next(c for c in report(client, auth)["cars"] if c["vehicle_id"] == vid)


def test_bb1_a_held_reading_corrected_needs_a_note_and_the_entry_has_both_figures(client, auth):
    car_id, ids = reading_scene(client, [1000, 1020, 1200], [100, 100])
    refused = review(client, auth, ids[1], status="corrected", corrected_km=1100)
    assert refused.status_code == 422 and refused.json()["detail"]["sentence"] == "A note is required: say why. Nothing was changed."
    blank = review(client, auth, ids[1], status="corrected", corrected_km=1100, note="  ")
    assert blank.status_code == 422
    assert count(client, OdometerReadingReview) == 0 and log(client) == []
    assert report(client, auth)["checks"]["odometer_readings_held"][0]["reading_id"] == ids[1]
    done = review(client, auth, ids[1], status="corrected", corrected_km=1100, note="digits swapped")
    assert done.status_code == 200
    entry = log(client, "reading_review")[0]
    effect = entry.effect
    assert effect["uploaded"] == 1020 and effect["corrected"] == 1100 and effect["unit"] == "km"
    assert effect["moved"] == 80 and effect["released_hold"] is True
    assert entry.leaves_evidence_out is True and entry.note == "digits swapped"
    assert effect["before_figures"]["days"][0]["state"] == "interval"
    assert effect["after_figures"]["days"][0]["state"] == "ok"
    assert effect["text"].startswith("Corrected the odometer reading of 2026-11-02T12:00:00 from 1020 km to 1100 km: ")
    assert "(interval) to 0 km (ok)" in effect["text"]
    row = car_row(client, auth, car_id)["corrections"]
    assert len(row) == 1
    assert row[0]["kind"] == "reading" and row[0]["uploaded"] == 1020 and row[0]["corrected"] == 1100
    assert row[0]["unit"] == "km" and row[0]["note"] == "digits swapped" and row[0]["day"] == "2026-11-02"


def test_bb1_a_confirmed_reading_corrected_shows_the_gap_before_and_after(client, auth):
    car_id, ids = reading_scene(client, [1000, 1020, 1200], [100, 100])
    assert review(client, auth, ids[1], status="confirmed").status_code == 200
    done = review(client, auth, ids[1], status="corrected", corrected_km=1100, note="typed wrong")
    assert done.status_code == 200
    entry = log(client, "reading_review")[-1]
    assert "unexplained km on 2026-11-03 went from 80 km (gap) to 0 km (ok)" in entry.effect["text"]
    assert entry.effect["released_hold"] is False and entry.leaves_evidence_out is True


def test_bb2_a_small_correction_of_a_reviewed_reading_needs_no_note_a_large_one_does(client, auth):
    car_id, ids = reading_scene(client, [1000, 1020, 1200], [100, 100])
    assert review(client, auth, ids[1], status="confirmed").status_code == 200
    assert review(client, auth, ids[1], status="corrected", corrected_km=1023).status_code == 200
    assert review(client, auth, ids[1], status="corrected", corrected_km=1026).status_code == 422
    assert review(client, auth, ids[1], status="corrected", corrected_km=1026, note="checked the photo").status_code == 200
    assert [e.note for e in log(client, "reading_review")] == [None, None, "checked the photo"]


def test_bb3_a_held_fill_corrected_needs_a_note_and_the_entry_has_both_quantities(client, auth):
    vid, event = held_fill(client, auth)
    refused = fill_review(client, auth, event, status="corrected", corrected_quantity=40)
    assert refused.status_code == 422 and refused.json()["detail"]["sentence"] == "A note is required: say why. Nothing was changed."
    assert count(client, EnergyEventReview) == 0 and log(client, "fill_review") == []
    done = fill_review(client, auth, event, status="corrected", corrected_quantity=40, note="can was 40 litre")
    assert done.status_code == 200
    entry = log(client, "fill_review")[-1]
    effect = entry.effect
    assert effect["uploaded"] == 55 and effect["corrected"] == 40 and effect["unit"] == "litre"
    assert effect["moved"] == 15 and effect["released_hold"] is True and entry.leaves_evidence_out is True
    assert set(effect["before_figures"]) == {"days", "window", "open_flags", "fill_held"}
    assert effect["before_figures"]["fill_held"] is True and effect["after_figures"]["fill_held"] is False
    assert effect["text"].startswith("Corrected a fill of 55 litre on 2026-11-02 to 40 litre")
    rows = car_row(client, auth, vid)["corrections"]
    assert rows[0]["kind"] == "fill_quantity" and rows[0]["uploaded"] == 55 and rows[0]["corrected"] == 40
    assert rows[0]["unit"] == "litre"


def test_bb4_a_reviewed_fill_needs_a_note_only_beyond_the_energy_tolerance(client, auth):
    vid, event = held_fill(client, auth)
    assert fill_review(client, auth, event, status="confirmed", note="big can").status_code == 200
    assert fill_review(client, auth, event, status="corrected", corrected_quantity=49.5).status_code == 200
    refused = fill_review(client, auth, event, status="corrected", corrected_quantity=44)
    assert refused.status_code == 422
    assert fill_review(client, auth, event, status="corrected", corrected_quantity=44, note="receipt").status_code == 200


def test_bb5_a_fill_odometer_needs_a_note_beyond_the_tolerance(client, auth):
    car_id, event = typo_car(client)
    url = f"/energy-events/{event}/odometer"
    assert client.post(url, json={"status": "corrected", "reading_km": 5061}, headers=auth).status_code == 200
    refused = client.post(url, json={"status": "corrected", "reading_km": 5110}, headers=auth)
    assert refused.status_code == 422 and refused.json()["detail"]["sentence"] == "A note is required: say why. Nothing was changed."
    ok = client.post(url, json={"status": "corrected", "reading_km": 50060, "note": "extra zero"}, headers=auth)
    assert ok.status_code == 200
    entry = log(client, "fill_odometer_review")[-1]
    assert entry.effect["uploaded"] == 5060 and entry.effect["corrected"] == 50060
    assert entry.effect["moved"] == 45000 and entry.effect["released_hold"] is True
    assert entry.effect["text"].startswith("Corrected the odometer figure on the fill of")
    rows = car_row(client, auth, car_id)["corrections"]
    assert rows[0]["kind"] == "fill_odometer" and rows[0]["corrected"] == 50060


def test_bb6_a_fill_time_needs_a_note_only_when_it_moves_to_another_day(client, auth):
    event = fill_scene(client, auth, "10:30:00")
    refused = time_review(client, auth, event, status="corrected", corrected_at="2026-11-05T08:00:00")
    assert refused.status_code == 422 and refused.json()["detail"]["sentence"] == "A note is required: say why. Nothing was changed."
    assert count(client, EnergyEventTimeReview) == 0 and log(client, "fill_time_review") == []
    moved = time_review(client, auth, event, status="corrected", corrected_at="2026-11-05T08:00:00", note="clock was a day off")
    assert moved.status_code == 200
    entry = log(client, "fill_time_review")[-1]
    assert entry.effect["uploaded"] == "2026-11-04T10:30:00" and entry.effect["corrected"] == "2026-11-05T08:00:00"
    assert entry.effect["unit"] == "minutes" and entry.effect["moved"] == 1290
    assert entry.effect["text"].startswith("Corrected the time of a fill from 2026-11-04T10:30:00 to 2026-11-05T08:00:00")
    assert [d["day"] for d in entry.effect["before_figures"]["days"]] == ["2026-11-04", "2026-11-05"]


def test_bb6_a_same_day_time_correction_needs_no_note(client, auth):
    event = fill_scene(client, auth, "10:30:00")
    same = time_review(client, auth, event, status="corrected", corrected_at="2026-11-04T10:50:00")
    assert same.status_code == 200
    assert log(client, "fill_time_review")[-1].note is None


def test_bb7_a_correction_that_raises_the_gap_does_not_leave_evidence_out(client, auth):
    car_id, ids = reading_scene(client, [1000, 1020, 1200], [100, 100])
    assert review(client, auth, ids[1], status="confirmed").status_code == 200
    done = review(client, auth, ids[1], status="corrected", corrected_km=1010, note="checked")
    assert done.status_code == 200
    entry = log(client, "reading_review")[-1]
    assert entry.effect["released_hold"] is False and entry.leaves_evidence_out is False
    assert "from 80 km (gap) to 90 km (gap)" in entry.effect["text"]


@pytest.mark.parametrize("route", ["reading", "fill", "odometer", "time", "reset", "reset_removed"])
def test_bb8_a_failed_rebuild_stores_nothing_and_no_entry(client, auth, monkeypatch, route):
    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    if route == "reading":
        _, ids = reading_scene(client, [1000, 1020, 1200], [100, 100])
        before = len(log(client))
        monkeypatch.setattr(readings_router, "rebuild", broken)
        response = review(client, auth, ids[1], status="corrected", corrected_km=1100, note="checked")
        assert response.status_code == 500 and count(client, OdometerReadingReview) == 0
    elif route == "fill":
        _, event = held_fill(client, auth)
        before = len(log(client))
        monkeypatch.setattr(energy_router, "rebuild", broken)
        response = fill_review(client, auth, event, status="corrected", corrected_quantity=40, note="checked")
        assert response.status_code == 500 and count(client, EnergyEventReview) == 0
    elif route == "odometer":
        _, event = typo_car(client)
        before = len(log(client))
        monkeypatch.setattr(energy_router, "rebuild", broken)
        response = client.post(
            f"/energy-events/{event}/odometer", json={"status": "corrected", "reading_km": 50060, "note": "x"}, headers=auth
        )
        assert response.status_code == 500 and count(client, EnergyEventOdometerReview) == 0
    elif route == "time":
        event = fill_scene(client, auth, "10:30:00")
        before = len(log(client))
        monkeypatch.setattr(energy_router, "rebuild", broken)
        response = time_review(client, auth, event, status="corrected", corrected_at="2026-11-04T08:00:00")
        assert response.status_code == 500 and count(client, EnergyEventTimeReview) == 0
    elif route == "reset":
        _, ids = run(client, stepped())
        before = len(log(client))
        monkeypatch.setattr(readings_router, "rebuild", broken)
        response = record_reset(client, auth, ids[6])
        assert response.status_code == 500 and count(client, OdometerStepReset) == 0
    else:
        _, ids = run(client, stepped())
        assert record_reset(client, auth, ids[6]).status_code == 200
        before = len(log(client))
        monkeypatch.setattr(readings_router, "rebuild", broken)
        response = client.request(
            "DELETE", f"/odometer-readings/{ids[6]}/reset", json={"note": "put back"}, headers=auth
        )
        assert response.status_code == 500
        with client.session_factory() as s:
            assert s.scalars(select(OdometerStepReset)).one().removed_at is None
    assert len(log(client)) == before


def test_bb9_confirmed_and_excluded_behave_as_before(client, auth):
    vid, event = held_fill(client, auth)
    assert fill_review(client, auth, event, status="confirmed").status_code == 200
    kept = log(client, "fill_review")[-1]
    assert kept.choice == "confirmed" and "text" not in kept.effect and kept.leaves_evidence_out is False
    assert fill_review(client, auth, event, status="excluded").status_code == 422
    _, ids = reading_scene(client, [1000, 1020, 1200], [100, 100], registration="KA01AA0009")
    assert review(client, auth, ids[1], status="confirmed").status_code == 200
    assert log(client, "reading_review")[-1].note is None and "text" not in log(client, "reading_review")[-1].effect


def test_bb10_another_owners_item_is_404_and_a_read_writes_nothing(client, auth):
    _, ids = reading_scene(client, [1000, 1020, 1200], [100, 100])
    make_owner(client, "B Cabs", "token-b")
    other = {"Authorization": "Bearer token-b"}
    response = client.post(
        f"/odometer-readings/{ids[1]}/review",
        json={"status": "corrected", "corrected_km": 1100, "note": "x"},
        headers=other,
    )
    assert response.status_code == 404
    before = (len(log(client)), count(client, OdometerReadingReview))
    report(client, auth)
    assert (len(log(client)), count(client, OdometerReadingReview)) == before
    assert report(client, other)["cars"] == []


def test_bb_a_note_over_the_limit_is_refused_even_when_none_is_needed(client, auth):
    car_id, ids = reading_scene(client, [1000, 1020, 1200], [100, 100])
    assert review(client, auth, ids[1], status="confirmed").status_code == 200
    long = review(client, auth, ids[1], status="corrected", corrected_km=1023, note="x" * 501)
    assert long.status_code == 422 and "at most 500" in str(long.json()["detail"])
