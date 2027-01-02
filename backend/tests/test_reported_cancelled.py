import json
from datetime import timedelta

from sqlalchemy import func, select

from app.db import Base
from app.models import EnergyEvent, EnergyNotCounted, EnergyWindow, Upload
from app.timeutil import now_ist
from test_decisions import log
from test_report import build, report
from test_status import CAR, HEADER, fills, post, stored, summary, used
from test_upload import auth, make_owner

FILL = f"{CAR},2026-11-03T13:00:00,refuel,30,litre,{{}}\n"


def event_id(client, day=3):
    with client.session_factory() as s:
        return s.scalars(select(EnergyEvent).where(func.strftime("%d", EnergyEvent.occurred_at) == f"{day:02d}")).first().id


def report_cancelled(client, auth, status="cancelled", name="late.csv"):
    return post(client, auth, "energy", HEADER + FILL.format(status), name=name).json()


def items(client, auth, **params):
    return report(client, auth, **params)["checks"]["energy_reported_cancelled"]


def waiting(client, auth):
    found = report(client, auth)["headline"]["waiting_for_you"]["items"]
    kept = [i for i in found if i["kind"] == "fills_reported_cancelled"]
    return {"total": sum(i["count"] for i in kept), "items": kept}


def test_as1_a_cancelled_report_for_a_counted_fill_is_listed_with_both_rows_and_the_window(client, auth):
    build(client, [("OOOOOO", fills)])
    body = report_cancelled(client, auth)
    assert body["rows_not_counted"] == 1
    assert body["issues"][0]["category"] == "reported_cancelled"
    rows = items(client, auth)
    assert len(rows) == 1
    row = rows[0]
    assert row["energy_event_id"] == event_id(client)
    assert row["fill"]["quantity"] == 30 and row["fill"]["unit"] == "litre"
    assert [r["status"] for r in row["reports"]] == ["cancelled"]
    assert row["window"]["state"] and row["window"]["start"]
    assert row["text"].startswith(f"{CAR}: a fill of 30.00 litre on 2026-11-03 is counted, and a later file reported it cancelled.")
    assert row["text"].endswith("Nothing was changed.")
    assert waiting(client, auth) == {"total": 1, "items": [{"kind": "fills_reported_cancelled", "count": 1}]}
    assert used(client) == [30.0, 30.0]


def test_as2_leave_it_out_needs_a_note_and_the_window_stops_using_the_fill(client, auth):
    build(client, [("OOOOOO", fills)])
    report_cancelled(client, auth)
    fill = event_id(client)
    for body in ({"status": "excluded"}, {"status": "excluded", "note": "  "}):
        assert client.post(f"/energy-events/{fill}/review", json=body, headers=auth).status_code == 422
    assert len(items(client, auth)) == 1
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(EnergyEvent)) == 3
    ok = client.post(f"/energy-events/{fill}/review", json={"status": "excluded", "note": "card says cancelled"}, headers=auth)
    assert ok.status_code == 200
    assert items(client, auth) == []
    assert waiting(client, auth)["total"] == 0
    assert 60.0 not in used(client) and sorted(used(client)) != [30.0, 30.0]
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(EnergyEvent)) == 3
        assert s.scalar(select(func.count()).select_from(EnergyNotCounted)) == 1
    assert [(e.kind, e.choice, e.leaves_evidence_out) for e in log(client)] == [("fill_review", "excluded", True)]


def test_as3_keep_it_counted_clears_the_item_and_changes_no_window(client, auth):
    build(client, [("OOOOOO", fills)])
    report_cancelled(client, auth)
    before = used(client)
    fill = event_id(client)
    ok = client.post(f"/energy-events/{fill}/review", json={"status": "confirmed"}, headers=auth)
    assert ok.status_code == 200
    assert items(client, auth) == [] and waiting(client, auth)["total"] == 0
    assert used(client) == before
    assert [e.choice for e in log(client) if e.kind == "fill_review"] == ["confirmed"]


