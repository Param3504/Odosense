from app.config import Settings
from app.models import RegistrationMatch, Upload, Vehicle, VehicleAlias
from app.registration import one_edit, registration_key
from sqlalchemy import select
from test_upload import TRIP_HEADER, VEHICLE_HEADER, add_source, add_vehicles, auth, make_owner, post

ODO_HEADER = "registration,recorded_at,reading_km\n"
CAR = "MH12AB1234"
NEAR = "MH12AB1235"


def car_ids(client, auth):
    return {c["registration"]: c["id"] for c in client.get("/vehicles", headers=auth).json()}


def trips_file(registration, source="platform"):
    return TRIP_HEADER + f"{registration},2026-11-01T08:00:00,2026-11-01T09:00:00,20,{source}\n"


def vehicle_row(registration, model="Dzire"):
    return f"{registration},{model},petrol,18,km/l"


def pending(client, auth):
    return client.get("/registration-matches", params={"status": "pending"}, headers=auth).json()


def test_n1_the_key_ignores_case_spaces_and_punctuation():
    assert registration_key("MH12AB1234") == registration_key("MH 12 AB 1234") == registration_key("mh-12-ab-1234")
    assert registration_key("MH12AB1234") == "MH12AB1234"


def test_n1_a_spelling_of_a_known_car_loads_against_it_and_is_reported_as_matched(client, auth):
    add_vehicles(client, auth, (vehicle_row(CAR),))
    report = post(client, auth, "odometer", ODO_HEADER + "MH 12 AB 1234,2026-11-01T12:00:00,1000\n").json()
    assert report["loaded"] == 1 and report["matched"] == 1 and report["held"] == 0
    assert report["issues"] == [{"row": 2, "category": "matched", "reason": f"matched to car {CAR}"}]
    assert report["message"] is None
    cars = client.get("/vehicles", headers=auth).json()
    assert [c["registration"] for c in cars] == [CAR]
    with client.session_factory() as s:
        assert s.scalars(select(Upload).where(Upload.kind == "odometer")).one().rows_matched == 1


def test_n1_the_exact_spelling_is_not_reported_as_matched(client, auth):
    add_vehicles(client, auth, (vehicle_row(CAR),))
    report = post(client, auth, "odometer", ODO_HEADER + f"{CAR},2026-11-01T12:00:00,1000\n").json()
    assert report["loaded"] == 1 and report["matched"] == 0 and report["issues"] == []


def test_n2_a_spelling_variant_in_the_same_vehicles_file_is_a_duplicate_and_uses_no_slot(client, auth):
    report = add_vehicles(client, auth, (vehicle_row(CAR), vehicle_row("MH 12 AB 1234")))
    assert report["loaded"] == 1 and report["duplicates"] == 1 and report["matched"] == 1
    assert {i["category"] for i in report["issues"]} == {"matched", "duplicate"}
    differing = add_vehicles(client, auth, (vehicle_row("mh-12-ab-1234", "Tiago"),))
    assert differing["loaded"] == 0 and "conflict" in {i["category"] for i in differing["issues"]}
    assert len(client.get("/vehicles", headers=auth).json()) == 1


def test_n2_an_eleventh_spelling_variant_is_not_over_the_cap(client, auth):
    rows = tuple(vehicle_row(f"KA{n:02d}BB{n:04d}") for n in range(10))
    assert add_vehicles(client, auth, rows)["loaded"] == 10
    report = add_vehicles(client, auth, (vehicle_row("ka 03 bb 0003"),))
    assert report["rejected"] == 0 and report["duplicates"] == 1 and report["matched"] == 1
    assert len(client.get("/vehicles", headers=auth).json()) == 10


