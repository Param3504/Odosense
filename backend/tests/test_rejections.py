from sqlalchemy import func, select

from app.models import UploadRejection
from app.notes import NOTE_REGISTER
from test_export import fetch, parse
from test_notes import report
from test_summary import summary
from test_upload import add_source, add_vehicles, auth, make_owner, post

PLATE = "KA01AA0001"
STRANGER = "ZZ99ZZ9999"
ENERGY = "registration,occurred_at,event_type,quantity,unit\n"
ODO = "registration,recorded_at,reading_km\n"
TRIPS = "registration,started_at,ended_at,distance_km,source,device_serial\n"
VEHICLE = "registration,model,energy_type,baseline_efficiency,efficiency_unit\n"


def own_rows(count, start=0):
    return "".join(
        f"{PLATE},2026-10-{1 + (start + i) // 20:02d}T{(start + i) % 20:02d}:30:00,refuel,30,litre\n"
        for i in range(count)
    )


def stranger_rows(count=12, total=214):
    quantities = [18] * (count - 1)
    quantities.append(total - sum(quantities))
    return "".join(
        f"{STRANGER},2026-11-{1 + i:02d}T09:00:00,refuel,{q},litre\n" for i, q in enumerate(quantities)
    )


def big_file(stranger=12):
    total = 214 if stranger == 12 else 18 * stranger
    return ENERGY + own_rows(100 - stranger) + stranger_rows(stranger, total)


def rows(client):
    with client.session_factory() as s:
        return list(s.scalars(select(UploadRejection).order_by(UploadRejection.id)))


def recent(client, auth):
    return report(client, auth)["checks"]["recent_uploads"]


def headline(client, auth):
    return report(client, auth)["headline"]["rejected_rows"]


def test_bl1_twelve_rows_for_a_plate_that_is_no_car_are_recorded_and_the_headline_names_them(client, auth):
    add_vehicles(client, auth)
    body = post(client, auth, "energy", big_file()).json()
    assert body["rejected"] == 12 and body["loaded"] == 88
    stored = rows(client)
    assert len(stored) == 12
    assert {r.state for r in stored} == {"open"} and {r.code for r in stored} == {"unknown_registration"}
    assert all(r.plate == STRANGER and r.vehicle_id is None and r.unit == "litre" for r in stored)
    assert sum(r.quantity for r in stored) == 214 and stored[0].line == 90
    assert body["rejections"]["rows"] == 12 and body["rejections"]["open"] == 12
    first = recent(client, auth)[0]["rejections"]
    assert "12 rows rejected: unknown registration, 214 litre." in first["text"]
    assert first["groups"][0]["quantity"] == {"litre": 214}
    assert first["groups"][0]["plate"] == STRANGER and first["text"].endswith("12 still not loaded.")
    head = headline(client, auth)
    assert len(head["items"]) == 1 and head["items"][0]["open"] == 12 and head["items"][0]["rows_total"] == 100
    assert "12 of 100 rows rejected and not loaded" in head["text"] and "214 litre" in head["text"]
    assert STRANGER in head["text"]
    assert "rows rejected" not in json_of(report(client, auth)["headline"]["refused_files"])


def json_of(value):
    import json

    return json.dumps(value)


def test_bl2_the_same_file_after_the_plate_is_a_car_clears_the_records(client, auth):
    add_vehicles(client, auth)
    first = post(client, auth, "energy", big_file()).json()
    assert len(rows(client)) == 12
    add_vehicles(client, auth, rows=(f"{STRANGER},Tiago,petrol,18,km/l",))
    second = post(client, auth, "energy", big_file()).json()
    assert second["loaded"] == 12 and second["duplicates"] == 88 and second["rejected"] == 0
    stored = rows(client)
    assert {r.state for r in stored} == {"cleared"}
    assert {r.cleared_upload_id for r in stored} == {second["upload_id"]} and all(r.cleared_at for r in stored)
    assert headline(client, auth)["items"] == []
    older = next(u for u in recent(client, auth) if u["upload_id"] == first["upload_id"])["rejections"]
    assert older["text"].endswith("0 still not loaded.") and older["cleared"] == 12


