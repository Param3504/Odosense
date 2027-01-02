from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import DecisionLog, EnergyEvent, EnergyPrice, Vehicle
from app.services import rebuild as rebuild_module
from test_date_only import CAR
from test_refusal_words import row_counts
from test_upload import add_vehicles, auth, make_owner, post

API = Path(__file__).resolve().parents[2] / "frontend" / "src" / "api.ts"
END = "Nothing was changed."


def body_of(response):
    detail = response.json()["detail"]
    assert isinstance(detail, dict), detail
    return detail


def one_car(client, auth):
    add_vehicles(client, auth)
    with client.session_factory() as s:
        return s.scalars(select(Vehicle)).one().id


def add_fill(client, vehicle_id):
    with client.session_factory() as s:
        car = s.get(Vehicle, vehicle_id)
        event = EnergyEvent(
            owner_id=car.owner_id,
            vehicle_id=car.id,
            occurred_at=datetime(2026, 11, 5, 12),
            event_type="refuel",
            energy_type="petrol",
            quantity=10,
            unit="litre",
        )
        s.add(event)
        s.commit()
        return event.id


NOT_FOUND_CALLS = (
    ("POST", "/energy-events/999999/review", {"status": "confirmed"}),
    ("POST", "/energy-events/999999/odometer", {"status": "confirmed"}),
    ("POST", "/energy-events/999999/time", {"status": "confirmed"}),
    ("POST", "/energy-events/999999/full", {"is_full": True, "note": "x"}),
    ("DELETE", "/prices/999999", None),
    ("POST", "/vehicles/999999/baseline/confirm", {"note": "x"}),
    ("DELETE", "/vehicles/999999/steady-ratio", None),
)


@pytest.mark.parametrize("method,path,body", NOT_FOUND_CALLS)
def test_1_every_not_found_case_says_nothing_was_changed_and_asks_for_a_reload(client, auth, method, path, body):
    add_vehicles(client, auth)
    response = client.request(method, path, json=body, headers=auth) if body is not None else client.request(method, path, headers=auth)
    assert response.status_code == 404, response.text
    detail = body_of(response)
    assert detail["sentence"].endswith(END) and detail["reload"] is True and detail["nothing_changed"] is True
    assert detail["items"] == []
    assert "{" not in detail["sentence"] and "404" not in detail["sentence"]


def test_1b_a_known_car_is_named_where_the_item_is_missing(client, auth):
    vid = one_car(client, auth)
    for method, path in (
        ("DELETE", f"/vehicles/{vid}/baseline"),
        ("DELETE", f"/vehicles/{vid}/steady-ratio"),
        ("DELETE", f"/vehicles/{vid}/registration/999"),
    ):
        response = client.request(method, path, json={"note": "x"}, headers=auth)
        assert response.status_code == 404, response.text
        detail = body_of(response)
        assert detail["sentence"].startswith(CAR) and detail["sentence"].endswith(END) and detail["reload"] is True
    none = client.post(f"/vehicles/{vid}/baseline/confirm", json={"note": "x"}, headers=auth)
    assert none.status_code == 409 and CAR in body_of(none)["sentence"]
    review = client.post(f"/vehicles/{vid}/steady-ratio/review", json={"note": "x"}, headers=auth)
    assert review.status_code == 409 and body_of(review)["sentence"].startswith(CAR)


def test_2_a_409_from_the_state_sentences_leaves_the_stored_rows_unchanged(client, auth):
    vid = one_car(client, auth)
    before = row_counts(client)
    for path, body in (
        (f"/vehicles/{vid}/baseline/confirm", {"note": "x"}),
        (f"/vehicles/{vid}/steady-ratio/review", {"note": "x"}),
        (f"/vehicles/{vid}/retire", {"retired_on": "2099-01-01"}),
    ):
        response = client.post(path, json=body, headers=auth)
        assert response.status_code in (409, 422)
        detail = body_of(response)
        assert detail["nothing_changed"] is True and detail["sentence"].endswith(END)
    assert row_counts(client) == before


def test_3_a_get_refusal_keeps_its_plain_string(client, auth):
    add_vehicles(client, auth)
    response = client.get("/fleet/decisions", params={"vehicle_id": 999999}, headers=auth)
    assert response.status_code == 404 and response.json()["detail"] == "vehicle not found"
    days = client.get("/vehicles/999999/days", headers=auth)
    assert days.status_code == 404 and days.json()["detail"] == "vehicle not found"


def test_3b_a_missing_or_wrong_token_is_not_wrapped(client):
    response = client.post("/vehicles/1/baseline/confirm", json={"note": "x"})
    assert response.status_code == 401 and isinstance(response.json()["detail"], str)
    wrong = client.post("/vehicles/1/baseline/confirm", json={"note": "x"}, headers={"Authorization": "Bearer nope"})
    assert wrong.status_code == 401 and isinstance(wrong.json()["detail"], str)


def test_4_a_500_keeps_its_own_sentence_once(client, auth, monkeypatch):
    from test_reference import car_with, view

    car_id = car_with(client, [14, 14, 14, 14])
    from app.routers import vehicles as vehicles_router

    def boom(*args, **kwargs):
        raise RuntimeError

    monkeypatch.setattr(vehicles_router, "rebuild_with_summary", boom)
    efficiency = view(client, auth, car_id)["proposal"]["efficiency"]
    response = client.post(
        f"/vehicles/{car_id}/reference/confirm", json={"efficiency": efficiency, "note": "x"}, headers=auth
    )
    assert response.status_code == 500
    detail = body_of(response)
    assert detail["sentence"] == "the reference could not be applied; nothing was changed"
    assert detail["sentence"].lower().count("nothing was changed") == 1 and detail["reload"] is False


def test_5_the_client_prints_a_sentence_and_never_a_status_or_json():
    text = API.read_text()
    assert "typeof (detail as Refusal).sentence === \"string\"" in text
    assert "response.status}" not in text and "JSON.stringify(detail" not in text
    assert "`${response.status}" not in text


def test_6_another_owners_id_is_a_404_in_the_same_words_as_a_missing_one(client, auth):
    vid = one_car(client, auth)
    event = add_fill(client, vid)
    other = make_owner(client, "B Cabs", "token-b")
    theirs = client.post(f"/energy-events/{event}/review", json={"status": "confirmed"}, headers=other)
    missing = client.post("/energy-events/999999/review", json={"status": "confirmed"}, headers=other)
    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json()
    assert CAR not in str(theirs.json())
    with client.session_factory() as s:
        assert s.scalar(select(DecisionLog.id)) is None
        assert s.scalar(select(EnergyPrice.id)) is None