def test_n3_a_near_registration_is_held_not_loaded_and_not_rejected(client, auth):
    add_vehicles(client, auth, (vehicle_row(CAR),))
    add_source(client, auth)
    before = client.get(f"/vehicles/{car_ids(client, auth)[CAR]}/days", headers=auth).json()
    first = post(client, auth, "trips", trips_file(NEAR)).json()
    assert first["loaded"] == 0 and first["rejected"] == 0 and first["held"] == 1
    assert first["issues"][0]["category"] == "held" and CAR in first["issues"][0]["reason"]
    assert first["vehicles_affected"] == []
    matches = pending(client, auth)
    assert len(matches) == 1
    match = matches[0]
    assert match["registration_key"] == NEAR and match["raw_registration"] == NEAR
    assert match["candidate_registration"] == CAR and match["candidate_vehicle_id"] == car_ids(client, auth)[CAR]
    assert match["status"] == "pending" and match["rows_held"] == 1 and match["created_at"]
    assert set(match) == {"id", "registration_key", "raw_registration", "candidate_vehicle_id",
                          "candidate_registration", "status", "rows_held", "created_at"}
    after = client.get(f"/vehicles/{car_ids(client, auth)[CAR]}/days", headers=auth).json()
    assert before == after
    second = post(client, auth, "trips", trips_file(NEAR)).json()
    assert second["held"] == 1
    matches = pending(client, auth)
    assert len(matches) == 1 and matches[0]["rows_held"] == 2
    with client.session_factory() as s:
        assert [u.rows_held for u in s.scalars(select(Upload).where(Upload.kind == "trips"))] == [1, 1]


def test_n4_a_near_registration_in_a_vehicles_file_creates_no_car_and_uses_no_slot(client, auth):
    add_vehicles(client, auth, (vehicle_row(CAR),))
    report = add_vehicles(client, auth, (vehicle_row(NEAR),))
    assert report["loaded"] == 0 and report["held"] == 1 and report["rejected"] == 0
    assert [c["registration"] for c in client.get("/vehicles", headers=auth).json()] == [CAR]
    rows = tuple(vehicle_row(f"KA{n:02d}BB{n:04d}") for n in range(8))
    assert add_vehicles(client, auth, rows)["loaded"] == 8
    last = add_vehicles(client, auth, (vehicle_row("TN09ZZ9999"),))
    assert last["loaded"] == 1 and last["rejected"] == 0


def test_n5_same_car_writes_an_alias_and_the_next_upload_loads_against_the_car(client, auth):
    add_vehicles(client, auth, (vehicle_row(CAR),))
    add_source(client, auth)
    post(client, auth, "trips", trips_file(NEAR))
    match = pending(client, auth)[0]
    decided = client.post(f"/registration-matches/{match['id']}", json={"decision": "same_car", "note": "typo"}, headers=auth)
    assert decided.status_code == 200 and decided.json()["status"] == "same_car"
    with client.session_factory() as s:
        alias = s.scalars(select(VehicleAlias)).one()
        assert alias.alias_key == NEAR and alias.vehicle_id == match["candidate_vehicle_id"]
    assert pending(client, auth) == []
    again = post(client, auth, "trips", trips_file(NEAR)).json()
    assert again["loaded"] == 1 and again["matched"] == 1 and again["held"] == 0
    third = post(client, auth, "trips", trips_file(NEAR)).json()
    assert third["loaded"] == 0 and third["duplicates"] == 1
    assert len(client.get("/vehicles", headers=auth).json()) == 1


def test_n5_different_car_lets_the_next_vehicles_upload_create_it_and_the_cap_then_applies(client, auth):
    add_vehicles(client, auth, (vehicle_row(CAR),))
    assert add_vehicles(client, auth, (vehicle_row(NEAR),))["held"] == 1
    match = pending(client, auth)[0]
    assert client.post(f"/registration-matches/{match['id']}", json={"decision": "different_car"}, headers=auth).status_code == 200
    created = add_vehicles(client, auth, (vehicle_row(NEAR),))
    assert created["loaded"] == 1 and created["held"] == 0
    assert set(car_ids(client, auth)) == {CAR, NEAR}
    rows = tuple(vehicle_row(f"KA{n:02d}BB{n:04d}") for n in range(8))
    assert add_vehicles(client, auth, rows)["loaded"] == 8
    eleventh = add_vehicles(client, auth, (vehicle_row("TN09ZZ9999"),))
    assert eleventh["rejected"] == 1 and eleventh["issues"][0]["reason"] == "fleet limit of 10 cars reached"


