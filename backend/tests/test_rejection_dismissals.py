from sqlalchemy import func, select

from app.models import DecisionLog, RejectionDismissal, UploadRejection
from app.notes import NOTE_REGISTER
from app.services import decisions
from test_notes import report
from test_rejections import ENERGY, ODO, PLATE, big_file, stranger_rows
from test_summary import summary
from test_upload import add_source, add_vehicles, auth, make_owner, post

TRIPS = "registration,started_at,ended_at,distance_km,source\n"
TOTAL = "Total,,\n"


def good(count, start=0):
    return "".join(
        f"{PLATE},2026-10-{1 + (start + i) // 20:02d}T{(start + i) % 20:02d}:30:00,{1000 + 10 * (start + i)}\n"
        for i in range(count)
    )


def totals_file(totals=12, good_rows=20, start=0):
    return ODO + good(good_rows, start) + TOTAL * totals


def dismiss_body(rows=12, **extra):
    return {
        "kind": "odometer",
        "code": "unknown_registration",
        "plate_key": "Total",
        "expected_rows": rows,
        "note": "a totals line from the spreadsheet",
        **extra,
    }


def head(client, auth):
    return report(client, auth)["headline"]["rejected_rows"]


def block(client, auth):
    return report(client, auth)["checks"]["rejection_dismissals"]


def recent_groups(client, auth):
    return report(client, auth)["checks"]["recent_uploads"][0]["rejections"]["groups"]


def log(client):
    with client.session_factory() as s:
        return list(s.scalars(select(DecisionLog).where(DecisionLog.kind == "rejections_dismissed").order_by(DecisionLog.id)))


def dismissals(client):
    with client.session_factory() as s:
        return list(s.scalars(select(RejectionDismissal)))


def totals_scene(client, auth):
    add_vehicles(client, auth)
    assert post(client, auth, "odometer", totals_file()).json()["rejected"] == 12


def test_bt1_twelve_totals_lines_are_dismissed_with_a_note(client, auth):
    totals_scene(client, auth)
    item = head(client, auth)["items"][0]
    assert item["open"] == 12
    group = recent_groups(client, auth)[0]
    assert group["dismiss"] == {"kind": "odometer", "code": "unknown_registration", "vehicle_id": None, "plate_key": "TOTAL", "rows": 12}
    blank = client.post("/upload-rejections/dismiss", json={**dismiss_body(), "note": " "}, headers=auth)
    assert blank.status_code == 422 and "a note is required: say why" in blank.text
    assert dismissals(client) == [] and log(client) == []
    done = client.post("/upload-rejections/dismiss", json=dismiss_body(), headers=auth)
    assert done.status_code == 200 and done.json()["rows_at_decision"] == 12
    assert head(client, auth)["items"] == [] and head(client, auth)["text"] == ""
    top = report(client, auth)["checks"]["recent_uploads"][0]["rejections"]
    assert top["open"] == 12 and top["dismissed"] == 12
    assert top["text"].endswith("12 still not loaded (12 dismissed).")
    group = top["groups"][0]
    assert group["dismissal"]["note"] == "a totals line from the spreadsheet" and group["dismissal"]["more"] == 0
    entry = log(client)[0]
    assert entry.choice == "dismissed" and entry.leaves_evidence_out is False and entry.effect["rows"] == 12
    assert entry.effect["text"] == "12 rows rejected for unknown registration (TOTAL), dismissed"
    assert decisions.decision_text(entry) == (
        "12 rows rejected for unknown registration (TOTAL), dismissed: a totals line from the spreadsheet"
    )
    items = block(client, auth)["items"]
    assert len(items) == 1 and items[0]["rows"] == 12 and items[0]["more_since"] == 0 and items[0]["reversed_on"] is None
    assert items[0]["plate"] == "TOTAL" and items[0]["note"] == "a totals line from the spreadsheet"
    assert all(c["rejected_open"] is None for c in summary(client, auth)["cars"])


def test_bt2_the_same_file_again_is_still_covered(client, auth):
    totals_scene(client, auth)
    client.post("/upload-rejections/dismiss", json=dismiss_body(), headers=auth)
    post(client, auth, "odometer", totals_file())
    assert head(client, auth)["items"] == []
    assert block(client, auth)["items"][0]["more_since"] == 0


