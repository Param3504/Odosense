import json

import pytest
from sqlalchemy import func, select

from app.models import GpsTrip, OdometerReading, Upload
from test_notes import report
from test_upload import add_source, add_vehicles, auth, make_owner, post

ODO = "registration,recorded_at,reading_km\n"
TRIPS = "registration,started_at,ended_at,distance_km,source\n"


def counts(client):
    with client.session_factory() as s:
        return [s.scalar(select(func.count()).select_from(t)) for t in (OdometerReading, GpsTrip, Upload)]


def setup(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth)
    return counts(client)


def test_ak1_a_day_first_file_is_refused_whole_and_stores_nothing(client, auth):
    before = setup(client, auth)
    text = ODO + "".join(f"KA01AA0001,{d:02d}/05/2026,{1000 + d}\n" for d in range(1, 13))
    response = post(client, auth, "odometer", text)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "date_format"
    assert detail["line"] == 2 and detail["value"] == "01/05/2026" and detail["column"] == "recorded_at"
    assert "Line 2" in detail["message"] and "Nothing was loaded" in detail["message"]
    assert "yyyy-mm-dd hh:mm" in detail["message"]
    assert counts(client) == before
    trips = TRIPS + "KA01AA0001,01/05/2026 08:00,01/05/2026 09:00,20,platform\n"
    again = post(client, auth, "trips", trips)
    assert again.status_code == 422 and again.json()["detail"]["column"] == "started_at"
    assert counts(client) == before


@pytest.mark.parametrize(
    "value",
    ["04-05-2026", "4/5/26", "46000", "20261204", "2026-12-04", "2026-12-04T10", "2026-W49-5", "04.05.2026", "4 Dec 2026"],
)
def test_ak2_other_shapes_are_refused(client, auth, value):
    before = setup(client, auth)
    response = post(client, auth, "odometer", ODO + f"KA01AA0001,{value},1000\n")
    assert response.status_code == 422
    assert response.json()["detail"]["value"] == value
    assert counts(client) == before


def test_ak2_a_bare_date_is_refused_in_device_seen_when_malformed_and_a_time_in_a_date_column(client, auth):
    setup(client, auth)
    head = "registration,device_serial,seen_on\n"
    assert post(client, auth, "device_seen", head + "KA01AA0001,D1,04/05/2026\n").status_code == 422
    assert post(client, auth, "device_seen", head + "KA01AA0001,D1,2026-12-04T10:00\n").status_code == 422
    assert post(client, auth, "device_seen", head + "KA01AA0001,D1,2026-12-04\n").status_code == 200
    events = "registration,kind,effective_at\n"
    assert post(client, auth, "vehicle_events", events + "KA01AA0001,odometer_reset,2026-12-04\n").status_code == 422


def test_ak3_a_mixed_file_is_refused_at_its_first_odd_line(client, auth):
    before = setup(client, auth)
    rows = "".join(f"KA01AA0001,2026-11-{(i % 28) + 1:02d}T08:{i // 28:02d},{1000 + i}\n" for i in range(39))
    rows += "KA01AA0001,12/11/2026,2000\n"
    response = post(client, auth, "odometer", ODO + rows)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["line"] == 41 and detail["value"] == "12/11/2026"
    assert counts(client) == before


def test_ak3_the_first_odd_cell_in_file_order_is_named(client, auth):
    setup(client, auth)
    text = TRIPS + (
        "KA01AA0001,2026-12-01T08:00,2026-12-01T09:00,20,platform\n"
        "KA01AA0001,2026-12-02T08:00,02/12/2026 09:00,20,platform\n"
        "KA01AA0001,03/12/2026 08:00,2026-12-03T09:00,20,platform\n"
    )
    detail = post(client, auth, "trips", text).json()["detail"]
    assert detail["line"] == 3 and detail["column"] == "ended_at"


