import csv
import io
from datetime import date, datetime

from sqlalchemy import func, select

from app.db import Base
from app.services import periods
from test_energy import add_event
from test_report import build
from test_retire import retire
from test_summary import summary
from test_upload import auth, make_owner


def fetch_csv(client, auth, **params):
    response = client.get("/fleet/summary.csv", params=params, headers=auth)
    assert response.status_code == 200, response.text
    return list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))


def row_counts(client):
    with client.session_factory() as s:
        return [s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables]


def test_cb1_last_month_on_new_years_day_is_december_and_names_its_reference():
    found = periods.resolve("last_month", date(2027, 1, 1), date(2026, 12, 31))
    assert (found["start"], found["end"]) == (date(2026, 12, 1), date(2026, 12, 31))
    assert found["rule"] == "the calendar month before 2027-01-01" and found["days_after_data"] == 0


def test_cb2_last_month_in_a_leap_year_has_29_days():
    found = periods.resolve("last_month", date(2028, 3, 1), date(2028, 2, 29))
    assert (found["start"], found["end"]) == (date(2028, 2, 1), date(2028, 2, 29))
    assert (found["end"] - found["start"]).days + 1 == 29


def test_cb3_last_month_in_a_plain_year_ends_on_the_28th():
    found = periods.resolve("last_month", date(2027, 3, 1), None)
    assert (found["start"], found["end"]) == (date(2027, 2, 1), date(2027, 2, 28))


def test_cb4_the_week_and_month_end_on_the_latest_data_day():
    week = periods.resolve("week", date(2027, 1, 5), date(2027, 1, 3))
    assert (week["start"], week["end"]) == (date(2026, 12, 28), date(2027, 1, 3))
    assert (week["end"] - week["start"]).days + 1 == 7
    assert week["rule"] == "the 7 days ending the latest data day, 2027-01-03"
    month = periods.resolve("month", date(2027, 1, 5), date(2027, 1, 3))
    assert month["end"] == date(2027, 1, 3) and (month["end"] - month["start"]).days + 1 == 30
    assert month["rule"] == "the 30 days ending the latest data day, 2027-01-03"


def test_cb4_a_period_with_no_data_has_no_dates():
    found = periods.resolve("week", date(2027, 1, 5), None)
    assert found["start"] is None and found["end"] is None


def test_cb5_the_decisions_read_takes_as_of(client, auth):
    build(client, ["OOOOOOO"])
    body = client.get("/fleet/decisions", params={"as_of": "2026-12-05"}, headers=auth)
    assert body.status_code == 200 and body.json()["period"] == "week"


def test_cb6_a_december_file_read_on_new_years_day_says_how_many_days_have_no_data():
    found = periods.resolve("last_month", date(2027, 1, 1), date(2026, 12, 28))
    assert found["days_after_data"] == 3
    assert periods.caveat(found) == (
        "The period runs to 2026-12-31 but the data runs through 2026-12-28; 3 days have no data."
    )


def test_cb6_the_summary_carries_the_rule_the_reference_and_the_caveat(client, auth):
    build(client, ["OOOOOOO"])
    body = summary(client, auth, period="last_month", as_of="2026-12-05")
    assert body["start"] == "2026-11-01" and body["end"] == "2026-11-30"
    assert body["period_rule"] == "the calendar month before 2026-12-05"
    assert body["period_reference"] == "2026-12-05" and body["as_of"] == "2026-12-05"
    assert body["days_after_data"] == 23
    assert body["period_caveat"].endswith("23 days have no data.")
    assert all(body["period_caveat"] in c["caveat_lines"] for c in body["cars"])


def test_cb7_the_csv_rows_carry_the_same_rule_as_the_payload(client, auth):
    build(client, ["OOOOOOO"])
    body = summary(client, auth, period="last_month", as_of="2026-12-05")
    rows = fetch_csv(client, auth, period="last_month", as_of="2026-12-05")
    assert rows and {r["period_rule"] for r in rows} == {body["period_rule"]}
    total = [r for r in rows if r["row_kind"] == "total"][0]
    assert body["period_caveat"] in total["caveats"]


def test_cb8_an_as_of_in_the_future_is_refused_in_words(client, auth):
    build(client, ["OOOOOOO"])
    for path in ("/fleet/summary", "/fleet/summary.csv", "/fleet/decisions"):
        response = client.get(path, params={"as_of": "2999-01-01"}, headers=auth)
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert detail["sentence"].startswith("as_of cannot be in the future") and detail["nothing_changed"] is True


def test_cb9_a_car_retired_before_the_start_is_unchanged(client, auth):
    ids = build(client, ["OOOOOOOOOOOOOOOOOOOO", "OOOOOOOOOOOOOOOOOOOO"])
    assert retire(client, auth, ids[0], "2026-11-03").status_code == 200
    body = summary(client, auth, start="2026-11-05", end="2026-11-20")
    assert [c["vehicle_id"] for c in body["cars"]] == [ids[1]]
    assert body["totals"]["cars"] == 1 and body["totals"]["retired_in_period"] == 0
    assert all(c["retired_text"] is None for c in body["cars"])


def fills(session, owner, car):
    add_event(session, owner, car, datetime(2026, 11, 5, 9), 30, odo=1400)
    add_event(session, owner, car, datetime(2026, 11, 15, 9), 25, odo=2400)