def test_n5_a_different_car_decision_does_not_hold_the_key_again_for_other_kinds(client, auth):
    add_vehicles(client, auth, (vehicle_row(CAR),))
    add_source(client, auth)
    post(client, auth, "trips", trips_file(NEAR))
    match = pending(client, auth)[0]
    client.post(f"/registration-matches/{match['id']}", json={"decision": "different_car"}, headers=auth)
    report = post(client, auth, "trips", trips_file(NEAR)).json()
    assert report["held"] == 0 and report["rejected"] == 1 and report["issues"][0]["reason"] == f"unknown registration {NEAR}"


def test_n6_short_keys_are_never_near_matched(client, auth):
    add_vehicles(client, auth, (vehicle_row("AB12"),))
    report = add_vehicles(client, auth, (vehicle_row("AB13"),))
    assert report["loaded"] == 1 and report["held"] == 0
    assert set(car_ids(client, auth)) == {"AB12", "AB13"}


def test_n6_one_edit_of_each_kind_is_held_and_two_edits_are_not(client, auth):
    add_vehicles(client, auth, (vehicle_row(CAR),))
    for variant in ("MH12AB1334", "MH12AB12345", "MH12AB123", "MH12AB1243"):
        report = add_vehicles(client, auth, (vehicle_row(variant),))
        assert report["held"] == 1 and report["loaded"] == 0, variant
    assert len(pending(client, auth)) == 4
    two = add_vehicles(client, auth, (vehicle_row("MH12AB1299"),))
    assert two["loaded"] == 1 and two["held"] == 0


def test_n6_the_edit_rule_directly():
    assert one_edit("MH12AB1234", "MH12AB1235")
    assert one_edit("MH12AB1234", "MH12AB12345")
    assert one_edit("MH12AB1234", "MH12AB123")
    assert one_edit("MH12AB1234", "MH12AB1243")
    assert not one_edit("MH12AB1234", "MH12AB1234")
    assert not one_edit("MH12AB1234", "MH12AB1299")
    assert not one_edit("MH12AB1234", "MH12AB123456")
    assert not one_edit("MH12AB1234", "MH12BA1243")


def test_n6_the_minimum_length_is_a_setting(client, auth):
    assert client.put("/settings", json={"reg_match_min_len": 4}, headers=auth).status_code == 200
    add_vehicles(client, auth, (vehicle_row("AB12"),))
    assert add_vehicles(client, auth, (vehicle_row("AB13"),))["held"] == 1


def test_n7_a_decided_match_cannot_be_decided_again_and_bad_values_and_owners_are_refused(client, auth):
    add_vehicles(client, auth, (vehicle_row(CAR),))
    add_vehicles(client, auth, (vehicle_row(NEAR),))
    match = pending(client, auth)[0]
    url = f"/registration-matches/{match['id']}"
    assert client.post(url, json={"decision": "maybe"}, headers=auth).status_code == 422
    assert client.post(url, json={}, headers=auth).status_code == 422
    other = make_owner(client, "B Cabs", "token-b")
    assert client.post(url, json={"decision": "same_car"}, headers=other).status_code == 404
    assert client.get("/registration-matches", headers=other).json() == []
    assert client.post(url, json={"decision": "different_car"}, headers=auth).status_code == 200
    assert client.post(url, json={"decision": "same_car"}, headers=auth).status_code == 409
    assert client.get("/registration-matches", headers={}).status_code == 401
    assert [m["status"] for m in client.get("/registration-matches", headers=auth).json()] == ["different_car"]


