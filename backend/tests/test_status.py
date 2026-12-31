import json
from datetime import datetime

from sqlalchemy import func, select

from app.db import Base
from app.models import EnergyEvent, EnergyNotCounted, EnergyWindow, Owner, Upload, Vehicle
from test_energy import add_event
from test_report import build, report
from test_summary import summary
from test_upload import auth, make_owner, post

HEADER = "registration,occurred_at,event_type,quantity,unit,status\n"
PLAIN = "registration,occurred_at,event_type,quantity,unit\n"
CAR = "KA01AA0001"


def fills(session, owner, car):
    add_event(session, owner, car, datetime(2026, 11, 2, 13), 30, odo=1100)
    add_event(session, owner, car, datetime(2026, 11, 3, 13), 30, odo=1200)
    add_event(session, owner, car, datetime(2026, 11, 4, 13), 30, odo=1300)


def used(client):
    with client.session_factory() as s:
        return sorted(
            w.used_qty for w in s.scalars(select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None)))
        )


def counted(client):
    with client.session_factory() as s:
        return s.scalar(select(func.count()).select_from(EnergyEvent))


def stored(client):
    with client.session_factory() as s:
        return list(s.scalars(select(EnergyNotCounted).order_by(EnergyNotCounted.id)))


def test_aq1_a_cancelled_row_is_not_in_the_window_and_is_listed_with_its_figures(client, auth):
    build(client, [("OOOOOO", fills)])
    before = used(client)
    assert before == [30.0, 30.0]
    row = f"{CAR},2026-11-03T20:00:00,refuel,25,litre,cancelled\n"
    result = post(client, auth, "energy", HEADER + row)
    assert result.status_code == 200
    body = result.json()
    assert body["loaded"] == 0 and body["rows_not_counted"] == 1 and body["status_column"] is True
    assert used(client) == before and counted(client) == 3
    rows = report(client, auth)["checks"]["energy_status"]["not_counted"]
    assert len(rows) == 1
    assert rows[0]["quantity"] == 25 and rows[0]["unit"] == "litre" and rows[0]["status"] == "cancelled"
    assert rows[0]["text"] == "Not counted: cancelled. 25.00 litre on 2026-11-03 (manual)."
    with client.session_factory() as s:
        assert s.scalars(select(EnergyEvent).where(EnergyEvent.quantity == 25)).first() is None


def test_aq1_the_same_row_without_a_status_column_still_counts_as_before(client, auth):
    build(client, [("OOOOOO", fills)])
    before = used(client)
    post(client, auth, "energy", PLAIN + f"{CAR},2026-11-03T20:00:00,refuel,25,litre\n")
    assert used(client) != before and counted(client) == 4


def test_aq2_an_unknown_pending_or_blank_status_rejects_the_row_and_the_rest_loads(client, auth):
    build(client, [("OOOOOO", lambda s, o, c: None)])
    text = HEADER + "".join(
        f"{CAR},2026-11-0{day}T13:00:00,refuel,30,litre,{status}\n"
        for day, status in ((2, "bogus"), (3, "pending"), (4, ""), (5, "completed"))
    )
    body = post(client, auth, "energy", text).json()
    assert body["loaded"] == 1 and body["rejected"] == 3
    rejected = [i for i in body["issues"] if i["category"] == "rejected"]
    assert [i["row"] for i in rejected] == [2, 3, 4]
    assert all("status must be one of completed, cancelled, declined, failed, refunded" in i["reason"] for i in rejected)
    assert "a pending row should be sent when it is final" in rejected[0]["reason"]


def test_aq3_quantities_on_completed_and_not_counted_rows(client, auth):
    build(client, [("OOOOOO", lambda s, o, c: None)])
    text = HEADER + "".join(
        [
            f"{CAR},2026-11-02T13:00:00,refuel,0,litre,completed\n",
            f"{CAR},2026-11-03T13:00:00,refuel,-5,litre,completed\n",
            f"{CAR},2026-11-04T13:00:00,refuel,0,litre,failed\n",
            f"{CAR},2026-11-05T13:00:00,refuel,-5,litre,failed\n",
        ]
    )
    body = post(client, auth, "energy", text).json()
    reasons = {i["row"]: i["reason"] for i in body["issues"] if i["category"] == "rejected"}
    assert set(reasons) == {2, 3, 5}
    assert reasons[2].startswith("quantity must be above 0; send a cancelled or refunded transaction")
    assert reasons[3] == reasons[2] and reasons[5] == "quantity must be 0 or more"
    assert body["rows_not_counted"] == 1 and body["loaded"] == 0
    assert stored(client)[0].quantity == 0 and stored(client)[0].status == "failed"


