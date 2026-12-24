import json
from datetime import date, datetime, timedelta

from sqlalchemy import func, select

from app.db import Base
from app.models import Upload
from test_freshness import owner_of, seed
from test_report import report
from test_summary import summary
from test_upload import auth, make_owner

BASE = date(2026, 9, 1)


def uploads(client, offsets, name="A Cabs", loaded=10):
    with client.session_factory() as s:
        owner = owner_of(s, name)
        for offset in offsets:
            s.add(
                Upload(
                    owner_id=owner.id,
                    kind="trips",
                    filename="f.csv",
                    sha256="0" * 64,
                    uploaded_at=datetime.combine(BASE + timedelta(days=offset), datetime.min.time()) + timedelta(hours=9),
                    rows_total=loaded,
                    rows_loaded=loaded,
                )
            )
        s.commit()


def fresh(client, auth, as_of):
    return report(client, auth, as_of=(BASE + timedelta(days=as_of)).isoformat())["headline"]["freshness"]


def stale_car(client, last_data_offset):
    seed(client, trips=[("platform", BASE + timedelta(days=last_data_offset))])


def test_au1_a_monthly_rhythm_reads_thirty_days_and_names_the_risk(client, auth):
    stale_car(client, 90)
    uploads(client, [0, 30, 60, 90])
    f = fresh(client, auth, 100)
    assert f["stale"] is True
    assert f["rhythm"]["days"] == 30 and f["rhythm"]["uploads"] == 4
    assert f["rhythm"]["text"] == (
        "You usually upload about every 30 days; the last upload was 10 days ago. "
        "With 30 days between uploads, a leak can run that long before it is seen."
    )


def test_au2_fewer_than_the_minimum_gives_no_rhythm_and_the_message_is_unchanged(client, auth):
    stale_car(client, 60)
    uploads(client, [0, 30, 60])
    f = fresh(client, auth, 100)
    assert f["stale"] is True and f["rhythm"] is None
    assert f["message"].startswith("Nothing has been checked since")


def test_au3_a_short_rhythm_gives_the_first_sentence_only(client, auth):
    stale_car(client, 16)
    uploads(client, [0, 2, 4, 6, 8, 10, 12, 14, 16])
    f = fresh(client, auth, 25)
    assert f["stale"] is True and f["rhythm"]["days"] == 2
    assert f["rhythm"]["text"] == "You usually upload about every 2 days; the last upload was 9 days ago."


def test_au4_a_feed_that_is_not_stale_has_no_rhythm(client, auth):
    stale_car(client, 98)
    uploads(client, [0, 30, 60, 90])
    f = fresh(client, auth, 100)
    assert f["stale"] is False and f["rhythm"] is None


def test_au5_a_repeated_file_on_the_same_day_counts_once(client, auth):
    stale_car(client, 90)
    uploads(client, [0, 30, 30, 60, 90, 90])
    f = fresh(client, auth, 100)
    assert f["rhythm"]["uploads"] == 4 and f["rhythm"]["days"] == 30


def test_au6_an_upload_with_no_rows_loaded_is_ignored(client, auth):
    stale_car(client, 90)
    uploads(client, [0, 30, 60])
    uploads(client, [90], loaded=0)
    f = fresh(client, auth, 100)
    assert f["rhythm"] is None
    uploads(client, [89])
    assert fresh(client, auth, 100)["rhythm"]["uploads"] == 4


def test_au7_stale_days_and_the_message_are_the_same_with_or_without_a_rhythm(client, auth):
    stale_car(client, 90)
    without = fresh(client, auth, 100)
    uploads(client, [0, 30, 60, 90])
    with_rhythm = fresh(client, auth, 100)
    assert with_rhythm["stale_days"] == without["stale_days"] == 3
    assert with_rhythm["message"] == without["message"]
    assert client.put("/settings", json={"rhythm_min_uploads": 5}, headers=auth).status_code == 200
    assert fresh(client, auth, 100)["rhythm"] is None
    assert fresh(client, auth, 100)["stale_days"] == 3
    for bad in (2, 51):
        refused = client.put("/settings", json={"rhythm_min_uploads": bad}, headers=auth)
        assert refused.status_code == 422 and "from 3 to 50" in refused.json()["errors"][0]["message"]


def test_au8_another_owners_uploads_are_not_read_and_reads_write_nothing(client, auth):
    make_owner(client, "B Cabs", "token-b")
    stale_car(client, 90)
    uploads(client, [0, 30, 60, 90], name="B Cabs")
    assert fresh(client, auth, 100)["rhythm"] is None

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    body = report(client, auth, as_of=(BASE + timedelta(days=100)).isoformat())
    assert counts() == before
    assert "driver" not in json.dumps(body).lower()


def test_au9_uploads_after_as_of_are_ignored(client, auth):
    stale_car(client, 90)
    uploads(client, [0, 30, 60, 90, 100, 101, 102])
    f = fresh(client, auth, 95)
    assert f["rhythm"]["uploads"] == 4 and f["rhythm"]["days"] == 30


def test_au_the_summary_caveat_carries_the_text_when_the_feed_is_stale(client, auth):
    from app.timeutil import now_ist

    today = now_ist().date()
    seed(client, trips=[("platform", today - timedelta(days=40))])
    with client.session_factory() as s:
        owner = owner_of(s)
        for offset in (120, 90, 60, 30):
            s.add(
                Upload(
                    owner_id=owner.id,
                    kind="trips",
                    filename="f.csv",
                    sha256="0" * 64,
                    uploaded_at=datetime.combine(today - timedelta(days=offset), datetime.min.time()) + timedelta(hours=9),
                    rows_loaded=5,
                )
            )
        s.commit()
    client.post("/rebuild", headers=auth)
    body = summary(client, auth, start=(today - timedelta(days=60)).isoformat(), end=today.isoformat())
    text = body["freshness"]["rhythm"]["text"]
    assert text.startswith("You usually upload about every 30 days; the last upload was 30 days ago.")
    assert all(text in car["caveat_lines"] for car in body["cars"]) and body["cars"]