def test_ak4_valid_forms_load_and_convert_to_ist(client, auth):
    setup(client, auth)
    text = ODO + (
        "KA01AA0001,2026-12-04T10:00:00Z,1000\n"
        "KA01AA0001,2026-12-04T10:00:00+05:30,1001\n"
        "KA01AA0001,2026-12-04 10:05,1002\n"
        "KA01AA0001,2026-12-04T10:00:00.250,1003\n"
        "KA01AA0001,2026-12-04T23:30:00-05:00,1004\n"
    )
    body = post(client, auth, "odometer", text).json()
    assert body["loaded"] == 5 and body["rejected"] == 0
    with client.session_factory() as s:
        times = {r.reading_km: r.recorded_at for r in s.scalars(select(OdometerReading))}
    assert times[1000].isoformat() == "2026-12-04T15:30:00"
    assert times[1001].isoformat() == "2026-12-04T10:00:00"
    assert times[1002].isoformat() == "2026-12-04T10:05:00"
    assert times[1004].isoformat() == "2026-12-05T10:00:00"


def test_ak5_a_real_looking_but_impossible_date_is_a_row_rejection(client, auth):
    setup(client, auth)
    text = ODO + (
        "KA01AA0001,2026-12-04T10:00,1000\n"
        "KA01AA0001,2026-02-30T10:00,1001\n"
        "KA01AA0001,2026-12-05T25:61,1002\n"
        "KA01AA0001,2026-12-06T10:00,1003\n"
    )
    body = post(client, auth, "odometer", text).json()
    assert body["loaded"] == 2 and body["rejected"] == 2
    assert [i["row"] for i in body["issues"] if i["category"] == "rejected"] == [3, 4]
    assert body["dates_read"]["rows"] == 2


def test_ak5_an_empty_cell_stays_a_row_rejection(client, auth):
    setup(client, auth)
    body = post(client, auth, "odometer", ODO + "KA01AA0001,,1000\nKA01AA0001,2026-12-04T10:00,1001\n").json()
    assert body["loaded"] == 1 and body["rejected"] == 1
    assert "is missing" in body["issues"][0]["reason"]


def test_ak6_dates_read_are_reported_stored_and_listed_per_owner(client, auth):
    setup(client, auth)
    text = ODO + (
        "KA01AA0001,2026-12-04T10:00,1000\n"
        "KA01AA0001,2026-12-04T10:00,1000\n"
        "KA01AA0001,2026-11-30T18:45:00Z,900\n"
        "KA01AA0001,2026-12-09T08:00,1100\n"
    )
    body = post(client, auth, "odometer", text, name="odo.csv").json()
    assert body["dates_read"] == {"column": "recorded_at", "first": "2026-12-01", "last": "2026-12-09", "rows": 4}
    with client.session_factory() as s:
        upload = s.scalars(select(Upload).where(Upload.kind == "odometer")).one()
        assert upload.dates_first.isoformat() == "2026-12-01" and upload.dates_last.isoformat() == "2026-12-09"
    other = make_owner(client, "B Cabs", "token-b")
    rows = report(client, auth)["checks"]["recent_uploads"]
    mine = [r for r in rows if r["kind"] == "odometer"][0]
    assert mine["dates_first"] == "2026-12-01" and mine["dates_last"] == "2026-12-09"
    assert mine["filename"] == "odo.csv" and mine["rows_loaded"] == 3 and mine["rows_rejected"] == 0
    assert mine["text"] == "odo.csv (odometer) read 2026-12-01 to 2026-12-09"
    assert report(client, other)["checks"]["recent_uploads"] == []
    assert "driver" not in json.dumps(rows).lower()


def test_ak6_a_trips_file_reads_the_last_of_the_ended_times(client, auth):
    setup(client, auth)
    text = TRIPS + (
        "KA01AA0001,2026-12-01T22:00,2026-12-02T01:00,20,platform\n"
        "KA01AA0001,2026-12-03T08:00,2026-12-03T09:00,20,platform\n"
    )
    body = post(client, auth, "trips", text).json()
    assert body["dates_read"] == {"column": "started_at", "first": "2026-12-01", "last": "2026-12-03", "rows": 2}


def test_ak6_the_vehicles_file_has_no_dates(client, auth):
    body = add_vehicles(client, auth)
    assert body["dates_read"] is None


def test_ak6_recent_uploads_lists_the_newest_five(client, auth):
    setup(client, auth)
    for day in range(1, 8):
        post(client, auth, "odometer", ODO + f"KA01AA0001,2026-12-{day:02d}T10:00,{1000 + day}\n", name=f"f{day}.csv")
    rows = report(client, auth)["checks"]["recent_uploads"]
    assert [r["filename"] for r in rows] == ["f7.csv", "f6.csv", "f5.csv", "f4.csv", "f3.csv"]


