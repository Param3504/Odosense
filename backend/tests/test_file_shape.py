import pytest
from sqlalchemy import func, select

from app.models import OdometerReading, Upload, UploadRefusal
from test_notes import report
from test_upload import add_vehicles, auth, make_owner

PLATE = "KA01AA0001"
CASES = {
    "odometer": ("registration,recorded_at,reading_km", f"{PLATE},2026-12-01T08:00:00,1000"),
    "trips": (
        "registration,started_at,ended_at,distance_km,source",
        f"{PLATE},2026-12-01T08:00:00,2026-12-01T09:00:00,20,platform",
    ),
    "energy": (
        "registration,occurred_at,event_type,quantity,unit",
        f"{PLATE},2026-12-01T08:00:00,refuel,30,litre",
    ),
}


def send(client, auth, kind, content, name="f.csv"):
    return client.post(f"/uploads/{kind}", files={"file": (name, content, "text/csv")}, headers=auth)


def stored(client):
    with client.session_factory() as s:
        return (
            s.scalar(select(func.count()).select_from(Upload)),
            s.scalar(select(func.count()).select_from(OdometerReading)),
        )


def refusals(client):
    with client.session_factory() as s:
        return list(s.scalars(select(UploadRefusal).order_by(UploadRefusal.id)))


@pytest.fixture()
def fleet(client, auth):
    add_vehicles(client, auth)
    client.post("/sources", json={"name": "platform", "coverage": "all_movement", "note": "x"}, headers=auth)
    return client


def test_br1_a_byte_order_mark_and_untidy_headers_load_for_each_kind(fleet, auth):
    for kind, (header, row) in CASES.items():
        names = header.split(",")
        untidy = ",".join(f" {n.upper()} " if i % 2 == 0 else n.title() for i, n in enumerate(names))
        content = b"\xef\xbb\xbf" + f"{untidy}\n{row}\n".encode()
        response = send(fleet, auth, kind, content)
        assert response.status_code == 200, (kind, response.text)
        assert response.json()["loaded"] == 1 and response.json()["rejected"] == 0


@pytest.mark.parametrize("mark,name", [(";", "semicolon"), ("\t", "tab"), ("|", "pipe")])
def test_br2_a_file_with_another_separator_is_refused_by_name(fleet, auth, mark, name):
    for kind, (header, row) in CASES.items():
        before = stored(fleet)
        content = f"{header.replace(',', mark)}\n{row.replace(',', mark)}\n".encode()
        response = send(fleet, auth, kind, content)
        assert response.status_code == 422
        detail = response.json()["detail"]
        message = (
            f"Line 1 looks {name} separated, not comma separated. Save the file as comma separated CSV and "
            "upload it again. Nothing was loaded."
        )
        assert detail == {"code": "delimiter", "line": 1, "message": message}
        assert stored(fleet) == before
        last = refusals(fleet)[-1]
        assert last.code == "delimiter" and last.reason == message and last.line == 1


def test_br2_the_refusal_is_named_in_the_report(fleet, auth):
    send(fleet, auth, "odometer", b"registration;recorded_at;reading_km\n")
    item = report(fleet, auth)["headline"]["refused_files"]["items"][0]
    assert "looks semicolon separated" in item["reason"] and "looks semicolon separated" in item["text"]
    top = report(fleet, auth)["checks"]["recent_uploads"][0]
    assert top["refused"] is True and top["reason"] == item["reason"] and top["line"] == 1


def test_br3_a_missing_column_names_it_and_lists_the_columns_found(fleet, auth):
    response = send(fleet, auth, "energy", b"registration,occurred_at,event_type,quantity\nKA01AA0001,2026-12-01T08:00:00,refuel,30\n")
    assert response.status_code == 422
    assert response.json()["detail"] == (
        "missing required columns: unit. Columns found: registration, occurred_at, event_type, quantity"
    )
    assert refusals(fleet)[-1].reason == response.json()["detail"]


def test_br3_only_twenty_columns_each_cut_at_forty_characters_are_shown(fleet, auth):
    header = ",".join(f"{'x' * 50}{i}" for i in range(25))
    response = send(fleet, auth, "odometer", f"{header}\n".encode())
    detail = response.json()["detail"]
    found = detail.split("Columns found: ")[1].split(", ")
    assert len(found) == 20 and all(len(c) == 40 for c in found)


