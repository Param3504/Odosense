import json
from shownless import no_period
from datetime import timedelta

from sqlalchemy import func, select

from app.models import OdometerReading, Upload, UploadRefusal
from app.notes import NOTE_REGISTER
from app.timeutil import now_ist
from test_notes import report
from test_summary import summary
from test_upload import add_vehicles, auth, make_owner, post

ODO = "registration,recorded_at,reading_km\n"
TRIPS = "registration,started_at,ended_at,distance_km,source\n"
ENERGY = "registration,occurred_at,event_type,quantity,unit\n"
BAD_NUMBER = ODO + 'KA01AA0001,2026-12-04T08:00,"1,50,000"\n'
GOOD_ODO = ODO + "KA01AA0001,2026-12-01T08:00,1000\nKA01AA0001,2026-12-02T08:00,1100\n"


def refusals(client):
    with client.session_factory() as s:
        return list(s.scalars(select(UploadRefusal).order_by(UploadRefusal.id)))


def counts(client):
    with client.session_factory() as s:
        return [s.scalar(select(func.count()).select_from(t)) for t in (Upload, OdometerReading, UploadRefusal)]


def recent(client, auth):
    return report(client, auth)["checks"]["recent_uploads"]


def test_be1_a_number_refusal_is_stored_and_shown(client, auth):
    add_vehicles(client, auth)
    before = counts(client)
    response = post(client, auth, "odometer", BAD_NUMBER, name="may.csv")
    assert response.status_code == 422 and response.json()["detail"]["code"] == "number_format"
    rows = refusals(client)
    assert len(rows) == 1
    row = rows[0]
    assert (row.kind, row.filename, row.status_code, row.code) == ("odometer", "may.csv", 422, "number_format")
    assert (row.column, row.line, row.value) == ("reading_km", 2, "1,50,000")
    assert row.reason == response.json()["detail"]["message"] and len(row.sha256) == 64
    assert counts(client)[:2] == before[:2]
    first = recent(client, auth)[0]
    assert first["refused"] is True and first["upload_id"] is None and first["refusal_id"] == row.id
    assert first["reason"] == row.reason and first["line"] == 2 and first["value"] == "1,50,000"
    assert first["text"] == f"may.csv (odometer) was refused on {row.refused_at.date().isoformat()}: {row.reason} Nothing was stored."
    head = report(client, auth)["headline"]["refused_files"]
    assert [i["kind"] for i in head["items"]] == ["odometer"]
    assert head["items"][0]["refused"] is True
    assert head["items"][0]["text"] == (
        f"The last odometer file (may.csv) was refused on {row.refused_at.date().isoformat()}: {row.reason} "
        "Nothing from it was stored; the report shows the data from before."
    )
    assert head["text"] == head["items"][0]["text"]


def test_be2_a_later_good_file_clears_the_headline_but_the_refusal_stays_in_recent(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "odometer", BAD_NUMBER)
    assert post(client, auth, "odometer", GOOD_ODO).status_code == 200
    body = report(client, auth)
    assert no_period(body["headline"]["refused_files"]) == {"items": [], "text": ""}
    flags = [(u["refused"], u["kind"]) for u in body["checks"]["recent_uploads"]]
    assert (True, "odometer") in flags and (False, "odometer") in flags
    assert body["checks"]["recent_uploads"][0]["refused"] is False


def test_be3_a_refusal_of_one_kind_is_cleared_only_by_a_good_file_of_that_kind(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "odometer", BAD_NUMBER)
    post(client, auth, "trips", TRIPS + "KA01AA0001,2026-12-01T08:00:00,2026-12-01T09:00:00,abc,platform\n")
    assert {i["kind"] for i in report(client, auth)["headline"]["refused_files"]["items"]} == {"odometer", "trips"}
    assert post(client, auth, "energy", ENERGY + "KA01AA0001,2026-12-01T08:00:00,refuel,30,litre\n").status_code == 200
    assert {i["kind"] for i in report(client, auth)["headline"]["refused_files"]["items"]} == {"odometer", "trips"}
    assert post(client, auth, "odometer", GOOD_ODO).status_code == 200
    assert [i["kind"] for i in report(client, auth)["headline"]["refused_files"]["items"]] == ["trips"]


def test_be4_a_date_refusal_carries_its_code_and_the_accepted_shape(client, auth):
    add_vehicles(client, auth)
    response = post(client, auth, "odometer", ODO + "KA01AA0001,01/12/2026,1000\n")
    assert response.status_code == 422
    row = refusals(client)[0]
    detail = response.json()["detail"]
    assert row.code == "date_format" and row.accepted == detail["accepted"] and row.value == "01/12/2026"
    assert recent(client, auth)[0]["accepted"] == detail["accepted"]


def test_be5_file_errors_store_code_file_and_keep_their_status(client, auth):
    add_vehicles(client, auth)
    utf16 = "This file is UTF-16 text. Save it as CSV UTF-8 and upload it again. Nothing was loaded."
    cases = [
        (b"", 422, "file is empty", "file"),
        (b"\xff\xfe\x00bad", 422, {"code": "encoding", "line": None, "message": utf16}, "encoding"),
        (
            b"registration,reading_km\nKA01AA0001,5\n",
            422,
            "missing required columns: recorded_at. Columns found: registration, reading_km",
            "file",
        ),
        (b"x" * (5 * 1024 * 1024 + 1), 413, "file is larger than 5 MB", "file"),
    ]
    for content, status, reason, _ in cases:
        response = client.post(
            "/uploads/odometer", files={"file": ("f.csv", content, "text/csv")}, headers=auth
        )
        assert response.status_code == status and response.json()["detail"] == reason
    rows = refusals(client)
    expected = [
        (s, code, r["message"] if isinstance(r, dict) else r) for _, s, r, code in cases
    ]
    assert [(r.status_code, r.code, r.reason) for r in rows] == expected
    assert all(r.column is None and r.line is None and r.value is None for r in rows)
    assert counts(client)[0] == 1