def test_bt3_a_later_file_with_fifteen_such_rows_brings_the_group_back_with_three_more(client, auth):
    totals_scene(client, auth)
    client.post("/upload-rejections/dismiss", json=dismiss_body(), headers=auth)
    post(client, auth, "odometer", totals_file(totals=15, good_rows=40, start=100))
    item = head(client, auth)["items"][0]
    assert item["open"] == 3
    on = dismissals(client)[0].decided_at.date().isoformat()
    assert f"(3 more rows since you dismissed this on {on})" in item["text"]
    assert block(client, auth)["items"][0]["more_since"] == 3


def test_bt4_rows_with_readable_times_are_covered_by_key_and_new_times_count_as_more(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth, "platform", "all_movement")

    def trips(days, source="platform"):
        return TRIPS + "".join(
            f"{PLATE},2026-11-{d:02d}T08:00:00,2026-11-{d:02d}T09:00:00,20,{source}\n" for d in days
        )

    first = trips(range(1, 13)) + trips([20, 21, 22], "nosuch")[len(TRIPS):]
    assert post(client, auth, "trips", first).json()["rejected"] == 3
    assert len(head(client, auth)["items"]) == 1
    body = {"kind": "trips", "code": "unknown_source", "vehicle_id": recent_groups(client, auth)[0]["vehicle_id"], "expected_rows": 3, "note": "old platform"}
    assert client.post("/upload-rejections/dismiss", json=body, headers=auth).status_code == 200
    assert head(client, auth)["items"] == []
    entry = log(client)[0]
    assert entry.leaves_evidence_out is True and entry.effect["km"] == 60
    post(client, auth, "trips", first)
    assert head(client, auth)["items"] == []
    later = trips(range(13, 25)) + trips([25, 26, 27], "nosuch")[len(TRIPS):]
    post(client, auth, "trips", later)
    item = head(client, auth)["items"][0]
    assert item["open"] == 3 and "(3 more rows since you dismissed this on" in item["text"]


def test_bt5_rows_that_carried_km_leave_evidence_out_and_the_km_are_in_the_effect(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth, "platform", "all_movement")
    stored = TRIPS + "".join(
        f"{PLATE},2026-11-{d:02d}T08:00:00,2026-11-{d:02d}T10:00:00,40,platform\n" for d in range(1, 13)
    )
    post(client, auth, "trips", stored)
    clash = "".join(
        f"{PLATE},2026-11-{d:02d}T09:00:00,2026-11-{d:02d}T10:30:00,25,platform\n" for d in range(1, 4)
    )
    body = post(client, auth, "trips", TRIPS + clash + stored[len(TRIPS):].replace("08:00:00", "12:00:00").replace("10:00:00", "13:00:00")).json()
    assert body["overlaps"] == 3
    group = recent_groups(client, auth)[0]
    assert group["code"] == "overlap" and group["dismiss"]["rows"] == 3
    done = client.post(
        "/upload-rejections/dismiss",
        json={"kind": "trips", "code": "overlap", "vehicle_id": group["vehicle_id"], "expected_rows": 3, "note": "double entry"},
        headers=auth,
    )
    assert done.status_code == 200 and done.json()["km"] == 75
    entry = log(client)[0]
    assert entry.leaves_evidence_out is True and entry.effect["km"] == 75 and entry.vehicle_id == group["vehicle_id"]
    assert all(c["rejected_open"] is None for c in summary(client, auth)["cars"])


def test_bt6_a_group_with_an_unknown_plate_points_to_not_ours(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "energy", big_file())
    group = recent_groups(client, auth)[0]
    assert group["dismiss"] is None
    response = client.post(
        "/upload-rejections/dismiss",
        json={"kind": "energy", "code": "unknown_registration", "plate_key": "ZZ99ZZ9999", "expected_rows": 12, "note": "no"},
        headers=auth,
    )
    assert response.status_code == 409 and "use Not ours on the plate" in response.json()["detail"]["sentence"]
    assert dismissals(client) == []


