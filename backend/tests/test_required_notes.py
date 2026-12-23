from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import DecisionLog, Owner, SteadyRatioConfirmation, TripReview
from app.services import decisions
from app.timeutil import now_ist
from test_decisions import log, trip_id_for
from test_duplicates import later_id, pair_under_capacity
from test_energy import i4_car, i4_fills
from test_ratio import api_car, noisy, set_confirmed_at
from test_report import build, report
from test_trips import fast
from test_upload import auth, make_owner

BLANKS = ("", "   ", "x" * 501)


def trip_scene(client, auth):
    build(client, [("OOOOO", fast(km=412))])
    return f"/trips/{trip_id_for(client, 412)}/review", {"status": "excluded"}


def fill_scene(client, auth):
    build(client, [("OOOOO", pair_under_capacity)])
    return f"/energy-events/{later_id(client)}/review", {"status": "excluded"}


def ratio_scene(client, auth):
    car_id = api_car(client, noisy(27))
    return f"/vehicles/{car_id}/steady-ratio", {}


def baseline_scene(client, auth):
    car_id = i4_car(client)
    i4_fills(client, car_id, 13.0)
    return f"/vehicles/{car_id}/baseline/confirm", {}


def review_scene(client, auth):
    car_id = api_car(client, noisy(27))
    assert client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "first"}, headers=auth).status_code == 200
    set_confirmed_at(client, car_id, now_ist() - timedelta(days=65))
    client.post("/rebuild", headers=auth)
    return f"/vehicles/{car_id}/steady-ratio/review", {}


SCENES = (trip_scene, fill_scene, ratio_scene, baseline_scene, review_scene)


def stored(client):
    with client.session_factory() as s:
        return [(r.kind, r.note) for r in s.scalars(select(DecisionLog).order_by(DecisionLog.id))]


@pytest.mark.parametrize("scene", SCENES)
def test_ao1_a_blank_whitespace_or_long_note_is_refused_and_writes_nothing(client, auth, scene):
    path, base = scene(client, auth)
    before = stored(client)
    for note in BLANKS:
        response = client.post(path, json={**base, "note": note}, headers=auth)
        assert response.status_code == 422, (path, len(note))
        assert "a note is required: say why" in response.text or "at most 500" in response.text
    assert client.post(path, json=base, headers=auth).status_code == 422
    if path.endswith("steady-ratio") or path.endswith("review") or path.endswith("confirm"):
        assert client.post(path, headers=auth).status_code == 422
    assert stored(client) == before
    if "/trips/" in path:
        with client.session_factory() as s:
            assert s.scalars(select(TripReview)).first() is None


@pytest.mark.parametrize("scene", SCENES)
def test_ao1_a_note_is_accepted_and_the_entry_carries_it(client, auth, scene):
    path, base = scene(client, auth)
    before = len(stored(client))
    response = client.post(path, json={**base, "note": "  looked at the paperwork  "}, headers=auth)
    assert response.status_code == 200, response.text
    entries = stored(client)
    assert len(entries) == before + 1 and entries[-1][1] == "looked at the paperwork"


def test_ao1_the_blank_note_message_is_the_stated_text(client, auth):
    path, base = trip_scene(client, auth)
    response = client.post(path, json={**base, "note": "  "}, headers=auth)
    assert "a note is required: say why" in response.text


def test_ao2_the_optional_decisions_still_work_without_a_note_and_say_so(client, auth):
    build(client, [("OOOOO", fast(km=412))])
    trip = trip_id_for(client, 412)
    assert client.post(f"/trips/{trip}/review", json={"status": "confirmed"}, headers=auth).status_code == 200
    entry = log(client)[-1]
    assert entry.note is None
    assert decisions.decision_text(entry).endswith("No note given.")


def test_ao2_keep_both_and_keep_as_entered_need_no_note(client, auth):
    build(client, [("OOOOO", pair_under_capacity)])
    event = later_id(client)
    assert client.post(f"/energy-events/{event}/review", json={"status": "confirmed"}, headers=auth).status_code == 200


def test_ao3_a_ratio_review_writes_one_entry_with_the_confirmations_km_a_week(client, auth):
    path, base = review_scene(client, auth)
    confirmed = [e for e in log(client) if e.kind == "ratio_confirmed"][0]
    assert client.post(path, json={"note": "still right"}, headers=auth).status_code == 200
    reviewed = [e for e in log(client) if e.kind == "ratio_reviewed"]
    assert len(reviewed) == 1
    entry = reviewed[0]
    assert entry.item_kind == "ratio" and entry.choice == "reviewed" and entry.leaves_evidence_out is True
    assert entry.reverses_id is None and entry.note == "still right"
    assert entry.effect["ignored_km_per_week"] == confirmed.effect["ignored_km_per_week"]
    assert entry.effect["ignored_km_per_week"] is not None
    assert "keeps taking off about" in decisions.decision_text(entry)
    vehicle_id = int(path.split("/")[2])
    assert client.delete(f"/vehicles/{vehicle_id}/steady-ratio", headers=auth).status_code == 200
    removed = [e for e in log(client) if e.kind == "ratio_removed"][0]
    assert removed.reverses_id == entry.id


def add_entry(client, days_ago):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).first()
        moment = now_ist() - timedelta(days=days_ago)
        s.add(DecisionLog(owner_id=owner.id, vehicle_id=1, kind="trip_review", item_kind="trip", item_id=days_ago,
                          item_date=moment.date(), choice="excluded", note="why", effect={"distance_km": 1},
                          leaves_evidence_out=True, reverses_id=None, decided_at=moment))
        s.commit()


def test_ao4_a_decision_made_today_on_a_stale_feed_counts_in_the_headline(client, auth):
    path, base = trip_scene(client, auth)
    assert client.post(path, json={**base, "note": "paper"}, headers=auth).status_code == 200
    data = report(client, auth)
    assert data["headline"]["freshness"]["stale"] is True
    decided = data["headline"]["decisions"]
    assert decided["week_count"] == 1 and decided["leaving_evidence_out"] == 1
    assert decided["to"] == now_ist().date().isoformat()
    assert decided["from"] == (now_ist().date() - timedelta(days=6)).isoformat()


def test_ao5_eight_days_ago_is_out_and_six_days_ago_is_in(client, auth):
    build(client, ["OOO"])
    add_entry(client, 8)
    assert report(client, auth)["headline"]["decisions"]["week_count"] == 0
    add_entry(client, 6)
    assert report(client, auth)["headline"]["decisions"]["week_count"] == 1
    add_entry(client, 7)
    assert report(client, auth)["headline"]["decisions"]["week_count"] == 1


def test_ao6_a_report_with_no_data_still_carries_the_decisions_headline(client, auth):
    data = report(client, auth)
    assert data["week_start"] is None
    assert data["headline"]["decisions"]["week_count"] == 0
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(DecisionLog(owner_id=owner.id, vehicle_id=1, kind="trip_review", item_kind="trip", item_id=1,
                          item_date=None, choice="excluded", note="why", effect={"distance_km": 1},
                          leaves_evidence_out=True, reverses_id=None, decided_at=now_ist()))
        s.commit()
    data = report(client, auth)
    assert data["week_start"] is None and data["headline"]["decisions"]["week_count"] == 1
