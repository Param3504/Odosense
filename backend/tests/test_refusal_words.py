import re
from datetime import datetime

import pytest
from sqlalchemy import func, select

from app.db import Base
from app.models import RowConflict, TripReview
from test_bulk_conflicts import conflicts_of, counter, group_body, log, scene, states
from test_upload import add_vehicles, auth, make_owner, post


def row_counts(client):
    with client.session_factory() as s:
        return [s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables]


def leave_out_trip(client, conflict):
    with client.session_factory() as s:
        s.add(
            TripReview(
                owner_id=conflict.owner_id,
                vehicle_id=conflict.vehicle_id,
                gps_trip_id=conflict.subject_id,
                status="excluded",
                note="double",
                decided_at=datetime(2026, 12, 1),
            )
        )
        s.commit()


def use(client, auth, upload, **extra):
    return client.post(
        "/row-conflicts/bulk/use", json={**group_body(upload), "note": "the log says so", **extra}, headers=auth
    )


def test_ca1_a_blocked_trip_is_named_and_the_rest_can_be_decided_with_leave_out(client, auth, monkeypatch):
    vid, upload = scene(client, auth)
    target = conflicts_of(client)[5]
    leave_out_trip(client, target)
    before = row_counts(client)
    calls = counter(monkeypatch)
    refused = use(client, auth, upload)
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["nothing_changed"] is True and len(detail["items"]) == 1 and calls == []
    assert "KA01AA0001" in detail["sentence"] and "2026-11-06" in detail["sentence"]
    assert detail["sentence"].startswith("1 of the 20 cannot be used: the 60.0 km trip of ")
    assert "You can decide the other 19 now." in detail["sentence"]
    assert detail["others"] == 19
    assert detail["items"][0]["id"] == target.id and detail["items"][0]["car"] == "KA01AA0001"
    assert detail["items"][0]["date"] == "2026-11-06" and detail["items"][0]["figure_shown"] == "60.0 km"
    assert row_counts(client) == before and states(client) == ["open"] * 20
    done = use(client, auth, upload, leave_out=[target.id])
    assert done.status_code == 200 and done.json()["decided"] == 19 and done.json()["left_undecided"] == [target.id]
    assert len(calls) == 1
    assert states(client).count("open") == 1 and states(client).count("used") == 19
    entries = log(client)
    assert len(entries) == 19 and all("1 left undecided" in e.effect["text"] for e in entries)
    assert all("decided together with 18 others; 1 left undecided" in e.effect["text"] for e in entries)


def test_ca2_a_changed_count_says_so_and_asks_for_a_reload(client, auth):
    scene(client, auth)
    upload = conflicts_of(client)[0].upload_id
    response = client.post("/row-conflicts/bulk/keep", json=group_body(upload, 19), headers=auth)
    detail = response.json()["detail"]
    assert response.status_code == 409 and detail["reload"] is True
    assert detail["sentence"] == "20 conflicts now, you saw 19; reload the page. Nothing was changed."


def test_ca3_a_leave_out_that_omits_a_blocker_is_refused_again_naming_it(client, auth):
    vid, upload = scene(client, auth)
    rows = conflicts_of(client)
    leave_out_trip(client, rows[5])
    leave_out_trip(client, rows[7])
    again = use(client, auth, upload, leave_out=[rows[5].id])
    detail = again.json()["detail"]
    assert again.status_code == 409 and [i["id"] for i in detail["items"]] == [rows[7].id]
    assert "2026-11-08" in detail["sentence"] and states(client) == ["open"] * 20
    stranger = use(client, auth, upload, leave_out=[999999])
    assert stranger.status_code == 422 and "not in this group" in stranger.json()["detail"]["sentence"]


def refuse_bulk_count(client, auth):
    scene(client, auth)
    return client.post("/row-conflicts/bulk/keep", json=group_body(conflicts_of(client)[0].upload_id, 3), headers=auth)


def refuse_conflict_decided(client, auth):
    scene(client, auth)
    first = conflicts_of(client)[0].id
    assert client.post(f"/row-conflicts/{first}/keep", json={}, headers=auth).status_code == 200
    return client.post(f"/row-conflicts/{first}/use", json={"note": "x"}, headers=auth)


def refuse_trip_not_held(client, auth):
    scene(client, auth)
    return client.post(
        f"/trips/{conflicts_of(client)[0].subject_id}/review", json={"status": "excluded", "note": "x"}, headers=auth
    )