def test_n7_two_owners_never_match_each_others_cars(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    assert add_vehicles(client, auth, (vehicle_row(CAR),))["loaded"] == 1
    reply = post(client, other, "vehicles", VEHICLE_HEADER + vehicle_row(CAR) + "\n").json()
    assert reply["loaded"] == 1 and reply["held"] == 0 and reply["matched"] == 0
    near = post(client, other, "vehicles", VEHICLE_HEADER + vehicle_row(NEAR) + "\n").json()
    assert near["held"] == 1
    assert pending(client, auth) == []
    assert [m["candidate_registration"] for m in client.get("/registration-matches", headers=other).json()] == [CAR]
    with client.session_factory() as s:
        assert {v.owner_id for v in s.scalars(select(Vehicle))} == {1, 2}


def test_n8_the_setting_range_and_message(client, auth):
    response = client.put("/settings", json={"reg_match_min_len": 3}, headers=auth)
    assert response.status_code == 422
    message = response.json()["errors"][0]["message"]
    assert message == "reg_match_min_len must be a whole number from 4 to 12, got 3"
    assert client.put("/settings", json={"reg_match_min_len": 13}, headers=auth).status_code == 422
    assert client.put("/settings", json={"reg_match_min_len": 5.5}, headers=auth).status_code == 422
    assert client.put("/settings", json={"reg_match_min_len": 12}, headers=auth).status_code == 200
    assert Settings().reg_match_min_len == 6


def test_n9_the_response_says_to_upload_again_when_rows_are_held(client, auth):
    add_vehicles(client, auth, (vehicle_row(CAR),))
    add_source(client, auth)
    held = post(client, auth, "trips", trips_file(NEAR)).json()
    assert "upload the same file again" in held["message"] and "not loaded and not rejected" in held["message"]
    clean = post(client, auth, "trips", trips_file(CAR)).json()
    assert clean["message"] is None and clean["held"] == 0


def test_n_a_file_with_held_and_loaded_rows_loads_the_rest(client, auth):
    add_vehicles(client, auth, (vehicle_row(CAR),))
    add_source(client, auth)
    text = trips_file(CAR) + f"{NEAR},2026-11-02T08:00:00,2026-11-02T09:00:00,20,platform\n" + "ZZ99,2026-11-03T08:00:00,2026-11-03T09:00:00,20,platform\n" + ",2026-11-03T08:00:00,2026-11-03T09:00:00,20,platform\n" + "--,2026-11-03T08:00:00,2026-11-03T09:00:00,20,platform\n"
    report = post(client, auth, "trips", text).json()
    assert report["loaded"] == 1 and report["held"] == 1 and report["rejected"] == 3
    assert {i["reason"] for i in report["issues"] if i["category"] == "rejected"} >= {"registration has no letters or digits", "registration is missing"}


def test_n_vehicles_keep_the_spelling_first_entered_and_store_the_key(client, auth):
    add_vehicles(client, auth, (vehicle_row("mh 12 ab 1234"),))
    with client.session_factory() as s:
        car = s.scalars(select(Vehicle)).one()
        assert car.registration == "mh 12 ab 1234" and car.registration_key == "MH12AB1234"


def plates(count, start=1):
    return tuple(vehicle_row(f"KA01AA{n:04d}") for n in range(start, start + count))


def test_n2_ten_plates_one_edit_apart_in_one_file_are_ten_cars(client, auth):
    report = add_vehicles(client, auth, plates(10))
    assert report["loaded"] == 10 and report["held"] == 0 and report["matched"] == 0
    assert len(client.get("/vehicles", headers=auth).json()) == 10
    with client.session_factory() as s:
        assert s.scalars(select(RegistrationMatch)).all() == []


def test_n2_a_later_file_with_a_near_plate_is_held_and_says_to_upload_again(client, auth):
    add_vehicles(client, auth, plates(10))
    report = add_vehicles(client, auth, (vehicle_row("KA01AA0O03"),))
    assert report["held"] == 1 and report["loaded"] == 0
    assert "upload the same file again" in report["message"]
    match = pending(client, auth)
    assert len(match) == 1 and match[0]["candidate_registration"] == "KA01AA0003"
    assert len(client.get("/vehicles", headers=auth).json()) == 10


def test_n2_reuploading_the_same_file_holds_nothing_and_a_new_near_plate_is_held(client, auth):
    add_vehicles(client, auth, plates(10))
    again = add_vehicles(client, auth, plates(10))
    assert again["duplicates"] == 10 and again["held"] == 0
    mixed = add_vehicles(client, auth, (vehicle_row("KA01AA0001"), vehicle_row("KA01AA0011")))
    assert mixed["duplicates"] == 1 and mixed["held"] == 1 and mixed["loaded"] == 0


def test_n2_a_row_near_a_stored_car_is_held_and_a_row_near_only_a_row_of_the_file_is_loaded(client, auth):
    add_vehicles(client, auth, (vehicle_row("MH12AB1234"),))
    report = add_vehicles(
        client, auth, (vehicle_row("MH12AB1235"), vehicle_row("TN09ZZ9999"), vehicle_row("TN09ZZ9998"))
    )
    assert report["held"] == 1 and report["loaded"] == 2
    assert set(car_ids(client, auth)) == {"MH12AB1234", "TN09ZZ9999", "TN09ZZ9998"}


def test_n2_a_spelling_of_an_earlier_row_of_the_same_file_is_still_one_car(client, auth):
    report = add_vehicles(client, auth, (vehicle_row("KA01AA0001"), vehicle_row("KA 01 AA 0001")))
    assert report["loaded"] == 1 and report["duplicates"] == 1 and report["held"] == 0
    assert len(client.get("/vehicles", headers=auth).json()) == 1


def test_n2_the_order_of_rows_in_the_file_does_not_matter(client, auth):
    report = add_vehicles(client, auth, tuple(reversed(plates(5))))
    assert report["loaded"] == 5 and report["held"] == 0


def hold_three(client, auth):
    add_vehicles(client, auth, (vehicle_row("MH12AB1234"), vehicle_row("KA01AA0001"), vehicle_row("TN09ZZ9999")))
    rows = (vehicle_row("MH12AB1235"), vehicle_row("KA01AA0002"), vehicle_row("TN09ZZ9998"))
    assert add_vehicles(client, auth, rows)["held"] == 3
    return rows


def test_n2_bulk_decision_decides_all_pending_and_the_reupload_creates_the_cars(client, auth):
    rows = hold_three(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    post(client, other, "vehicles", VEHICLE_HEADER + vehicle_row(CAR) + "\n")
    post(client, other, "vehicles", VEHICLE_HEADER + vehicle_row(NEAR) + "\n")
    ids = [m["id"] for m in pending(client, auth)]
    reply = client.post("/registration-matches/decide", json={"decision": "different_car"}, headers=auth)
    assert reply.status_code == 200
    assert reply.json() == {"decided": ids, "skipped": []} and len(ids) == 3
    assert pending(client, auth) == []
    assert len(pending(client, other)) == 1
    created = add_vehicles(client, auth, rows)
    assert created["loaded"] == 3 and created["held"] == 0
    assert len(client.get("/vehicles", headers=auth).json()) == 6


def test_n2_bulk_decision_with_ids_skips_the_decided_and_is_all_or_nothing(client, auth):
    hold_three(client, auth)
    ids = [m["id"] for m in pending(client, auth)]
    first = client.post(
        "/registration-matches/decide", json={"decision": "different_car", "ids": ids[:2], "note": "own plates"}, headers=auth
    ).json()
    assert first == {"decided": ids[:2], "skipped": []}
    assert [m["id"] for m in pending(client, auth)] == ids[2:]
    second = client.post(
        "/registration-matches/decide", json={"decision": "different_car", "ids": ids[:2]}, headers=auth
    ).json()
    assert second == {"decided": [], "skipped": ids[:2]}
    other = make_owner(client, "B Cabs", "token-b")
    post(client, other, "vehicles", VEHICLE_HEADER + vehicle_row(CAR) + "\n")
    post(client, other, "vehicles", VEHICLE_HEADER + vehicle_row(NEAR) + "\n")
    foreign = pending(client, other)[0]["id"]
    refused = client.post(
        "/registration-matches/decide", json={"decision": "different_car", "ids": [ids[2], foreign]}, headers=auth
    )
    assert refused.status_code == 404
    assert [m["id"] for m in pending(client, auth)] == ids[2:]
    assert len(pending(client, other)) == 1
    assert client.post("/registration-matches/decide", json={"decision": "same_car"}, headers=auth).status_code == 422
    assert client.post("/registration-matches/decide", json={"decision": "different_car"}, headers={}).status_code == 401
    with client.session_factory() as s:
        notes = [m.note for m in s.scalars(select(RegistrationMatch).where(RegistrationMatch.status == "different_car"))]
        assert notes == ["own plates", "own plates"]