def test_br3_a_value_is_never_guessed_from_a_near_header(fleet, auth):
    response = send(fleet, auth, "odometer", b"registration,recorded at,reading_km\nKA01AA0001,2026-12-01T08:00:00,1000\n")
    assert response.status_code == 422 and "missing required columns: recorded_at." in response.json()["detail"]
    assert stored(fleet)[1] == 0


def test_br4_a_byte_outside_utf8_names_its_line(fleet, auth):
    content = (
        b"registration,recorded_at,reading_km\n"
        b"KA01AA0001,2026-12-01T08:00:00,1000\n"
        b"KA01AA0001 \xe9,2026-12-02T08:00:00,1010\n"
    )
    response = send(fleet, auth, "odometer", content)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "encoding" and detail["line"] == 3
    assert detail["message"] == (
        "Line 3 has a character that is not UTF-8 (the file looks saved in a Windows or other code page). "
        "Save it as CSV UTF-8 and upload it again. Nothing was loaded."
    )
    assert stored(fleet)[1] == 0


def test_br4_the_line_is_counted_from_raw_bytes_after_a_byte_order_mark(fleet, auth):
    content = b"\xef\xbb\xbfregistration,recorded_at,reading_km\n\xe9\n"
    assert send(fleet, auth, "odometer", content).json()["detail"]["line"] == 2


def test_br4_utf16_and_a_workbook_get_their_own_messages(fleet, auth):
    before = stored(fleet)
    text = "registration,recorded_at,reading_km\nKA01AA0001,2026-12-01T08:00:00,1000\n"
    for content in (text.encode("utf-16"), b"\xfe\xff" + text.encode("utf-16-be")):
        response = send(fleet, auth, "odometer", content)
        assert response.json()["detail"] == {
            "code": "encoding",
            "line": None,
            "message": "This file is UTF-16 text. Save it as CSV UTF-8 and upload it again. Nothing was loaded.",
        }
    response = send(fleet, auth, "odometer", b"PK\x03\x04\x14\x00")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "encoding"
    assert response.json()["detail"]["message"].startswith("This file is a workbook, not a CSV.")
    assert all(r.code == "encoding" for r in refusals(fleet))
    assert stored(fleet) == before


def test_br5_blank_lines_and_a_line_of_commas_add_no_rows(fleet, auth):
    header, row = CASES["odometer"]
    plain = send(fleet, auth, "odometer", f"{header}\n{row}\n".encode()).json()
    padded = send(
        fleet, auth, "odometer", f"{header}\n\n{row.replace('1000', '1010').replace('08:00', '09:00')}\n\n,,\n\n".encode()
    ).json()
    assert plain["rows_total"] == 1 and padded["rows_total"] == 1
    assert padded["rejected"] == 0 and padded["loaded"] == 1


def test_br6_a_totals_line_is_still_one_rejected_row(fleet, auth):
    header, row = CASES["odometer"]
    body = send(fleet, auth, "odometer", f"{header}\n{row}\nTotal,,\n".encode()).json()
    assert body["rows_total"] == 2 and body["loaded"] == 1 and body["rejected"] == 1


def test_br7_a_repeated_header_is_refused(fleet, auth):
    before = stored(fleet)
    response = send(fleet, auth, "odometer", b"registration,recorded_at,reading_km, Registration \nKA01AA0001,2026-12-01T08:00:00,1000,x\n")
    assert response.status_code == 422
    assert response.json()["detail"] == {
        "code": "duplicate_column",
        "line": 1,
        "message": "Column registration appears twice on line 1. Nothing was loaded.",
    }
    assert stored(fleet) == before


def test_br7_blank_header_cells_are_not_repeats(fleet, auth):
    header, row = CASES["odometer"]
    response = send(fleet, auth, "odometer", f"{header},,\n{row},,\n".encode())
    assert response.status_code == 200 and response.json()["loaded"] == 1


def test_br8_a_quoted_cell_with_a_line_break_keeps_later_line_numbers_right(fleet, auth):
    header, row = CASES["odometer"]
    content = f'{header}\n"KA01AA0001\nsplit",2026-12-01T08:00:00,1000\n{row.replace("KA01AA0001", "ZZ99ZZ9999")}\n'.encode()
    body = send(fleet, auth, "odometer", content).json()
    lines = sorted(i["row"] for i in body["issues"])
    assert lines == [2, 4]