def test_aq4_a_file_without_a_status_column_loads_as_before_and_says_so(client, auth):
    build(client, [("OOOOOO", fills)])
    body = post(client, auth, "energy", PLAIN + f"{CAR},2026-11-05T13:00:00,refuel,30,litre\n").json()
    assert body["loaded"] == 1 and body["status_column"] is False and body["rows_not_counted"] == 0
    status = report(client, auth)["checks"]["energy_status"]
    assert status["status_column_seen"] is False
    assert status["message"] == (
        "event status not checked: the last energy file had no status column, "
        "so cancelled or refunded rows would have counted"
    )
    post(client, auth, "energy", HEADER + f"{CAR},2026-11-06T13:00:00,refuel,30,litre,completed\n")
    status = report(client, auth)["checks"]["energy_status"]
    assert status["status_column_seen"] is True and status["message"] == ""


def test_aq4_with_no_energy_upload_the_status_is_unknown(client, auth):
    status = report(client, auth)["checks"]["energy_status"]
    assert status == {"status_column_seen": None, "message": "", "not_counted": []}


def test_aq5_a_reupload_leaves_the_table_unchanged(client, auth):
    build(client, [("OOOOOO", fills)])
    text = HEADER + f"{CAR},2026-11-03T20:00:00,refuel,25,litre,cancelled\n{CAR},2026-11-03T21:00:00,refuel,5,litre,refunded\n"
    post(client, auth, "energy", text)
    before = [(r.id, r.status, r.quantity, r.upload_id) for r in stored(client)]
    again = post(client, auth, "energy", text, name="again.csv").json()
    assert again["rows_not_counted"] == 0 and again["duplicates"] == 2
    assert [(r.id, r.status, r.quantity, r.upload_id) for r in stored(client)] == before


def test_aq6_a_cancelled_row_for_another_owners_car_is_rejected(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    build(client, [("OOOOOO", fills)])
    body = post(client, other, "energy", HEADER + f"{CAR},2026-11-03T20:00:00,refuel,25,litre,cancelled\n").json()
    assert body["rejected"] == 1 and body["rows_not_counted"] == 0
    assert stored(client) == []


def test_aq7_two_owners_reads_write_nothing_and_no_driver(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    build(client, [("OOOOOO", fills)])
    post(client, auth, "energy", HEADER + f"{CAR},2026-11-03T20:00:00,refuel,25,litre,cancelled\n")

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    body = report(client, auth)
    summary(client, auth)
    assert counts() == before
    assert report(client, other)["checks"]["energy_status"]["not_counted"] == []
    assert "driver" not in json.dumps(body).lower()


def test_aq8_the_table_carries_owner_id(session):
    from sqlalchemy import inspect

    columns = {c["name"] for c in inspect(session.get_bind()).get_columns("energy_not_counted")}
    assert "owner_id" in columns and {"status", "upload_id", "row_number"} <= columns


def test_aq9_the_summary_counts_not_counted_rows_and_the_caveat_names_them(client, auth):
    build(client, [("OOOOOO", fills)])
    text = HEADER + (
        f"{CAR},2026-11-03T20:00:00,refuel,25,litre,cancelled\n"
        f"{CAR},2026-11-03T21:00:00,refuel,10,litre,cancelled\n"
        f"{CAR},2026-11-04T20:00:00,refuel,5,litre,refunded\n"
    )
    post(client, auth, "energy", text)
    car = summary(client, auth, start="2026-11-01", end="2026-11-07")["cars"][0]
    assert car["not_counted_events"] == {"count": 3, "by_status": {"cancelled": 2, "refunded": 1}}
    assert "3 energy rows not counted (cancelled 2, refunded 1)" in car["caveat_lines"]


def test_aq9_the_summary_carries_the_missing_status_message(client, auth):
    build(client, [("OOOOOO", fills)])
    post(client, auth, "energy", PLAIN + f"{CAR},2026-11-05T13:00:00,refuel,30,litre\n")
    car = summary(client, auth, start="2026-11-01", end="2026-11-07")["cars"][0]
    assert any(line.startswith("event status not checked") for line in car["caveat_lines"])
    assert car["not_counted_events"] == {"count": 0, "by_status": {}}


def test_aq10_a_row_with_another_status_for_a_stored_fill_is_stored_and_linked_with_an_issue(client, auth):
    build(client, [("OOOOOO", fills)])
    body = post(client, auth, "energy", HEADER + f"{CAR},2026-11-03T13:00:00,refuel,30,litre,cancelled\n").json()
    assert body["duplicates"] == 0 and body["rows_not_counted"] == 1
    assert body["issues"][0]["category"] == "reported_cancelled"
    assert body["issues"][0]["reason"] == "reported cancelled after it was counted: the fill still counts; see the report"
    assert len(stored(client)) == 1 and counted(client) == 3
    with client.session_factory() as s:
        upload = s.scalars(select(Upload).order_by(Upload.id.desc())).first()
        assert upload.rows_duplicate == 0 and upload.rows_not_counted == 1 and upload.status_column is True
