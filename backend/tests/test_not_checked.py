import csv
import io
from datetime import timedelta

from sqlalchemy import select

from app.models import HoldMark
from app.services.holds import not_fully_checked_text
from app.timeutil import now_ist
from test_export import column_by_prefix, fetch, parse
from test_notes import big_fill
from test_report import build, report
from test_summary import summary
from test_trips import fast
from test_upload import auth


def scene(session, owner, car):
    fast()(session, owner, car)
    big_fill(session, owner, car)


def age(client, **days):
    today = now_ist().date()
    with client.session_factory() as s:
        for mark in s.scalars(select(HoldMark)):
            if mark.kind in days:
                mark.first_seen_on = today - timedelta(days=days[mark.kind])
        s.commit()


def test_ap1_a_20_day_trip_hold_and_a_15_day_fill_hold_give_the_exact_sentence(client, auth):
    build(client, [("OOOOO", scene)])
    age(client, trip=20, fill=15)
    car = summary(client, auth)["cars"][0]
    assert car["not_fully_checked_items"] == [
        {"kind": "trip", "count": 1, "oldest_waiting_days": 20},
        {"kind": "fill", "count": 1, "oldest_waiting_days": 15},
    ]
    sentence = "not fully checked: 1 trip held for 20 days; 1 fill held for 15 days"
    assert sentence in car["caveat_lines"]
    assert "something has waited" not in " ".join(car["caveat_lines"])
    rows = {r["registration"]: r for r in parse(fetch(client, auth)) if r["row_kind"] == "car"}
    cell = rows[car["registration"]]["caveats"]
    assert sentence in cell.split(" | ")
    head = report(client, auth)["headline"]["not_fully_checked"]["cars"][0]
    assert [i["kind"] for i in head["items"]] == ["trip", "fill"] and head["oldest_waiting_days"] == 20
    assert head["text"] == sentence


def test_ap2_a_hold_at_or_under_the_age_limit_is_not_listed(client, auth):
    build(client, [("OOOOO", scene)])
    age(client, trip=14, fill=14)
    car = summary(client, auth)["cars"][0]
    assert car["not_fully_checked_items"] == [] and car["not_fully_checked"] is False
    assert not any(line.startswith("not fully checked") for line in car["caveat_lines"])
    age(client, trip=14, fill=15)
    car = summary(client, auth)["cars"][0]
    assert [i["kind"] for i in car["not_fully_checked_items"]] == ["fill"]


def test_ap3_the_days_judged_header_is_the_long_text_and_the_values_are_unchanged(client, auth):
    build(client, [("OOOOO", scene)])
    text = fetch(client, auth).content.decode("utf-8")[1:]
    header = next(csv.reader(io.StringIO(text)))
    long_header = "days_judged (days judged as part of a longer reading are not in this column)"
    assert long_header in header and "days_judged" not in header
    rows = list(csv.DictReader(io.StringIO(text)))
    body = summary(client, auth)
    car = next(r for r in rows if r["row_kind"] == "car")
    assert int(column_by_prefix(car, "days_judged")) == body["cars"][0]["days"]["judged"]
    assert [h for h in header if h.startswith("days_judged")] == [long_header]


def test_ap4_plural_and_singular_wording():
    one = [{"kind": "trip", "count": 1, "oldest_waiting_days": 1}]
    assert not_fully_checked_text(one) == "not fully checked: 1 trip held for 1 day"
    many = [
        {"kind": "trip", "count": 2, "oldest_waiting_days": 20},
        {"kind": "odometer_reading", "count": 1, "oldest_waiting_days": 16},
        {"kind": "fill", "count": 3, "oldest_waiting_days": 15},
        {"kind": "registration_match", "count": 2, "oldest_waiting_days": 30},
    ]
    assert not_fully_checked_text(many) == (
        "not fully checked: 2 trips held for 20 days; 1 odometer reading held for 16 days; "
        "3 fills held for 15 days; 2 registration matches held for 30 days"
    )