def test_cc1_a_car_retired_on_the_tenth_is_listed_with_live_days_and_fills_to_its_date(client, auth):
    ids = build(client, [("OOOOOOOOOOOOOOOOOOOO", fills), "OOOOOOOOOOOOOOOOOOOO"])
    assert retire(client, auth, ids[0], "2026-11-10").status_code == 200
    body = summary(client, auth, start="2026-11-01", end="2026-11-20")
    car = {c["vehicle_id"]: c for c in body["cars"]}[ids[0]]
    assert car["live_days"] == 10 and car["days"]["no_row"] == 10 - car["days"]["with_rows"]
    assert car["retired_text"] == "retired on 2026-11-10; figures to 2026-11-10" and car["retired_on"] == "2026-11-10"
    assert sum(r["quantity"] for r in car["recorded"]) == 30


def test_cc2_the_totals_count_the_retired_car_and_name_it(client, auth):
    ids = build(client, ["OOOOOOOOOOOOOOOOOOOO", "OOOOOOOOOOOOOOOOOOOO"])
    assert retire(client, auth, ids[0], "2026-11-10").status_code == 200
    body = summary(client, auth, start="2026-11-01", end="2026-11-20")
    registration = {c["vehicle_id"]: c["registration"] for c in body["cars"]}[ids[0]]
    assert body["totals"]["retired_in_period"] == 1 and body["totals"]["cars"] == 2
    assert body["totals"]["text"] == f"2 cars; 1 retired in the period: {registration}"
    rows = fetch_csv(client, auth, start="2026-11-01", end="2026-11-20")
    total = [r for r in rows if r["row_kind"] == "total"][0]
    assert total["retired_in_period"] == "1" and total["retired_text"] == body["totals"]["text"]
    cars = {r["registration"]: r for r in rows if r["row_kind"] == "car"}
    assert cars[registration]["retired_text"] == "retired on 2026-11-10; figures to 2026-11-10"


def test_cc3_the_totals_are_the_sums_of_the_printed_rows(client, auth):
    ids = build(client, [("OOOOOOOOOOOOOOOOOOOO", fills), ("OOOOOOOOOOOOOOOOOOOO", fills)])
    assert retire(client, auth, ids[0], "2026-11-10").status_code == 200
    body = summary(client, auth, start="2026-11-01", end="2026-11-20")
    rows = fetch_csv(client, auth, start="2026-11-01", end="2026-11-20")
    cars = [r for r in rows if r["row_kind"] == "car"]
    total = [r for r in rows if r["row_kind"] == "total"][0]
    for column in ("gps_km", "odometer_km"):
        assert abs(sum(float(r[column]) for r in cars) - float(total[column])) < 0.15 * len(cars)
    by_key = {}
    for e in (e for c in body["cars"] for e in c["recorded"]):
        by_key[(e["unit"], e["measure_point"])] = by_key.get((e["unit"], e["measure_point"]), 0) + e["quantity"]
    for e in body["totals"]["recorded"]:
        assert e["quantity"] == by_key[(e["unit"], e["measure_point"])]
    energy = {}
    for e in (e for c in body["cars"] for e in c["energy"]):
        if e["used_qty"] is not None:
            energy[(e["unit"], e["measure_point"])] = energy.get((e["unit"], e["measure_point"]), 0) + e["used_qty"]
    for e in body["totals"]["energy"]:
        if e["used_qty"] is not None:
            assert abs(e["used_qty"] - energy[(e["unit"], e["measure_point"])]) < 1e-9


def test_cc4_a_car_retired_on_the_last_day_has_live_days_equal_to_the_period(client, auth):
    ids = build(client, ["OOOOOOOOOOOOOOOOOOOO"])
    assert retire(client, auth, ids[0], "2026-11-20").status_code == 200
    car = summary(client, auth, start="2026-11-01", end="2026-11-20")["cars"][0]
    assert car["live_days"] == 20 and car["retired_text"] == "retired on 2026-11-20; figures to 2026-11-20"


def test_cc5_a_car_retired_on_the_first_day_with_rows_that_day_is_listed(client, auth):
    ids = build(client, ["OOOOOOOOOOOOOOOOOOOO"])
    assert retire(client, auth, ids[0], "2026-11-05").status_code == 200
    body = summary(client, auth, start="2026-11-05", end="2026-11-20")
    assert [c["vehicle_id"] for c in body["cars"]] == [ids[0]]
    assert body["cars"][0]["live_days"] == 1 and body["totals"]["retired_in_period"] == 1


def test_cc6_a_fill_after_the_retirement_is_in_neither_the_row_nor_the_total(client, auth):
    ids = build(client, [("OOOOOOOOOOOOOOOOOOOO", fills)])
    assert retire(client, auth, ids[0], "2026-11-10").status_code == 200
    body = summary(client, auth, start="2026-11-01", end="2026-11-20")
    assert [e["quantity"] for e in body["cars"][0]["recorded"]] == [30]
    assert [e["quantity"] for e in body["totals"]["recorded"]] == [30]


def test_cc7_reads_never_write_and_another_owners_cars_never_appear(client, auth):
    ids = build(client, ["OOOOOOOOOOOOOOOOOOOO"])
    assert retire(client, auth, ids[0], "2026-11-10").status_code == 200
    other = make_owner(client, "B Cabs", "token-b")
    before = row_counts(client)
    mine = summary(client, auth, start="2026-11-01", end="2026-11-20")
    theirs = summary(client, other, start="2026-11-01", end="2026-11-20")
    fetch_csv(client, auth, start="2026-11-01", end="2026-11-20")
    assert row_counts(client) == before
    assert theirs["cars"] == [] and theirs["totals"]["retired_in_period"] == 0 and mine["totals"]["cars"] == 1