def test_as4_two_reports_for_one_fill_are_one_item(client, auth):
    build(client, [("OOOOOO", fills)])
    report_cancelled(client, auth)
    report_cancelled(client, auth, status="refunded", name="refund.csv")
    rows = items(client, auth)
    assert len(rows) == 1
    assert [r["status"] for r in rows[0]["reports"]] == ["cancelled", "refunded"]
    assert "reported it cancelled and refunded" in rows[0]["text"]
    assert waiting(client, auth)["total"] == 1


def test_as5_the_same_file_again_stores_nothing_new(client, auth):
    build(client, [("OOOOOO", fills)])
    report_cancelled(client, auth)
    before = [(r.id, r.status, r.counted_event_id) for r in stored(client)]
    again = report_cancelled(client, auth, name="again.csv")
    assert again["duplicates"] == 1 and again["rows_not_counted"] == 0
    assert [(r.id, r.status, r.counted_event_id) for r in stored(client)] == before


def test_as6_a_completed_row_after_a_cancelled_row_loads_with_no_item(client, auth):
    build(client, [("OOOOOO", lambda s, o, c: None)])
    post(client, auth, "energy", HEADER + FILL.format("cancelled"))
    assert stored(client)[0].counted_event_id is None
    body = post(client, auth, "energy", HEADER + FILL.format("completed"), name="later.csv").json()
    assert body["loaded"] == 1
    assert items(client, auth) == []


def test_as7_another_owners_fill_is_404_and_reads_write_nothing(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    build(client, [("OOOOOO", fills)])
    report_cancelled(client, auth)
    fill = event_id(client)
    refused = client.post(f"/energy-events/{fill}/review", json={"status": "excluded", "note": "x"}, headers=other)
    assert refused.status_code == 404
    assert items(client, other) == []

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    body = report(client, auth)
    summary(client, auth)
    assert counts() == before
    assert "driver" not in json.dumps(body).lower()


def test_as8_the_link_is_set_only_for_the_owners_own_fill(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    build(client, [("OOOOOO", fills)])
    body = post(client, other, "energy", HEADER + FILL.format("cancelled")).json()
    assert body["rejected"] == 1 and body["rows_not_counted"] == 0
    assert stored(client) == []
    report_cancelled(client, auth)
    assert stored(client)[0].counted_event_id == event_id(client)


def test_as9_the_caveat_and_the_csv_carry_the_line_with_its_age(client, auth):
    build(client, [("OOOOOO", fills)])
    report_cancelled(client, auth)
    with client.session_factory() as s:
        for upload in s.scalars(select(Upload).where(Upload.kind == "energy")):
            upload.uploaded_at = now_ist() - timedelta(days=20)
        s.commit()
    row = items_with_age(client, auth)
    assert row["waiting_days"] == 20
    start = (now_ist().date() - timedelta(days=60)).isoformat()
    end = now_ist().date().isoformat()
    car = summary(client, auth, start=start, end=end)["cars"][0]
    assert "not fully checked: 1 fill reported cancelled after it was counted, waiting 20 days" in car["caveat_lines"]
    exported = client.get("/fleet/summary.csv", params={"start": start, "end": end}, headers=auth)
    assert "1 fill reported cancelled after it was counted, waiting 20 days" in exported.content.decode("utf-8-sig")
    headline = report(client, auth)["headline"]["not_fully_checked"]
    assert headline["cars"][0]["items"] == [{"kind": "fill_reported_cancelled", "count": 1, "oldest_waiting_days": 20}]


def items_with_age(client, auth):
    return items(client, auth)[0]


def test_as10_a_fill_with_no_report_still_cannot_be_left_out(client, auth):
    build(client, [("OOOOOO", fills)])
    fill = event_id(client)
    refused = client.post(f"/energy-events/{fill}/review", json={"status": "excluded", "note": "x"}, headers=auth)
    assert refused.status_code == 422
    assert refused.json()["detail"]["sentence"] == "Only a possible duplicate can be left out. Nothing was changed."