def test_bt7_a_wrong_count_is_refused_and_writes_nothing(client, auth):
    totals_scene(client, auth)
    response = client.post("/upload-rejections/dismiss", json=dismiss_body(rows=11), headers=auth)
    assert response.status_code == 409 and response.json()["detail"]["sentence"].startswith("12 rows now, you saw")
    assert dismissals(client) == [] and log(client) == []
    assert len(head(client, auth)["items"]) == 1
    missing = client.post("/upload-rejections/dismiss", json=dismiss_body(plate_key="Nothing"), headers=auth)
    assert missing.status_code == 404


def test_bt8_a_reversal_needs_a_note_counts_the_rows_again_and_a_new_dismissal_reuses_the_row(client, auth):
    totals_scene(client, auth)
    done = client.post("/upload-rejections/dismiss", json=dismiss_body(), headers=auth).json()
    path = f"/upload-rejections/dismissals/{done['id']}/reverse"
    assert client.post(path, json={"note": ""}, headers=auth).status_code == 422
    assert client.post(path, json={}, headers=auth).status_code == 422
    back = client.post(path, json={"note": "wrong call"}, headers=auth)
    assert back.status_code == 200 and back.json()["reversed_at"] is not None
    assert head(client, auth)["items"][0]["open"] == 12
    entries = log(client)
    assert [e.choice for e in entries] == ["dismissed", "reversed"] and entries[1].reverses_id == entries[0].id
    assert block(client, auth)["items"][0]["reversed_on"] is not None
    assert recent_groups(client, auth)[0]["dismissal"] is None
    assert client.post(path, json={"note": "again"}, headers=auth).status_code == 409
    again = client.post("/upload-rejections/dismiss", json=dismiss_body(), headers=auth)
    assert again.status_code == 200 and again.json()["id"] == done["id"] and again.json()["reversed_at"] is None
    assert len(dismissals(client)) == 1 and head(client, auth)["items"] == []


def test_bt9_a_mostly_rejected_file_still_shows_in_refused_files(client, auth):
    add_vehicles(client, auth)
    post(client, auth, "odometer", ODO + good(4) + TOTAL * 8)
    assert report(client, auth)["headline"]["refused_files"]["items"]
    client.post("/upload-rejections/dismiss", json=dismiss_body(rows=8), headers=auth)
    assert report(client, auth)["headline"]["refused_files"]["items"]


def test_bt10_another_owner_sees_and_decides_nothing_and_reads_write_nothing(client, auth):
    totals_scene(client, auth)
    done = client.post("/upload-rejections/dismiss", json=dismiss_body(), headers=auth).json()
    other = make_owner(client, "B Cabs", "token-b")
    assert report(client, other)["checks"]["rejection_dismissals"]["items"] == []
    assert client.post("/upload-rejections/dismiss", json=dismiss_body(), headers=other).status_code == 404
    assert client.post(f"/upload-rejections/dismissals/{done['id']}/reverse", json={"note": "x"}, headers=other).status_code == 404
    with client.session_factory() as s:
        before = (s.scalar(select(func.count()).select_from(RejectionDismissal)), s.scalar(select(func.count()).select_from(DecisionLog)), s.scalar(select(func.count()).select_from(UploadRejection)))
    report(client, auth)
    summary(client, auth)
    with client.session_factory() as s:
        after = (s.scalar(select(func.count()).select_from(RejectionDismissal)), s.scalar(select(func.count()).select_from(DecisionLog)), s.scalar(select(func.count()).select_from(UploadRejection)))
    assert before == after
    assert ("POST", "/upload-rejections/dismiss") in decisions.DECISION_ENDPOINTS
    assert ("POST", "/upload-rejections/dismissals/{dismissal_id}/reverse") in decisions.DECISION_ENDPOINTS
    entry = next(e for e in NOTE_REGISTER if e["kind"] == "upload_rejections")
    assert "dismiss with a note" in entry["action"]


def test_bt11_an_unknown_field_in_the_body_is_refused(client, auth):
    totals_scene(client, auth)
    response = client.post("/upload-rejections/dismiss", json={**dismiss_body(), "extra": 1}, headers=auth)
    assert response.status_code == 422