def refuse_reading_not_held(client, auth):
    scene(client, auth)
    from app.models import OdometerReading

    with client.session_factory() as s:
        reading = s.scalars(select(OdometerReading)).first().id
    return client.post(
        f"/odometer-readings/{reading}/review", json={"status": "confirmed", "note": "x"}, headers=auth
    )


def refuse_flag_missing(client, auth):
    return client.post("/flags/999/check", json={"note": "x"}, headers=auth)


def refuse_plate_missing(client, auth):
    return client.post("/unknown-plates/999/ignore", json={"note": "x"}, headers=auth)


def refuse_dismissal_no_rows(client, auth):
    body = {"kind": "energy", "code": "unknown_registration", "plate_key": "ZZ99", "expected_rows": 1, "note": "x"}
    return client.post("/upload-rejections/dismiss", json=body, headers=auth)


def refuse_match_missing(client, auth):
    return client.post("/registration-matches/999", json={"decision": "different_car"}, headers=auth)


def refuse_dismissal_reverse_missing(client, auth):
    return client.post("/upload-rejections/dismissals/999/reverse", json={"note": "x"}, headers=auth)


REFUSALS = [
    refuse_bulk_count,
    refuse_conflict_decided,
    refuse_trip_not_held,
    refuse_reading_not_held,
    refuse_flag_missing,
    refuse_plate_missing,
    refuse_dismissal_no_rows,
    refuse_match_missing,
    refuse_dismissal_reverse_missing,
]


@pytest.mark.parametrize("trigger", REFUSALS, ids=lambda f: f.__name__)
def test_ca4_every_refusal_is_a_sentence_with_a_reason_and_changes_nothing(client, auth, trigger):
    response = trigger(client, auth)
    assert response.status_code in (404, 409, 422), response.text
    detail = response.json()["detail"]
    assert isinstance(detail, dict) and isinstance(detail["sentence"], str)
    assert detail["nothing_changed"] is True and isinstance(detail["reload"], bool) and isinstance(detail["items"], list)
    sentence = detail["sentence"]
    assert str(response.status_code) not in sentence and "{" not in sentence and "}" not in sentence
    assert not re.fullmatch(r"\D*\d+\D*", sentence) and len(sentence.split()) >= 5


def test_ca4_a_second_refusal_of_the_same_call_writes_nothing(client, auth):
    refuse_conflict_decided(client, auth)
    before = row_counts(client)
    first = conflicts_of(client)[0].id
    client.post(f"/row-conflicts/{first}/use", json={"note": "x"}, headers=auth)
    assert row_counts(client) == before


def test_ca5_another_owners_item_gets_the_same_sentence_as_a_missing_one(client, auth):
    scene(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    theirs = client.post(
        f"/trips/{conflicts_of(client)[0].subject_id}/review", json={"status": "excluded", "note": "x"}, headers=other
    )
    missing = client.post("/trips/999999/review", json={"status": "excluded", "note": "x"}, headers=other)
    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json()
    assert theirs.json()["detail"]["sentence"] == "That item is no longer there; reload."


def test_ca6_a_framework_validation_error_has_the_same_shape_and_no_raw_list(client, auth):
    scene(client, auth)
    trip = conflicts_of(client)[0].subject_id
    response = client.post(f"/trips/{trip}/review", json={"status": 5, "note": "x"}, headers=auth)
    detail = response.json()["detail"]
    assert response.status_code == 422 and isinstance(detail, dict)
    assert detail["sentence"].startswith("The status was not accepted: ")
    assert detail["sentence"].endswith("nothing was changed.") and detail["nothing_changed"] is True
    assert "loc" not in response.text and "type" not in response.text


def test_ca7_the_settings_answer_keeps_its_errors_list_and_has_no_detail(client, auth):
    add_vehicles(client, auth)
    response = client.put("/settings", json={"trip_max_speed_kmh": 59}, headers=auth)
    assert response.status_code == 422
    body = response.json()
    assert "detail" not in body and body["errors"][0]["key"] == "trip_max_speed_kmh"


def test_ca8_reads_never_write(client, auth):
    scene(client, auth)
    before = row_counts(client)
    client.get("/flags/999", headers=auth)
    client.get("/fleet/report", headers=auth)
    assert row_counts(client) == before