def test_be6_a_mostly_rejected_file_is_noted_at_more_than_half(client, auth):
    add_vehicles(client, auth)
    six = ODO + "".join(f"UNKNOWN{i},2026-12-0{i + 1}T08:00,100\n" for i in range(6))
    six += "".join(f"KA01AA0001,2026-12-0{i + 1}T08:00,{1000 + 100 * i}\n" for i in range(4))
    assert post(client, auth, "odometer", six, name="six.csv").json()["rejected"] == 6
    body = report(client, auth)
    top = body["checks"]["recent_uploads"][0]
    assert top["mostly_rejected"] is True and top["refused"] is False
    assert top["text"] == "six.csv (odometer): 6 of 10 rows were rejected; 4 loaded."
    item = body["headline"]["refused_files"]["items"][0]
    assert item["refused"] is False and item["kind"] == "odometer"
    assert item["text"].endswith("had 6 of 10 rows rejected.")
    five = ODO + "".join(f"UNKNOWN{i},2026-12-1{i}T08:00,100\n" for i in range(5))
    five += "".join(f"KA01AA0001,2026-12-1{i}T08:00,{2000 + 100 * i}\n" for i in range(5))
    assert post(client, auth, "odometer", five).json()["rejected"] == 5
    top = report(client, auth)["checks"]["recent_uploads"][0]
    assert top["mostly_rejected"] is False
    assert report(client, auth)["headline"]["refused_files"]["items"] == []


def test_be7_a_good_upload_older_than_the_refusal_does_not_hide_it_and_a_newer_one_does(client, auth):
    add_vehicles(client, auth)
    assert post(client, auth, "odometer", GOOD_ODO).status_code == 200
    post(client, auth, "odometer", BAD_NUMBER)
    assert len(report(client, auth)["headline"]["refused_files"]["items"]) == 1
    assert post(client, auth, "odometer", GOOD_ODO.replace("2026-12-02", "2026-12-03")).status_code == 200
    assert report(client, auth)["headline"]["refused_files"]["items"] == []


def test_be8_owners_are_separate_reads_write_nothing_and_an_unknown_kind_stores_nothing(client, auth):
    add_vehicles(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    post(client, auth, "odometer", BAD_NUMBER)
    assert no_period(report(client, other)["headline"]["refused_files"]) == {"items": [], "text": ""}
    assert report(client, other)["checks"]["recent_uploads"] == []
    before = counts(client)
    report(client, auth)
    summary(client, auth)
    assert counts(client) == before
    unknown = client.post("/uploads/nothing", files={"file": ("f.csv", b"x", "text/csv")}, headers=auth)
    assert unknown.status_code == 404 and counts(client) == before
    bad = client.post(
        "/uploads/odometer",
        files={"file": ("f.csv", b"x", "text/csv")},
        headers={"Authorization": "Bearer wrong"},
    )
    assert bad.status_code == 401 and counts(client) == before


def test_be9_the_report_summary_and_csv_carry_the_refusal(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "odometer", GOOD_ODO)
    clean = client.get("/fleet/summary.csv", headers=auth).text
    assert "none" in clean.splitlines()[1]
    post(client, auth, "odometer", BAD_NUMBER, name="bad.csv")
    body = report(client, auth)
    item = body["headline"]["refused_files"]["items"][0]
    assert body["headline"]["refused_files"]["text"] == item["text"]
    assert summary(client, auth)["upload_refused"] == no_period(body["headline"]["refused_files"])
    csv_text = client.get("/fleet/summary.csv", headers=auth).text
    assert "upload_refused" in csv_text.splitlines()[0] and "bad.csv" in csv_text
    assert "driver" not in json.dumps(body).lower()


def test_be_the_register_lists_the_kind_and_the_setting_has_its_range(client, auth):
    assert "upload_refused" in {e["kind"] for e in NOTE_REGISTER}
    assert client.put("/settings", json={"upload_reject_share": 0.05}, headers=auth).status_code == 422
    assert client.put("/settings", json={"upload_reject_share": 1.5}, headers=auth).status_code == 422
    assert client.put("/settings", json={"upload_reject_share": 0.3}, headers=auth).status_code == 200
    add_vehicles(client, auth)
    three = ODO + "UNKNOWN,2026-12-01T08:00,100\n" + "".join(
        f"KA01AA0001,2026-12-0{i + 1}T08:00,{1000 + 100 * i}\n" for i in range(3)
    )
    post(client, auth, "odometer", three)
    assert report(client, auth)["checks"]["recent_uploads"][0]["mostly_rejected"] is False
    two = ODO + "".join(f"UNKNOWN{i},2026-12-1{i}T08:00,100\n" for i in range(2)) + (
        "KA01AA0001,2026-12-10T08:00,3000\n"
    )
    post(client, auth, "odometer", two)
    assert report(client, auth)["checks"]["recent_uploads"][0]["mostly_rejected"] is True