def test_bl3_a_later_unrelated_clean_file_clears_nothing(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "energy", big_file())
    clean = post(client, auth, "energy", ENERGY + own_rows(20, start=500)).json()
    assert clean["rejected"] == 0 and clean["loaded"] == 20
    assert {r.state for r in rows(client)} == {"open"}
    assert len(headline(client, auth)["items"]) == 1


def test_bl4_the_same_file_twice_counts_once(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "energy", big_file())
    post(client, auth, "energy", big_file())
    stored = rows(client)
    assert len(stored) == 24
    assert sum(1 for r in stored if r.state == "open") == 12
    assert sum(1 for r in stored if r.state == "superseded") == 12
    head = headline(client, auth)
    assert len(head["items"]) == 1 and head["items"][0]["open"] == 12
    assert head["items"][0]["upload_id"] == max(r.upload_id for r in stored)


def test_bl5_three_rejected_rows_of_a_hundred_are_listed_but_not_on_the_headline(client, auth):
    add_vehicles(client, auth)
    body = post(client, auth, "energy", big_file(3)).json()
    assert body["rejected"] == 3 and len(rows(client)) == 3
    assert "3 rows rejected: unknown registration" in recent(client, auth)[0]["rejections"]["text"]
    assert headline(client, auth)["items"] == [] and headline(client, auth)["text"] == ""


def test_bl6_unit_mismatches_group_under_the_car_and_each_unit_stays_apart(client, auth):
    add_vehicles(client, auth, rows=("TN09CC0909,Nexon,ev,6,km/kWh",))
    text = ENERGY + "".join(
        f"TN09CC0909,2026-11-{d:02d}T09:00:00,charge,{q},{unit}\n"
        for d, q, unit in ((1, 20, "litre"), (2, 25, "litre"), (3, 7, "kg"), (4, 30, "kWh"))
    )
    body = post(client, auth, "energy", text).json()
    assert body["rejected"] == 3 and body["loaded"] == 1
    block = recent(client, auth)[0]["rejections"]
    assert [r.code for r in rows(client)] == ["unit_mismatch"] * 3
    group = block["groups"][0]
    assert group["registration"] == "TN09CC0909" and group["vehicle_id"] is not None
    assert group["rows"] == 3 and group["quantity"] == {"litre": 45, "kg": 7}
    assert "unit does not fit the car" in group["text"] and "45 litre" in group["text"] and "7 kg" in group["text"]
    assert "52" not in group["text"]


def test_bl7_a_mostly_rejected_file_uses_the_refused_line_and_no_rejected_rows_item(client, auth):
    add_vehicles(client, auth)
    text = ENERGY + own_rows(4) + stranger_rows(6, 108)
    post(client, auth, "energy", text)
    body = report(client, auth)["headline"]
    assert [i["kind"] for i in body["refused_files"]["items"]] == ["energy"]
    assert body["rejected_rows"]["items"] == []
    assert len(rows(client)) == 6


def test_bl8_a_recorded_device_overlap_is_not_a_rejection_and_a_same_device_overlap_is(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth, "gps", "all_movement")
    first = TRIPS + "".join(
        f"{PLATE},2026-11-{d:02d}T08:00:00,2026-11-{d:02d}T10:00:00,80,gps,DEV-A\n" for d in range(1, 5)
    )
    assert post(client, auth, "trips", first).status_code == 200
    other = TRIPS + "".join(
        f"{PLATE},2026-11-{d:02d}T08:00:30,2026-11-{d:02d}T10:00:30,80,gps,DEV-B\n" for d in range(1, 5)
    )
    body = post(client, auth, "trips", other).json()
    assert body["overlaps"] == 4 and rows(client) == []
    same = TRIPS + "".join(
        f"{PLATE},2026-11-{d:02d}T08:30:00,2026-11-{d:02d}T09:30:00,45,gps,DEV-A\n" for d in range(1, 3)
    )
    body = post(client, auth, "trips", same).json()
    assert body["overlaps"] == 2
    stored = rows(client)
    assert len(stored) == 2 and {r.code for r in stored} == {"overlap"} and {r.km for r in stored} == {45}
    assert all(r.vehicle_id is not None and r.kind == "trips" for r in stored)
    assert "90 km" in body["rejections"]["text"]