def test_ak7_the_empty_report_has_the_key(client, auth):
    assert report(client, auth)["checks"]["recent_uploads"] == []


CHARGE = "registration,occurred_at,started_at,event_type,quantity,unit,is_full,measure_point,source\n"
CHARGE_ONE = "registration,occurred_at,event_type,quantity,unit,is_full,measure_point,source\n"


def ev_car(client, auth):
    add_vehicles(client, auth, rows=("KA01AA0001,Nexon,ev,6,km/kWh",))
    add_source(client, auth)


def charge_rows(started_values, header=CHARGE):
    lines = []
    for i, started in enumerate(started_values):
        day = 3 + i
        if header == CHARGE:
            lines.append(f"KA01AA0001,2026-11-{day:02d}T06:10:00,{started},charge,30,kWh,true,wall,charger\n")
        else:
            lines.append(f"KA01AA0001,2026-11-{day:02d}T06:10:00,charge,30,kWh,true,wall,charger\n")
    return header + "".join(lines)


def test_bz_scan1_a_misshaped_started_at_refuses_the_whole_file_and_is_recorded(client, auth):
    ev_car(client, auth)
    before = counts(client)
    text = charge_rows(["2026-11-02T22:10:00", "2026-11-03T22:10:00", "2026-11-04T22:10:00", "04/11/2026 22:10"])
    response = post(client, auth, "energy", text)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "date_format" and detail["column"] == "started_at"
    assert detail["line"] == 5 and detail["value"] == "04/11/2026 22:10" and detail["accepted"]
    after = counts(client)
    assert after[0] == before[0] and after[1] == before[1]
    with client.session_factory() as s:
        from app.models import EnergyEvent, UploadRefusal

        assert s.scalar(select(func.count()).select_from(EnergyEvent)) == 0
        assert s.scalar(select(func.count()).select_from(UploadRefusal)) == 1


def test_bz_scan2_a_blank_started_at_on_some_rows_loads(client, auth):
    ev_car(client, auth)
    response = post(client, auth, "energy", charge_rows(["", "2026-11-03T22:10:00", ""]))
    assert response.status_code == 200 and response.json()["loaded"] == 3


def test_bz_scan3_a_file_with_no_started_at_column_loads_as_before(client, auth):
    ev_car(client, auth)
    response = post(client, auth, "energy", charge_rows(["x", "y"], header=CHARGE_ONE))
    assert response.status_code == 200 and response.json()["loaded"] == 2


def test_bz_scan4_started_at_after_occurred_at_rejects_that_row_only(client, auth):
    ev_car(client, auth)
    text = CHARGE + (
        "KA01AA0001,2026-11-03T06:10:00,2026-11-03T22:10:00,charge,30,kWh,true,wall,charger\n"
        "KA01AA0001,2026-11-04T06:10:00,2026-11-03T22:10:00,charge,30,kWh,true,wall,charger\n"
    )
    body = post(client, auth, "energy", text).json()
    assert body["loaded"] == 1 and body["rejected"] == 1
    assert any("started_at is after occurred_at" in str(i) for i in body["issues"])


def test_bz_scan5_the_dates_read_are_those_of_occurred_at(client, auth):
    ev_car(client, auth)
    body = post(client, auth, "energy", charge_rows(["2026-10-01T22:10:00", "", "2026-11-04T01:00:00"])).json()
    assert body["dates_read"]["column"] == "occurred_at"
    assert body["dates_read"]["first"] == "2026-11-03" and body["dates_read"]["last"] == "2026-11-05"
    assert body["dates_read"]["rows"] == 3


def test_bz_scan6_the_trips_file_is_unchanged(client, auth):
    before = setup(client, auth)
    ok = post(client, auth, "trips", TRIPS + "KA01AA0001,2026-11-03T08:00:00,2026-11-03T09:00:00,20,platform\n")
    assert ok.status_code == 200 and ok.json()["dates_read"]["column"] == "started_at"
    bad = post(client, auth, "trips", TRIPS + "KA01AA0001,2026-11-03T08:00:00,03/11/2026 09:00,20,platform\n")
    assert bad.status_code == 422 and bad.json()["detail"]["column"] == "ended_at"
    assert counts(client)[1] == before[1] + 1
