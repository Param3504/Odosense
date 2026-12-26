from datetime import timedelta

from sqlalchemy import select

from app.models import VehicleAlias
from app.timeutil import now_ist
from test_registration_record import car_id, readings, record, log
from test_upload import add_vehicles, auth

TYPED = "MH 12 AB 1234"


def period(client, auth):
    today = now_ist().date()
    return client.get(
        "/fleet/decisions",
        params={"start": (today - timedelta(days=30)).isoformat(), "end": today.isoformat()},
        headers=auth,
    ).json()


def test_az1_a_source_decision_is_listed_last_under_fleet_and_sources(client, auth):
    add_vehicles(client, auth)
    vid = car_id(client, auth, "KA01AA0001")
    readings(client, auth, "KA01AA0001")
    assert record(client, auth, vid).status_code == 200
    created = client.post(
        "/sources", json={"name": "app", "coverage": "paid_only", "note": "platform trips only"}, headers=auth
    )
    assert created.status_code == 201
    body = period(client, auth)
    group = body["cars"][-1]
    assert group["registration"] == "Fleet and sources" and group["vehicle_id"] is None
    assert len(body["cars"]) == 2 and body["cars"][0]["vehicle_id"] == vid
    entry = group["decisions"][0]
    assert entry["kind"] == "source_recorded" and entry["note"] == "platform trips only"
    assert entry["leaves_evidence_out"] is True
    assert entry["text"].startswith("source app recorded as paid_only, priority 100")
    assert "Note: platform trips only" in entry["text"]
    assert group["count"] == 1 and group["leaving_evidence_out"] == 1 and group["without_note"] == 0
    assert body["totals"]["count"] == 2
    assert body["totals"]["leaving_evidence_out"] == group["leaving_evidence_out"] + body["cars"][0]["leaving_evidence_out"]


def test_az1_the_group_is_absent_when_it_has_no_entry_and_a_car_filter_leaves_it_out(client, auth):
    add_vehicles(client, auth)
    vid = car_id(client, auth, "KA01AA0001")
    assert client.post("/sources", json={"name": "chip", "coverage": "all_movement"}, headers=auth).status_code == 201
    other = period(client, auth)
    assert [c["registration"] for c in other["cars"]] == ["Fleet and sources"]
    today = now_ist().date()
    filtered = client.get(
        "/fleet/decisions",
        params={"start": (today - timedelta(days=30)).isoformat(), "end": today.isoformat(), "vehicle_id": vid},
        headers=auth,
    ).json()
    assert filtered["cars"] == []
    empty = client.get(
        "/fleet/decisions",
        params={"start": (today - timedelta(days=90)).isoformat(), "end": (today - timedelta(days=60)).isoformat()},
        headers=auth,
    ).json()
    assert empty["cars"] == []


def test_az2_formerly_shows_the_plate_as_typed_and_the_key_when_none_was_kept(client, auth):
    add_vehicles(client, auth, (f"{TYPED},Dzire,petrol,18,km/l",))
    vid = car_id(client, auth, TYPED)
    readings(client, auth, TYPED)
    response = record(client, auth, vid)
    assert response.status_code == 200
    assert response.json()["formerly"][0]["registration"] == TYPED
    cars = client.get("/vehicles", headers=auth).json()
    assert cars[0]["formerly"][0]["registration"] == TYPED
    with client.session_factory() as s:
        alias = s.scalars(select(VehicleAlias).where(VehicleAlias.vehicle_id == vid)).first()
        assert alias.typed == TYPED and alias.alias_key == "MH12AB1234"
        alias.typed = None
        s.commit()
    again = client.get("/vehicles", headers=auth).json()
    assert again[0]["formerly"][0]["registration"] == "MH12AB1234"
    assert log(client, "registration_recorded")[0].effect["old"] == TYPED