def test_bl9_duplicates_and_conflicts_write_nothing(client, auth):
    add_vehicles(client, auth)
    text = ODO + f"{PLATE},2026-11-01T20:00:00,1000\n"
    post(client, auth, "odometer", text)
    assert post(client, auth, "odometer", text).json()["duplicates"] == 1
    assert post(client, auth, "odometer", ODO + f"{PLATE},2026-11-01T20:00:00,2000\n").json()["conflicts"] == 1
    assert rows(client) == []


def test_bl10_a_blank_quantity_is_null_and_said_so(client, auth):
    add_vehicles(client, auth)
    body = post(client, auth, "energy", ENERGY + f"{PLATE},2026-11-01T09:00:00,refuel,,litre\n").json()
    assert body["rejected"] == 1
    row = rows(client)[0]
    assert row.quantity is None and row.unit == "litre" and row.code == "bad_value"
    assert "quantity not read" in body["rejections"]["text"] and " 0 " not in body["rejections"]["text"]
    assert body["rejections"]["groups"][0]["quantity"] == {}


def test_bl11_the_summary_car_has_rejected_open_and_the_csv_carries_the_same_words(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "odometer", ODO + "".join(f"{PLATE},2026-11-{d:02d}T20:00:00,{1000 + 100 * d}\n" for d in range(1, 8)))
    text = ENERGY + "".join(f"{PLATE},2026-11-{d:02d}T09:00:00,refuel,30,kg\n" for d in range(1, 4))
    post(client, auth, "energy", text)
    car = summary(client, auth)["cars"][0]
    assert car["rejected_open"]["rows"] == 3 and car["rejected_open"]["quantity"] == {"kg": 90}
    line = "3 rows for this car were rejected and not loaded (unit does not fit the car)"
    assert car["rejected_open"]["text"] == line and line in car["caveat_lines"]
    cell = parse(fetch(client, auth))[0]["caveats"]
    assert line in cell


def test_bl12_another_owner_sees_none_a_read_writes_nothing_and_the_register_lists_it(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "energy", big_file())
    other = make_owner(client, "B Cabs", "token-b")
    assert headline(client, other)["items"] == [] and recent(client, other) == []
    with client.session_factory() as s:
        before = s.scalar(select(func.count()).select_from(UploadRejection))
    report(client, auth)
    summary(client, auth)
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(UploadRejection)) == before
    assert any(e["kind"] == "upload_rejections" for e in NOTE_REGISTER)
    assert "driver" not in json_of(report(client, auth)).lower()


def test_bl13_the_line_settings_have_ranges_and_larger_loosens(client, auth):
    for body in ({"reject_line_count": 0}, {"reject_line_count": 1001}, {"reject_line_share": 0.005}, {"reject_line_share": 1.5}):
        assert client.put("/settings", json=body, headers=auth).status_code == 422
    assert client.put("/settings", json={"reject_line_count": 20}, headers=auth).status_code == 422
    raised = client.put("/settings", json={"reject_line_count": 20, "note": "noisy exports"}, headers=auth)
    assert raised.status_code == 200
    add_vehicles(client, auth)
    post(client, auth, "energy", big_file())
    assert len(headline(client, auth)["items"]) == 1
    assert client.put("/settings", json={"reject_line_share": 0.5}, headers=auth).status_code == 422
    assert client.put("/settings", json={"reject_line_share": 0.5, "note": "noisy exports"}, headers=auth).status_code == 200
    assert headline(client, auth)["items"] == []
    assert client.put("/settings", json={"reject_line_share": 0.1}, headers=auth).status_code == 200
    assert len(headline(client, auth)["items"]) == 1
