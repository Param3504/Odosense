import csv
import io
import json
import re
from pathlib import Path

import pytest
from sqlalchemy import event, func, select

from app.models import DecisionLog, EnergyWindow, Vehicle
from app.engine.figures import add_twins
from app.services import export
from test_report import build, report
from test_summary import summary, two_fills
from test_trips import fast
from test_upload import auth, make_owner

SOURCE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "Summary.tsx"


def fetch(client, auth, **params):
    response = client.get("/fleet/summary.csv", params=params, headers=auth)
    assert response.status_code == 200, response.text
    return response


def parse(response):
    text = response.content.decode("utf-8")
    assert text.startswith("\ufeff")
    return list(csv.DictReader(io.StringIO(text[1:])))


def column_by_prefix(row, prefix):
    return next(v for k, v in row.items() if k.startswith(prefix))


def fleet(client):
    ids = build(
        client,
        [
            ("OOOOO", fast(km=412)),
            ("OOOOOO", two_fills(second=5, qty=22.0)),
            "OOO",
        ],
    )
    with client.session_factory() as s:
        window = s.scalars(select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None))).one()
        window.expected_qty = None
        window.gap_qty = None
        s.commit()
    return ids


def same(cell, value):
    if value is None:
        return cell == "not judged"
    return float(cell) == pytest.approx(float(value), abs=1e-9)


def hand_summary():
    def entry(kind, unit, used, expected, gap):
        return {
            "energy_type": kind,
            "unit": unit,
            "measure_point": None,
            "used_qty": used,
            "expected_qty": expected,
            "gap_qty": gap,
            "gap_unconfirmed_qty": 0.0,
            "not_judged_qty": 0.0,
        }

    return add_twins({
        "figures_note": "Figures are rounded for display; flags and totals use the unrounded figures.",
        "start": "2026-11-01",
        "end": "2026-11-07",
        "as_of": "2026-11-08",
        "data_through": "2026-11-07",
        "period_rule": "the range you chose",
        "period_caveat": None,
        "freshness": {"message": None},
        "report_lag": {"message": None},
        "upload_refused": {"items": [], "text": ""},
        "value_not_estimated": {"cars": [], "text": ""},
        "cars": [],
        "totals": {
            "cars": 0,
            "retired_in_period": 0,
            "text": "0 cars; 0 retired in the period",
            "compared_days": 0,
            "gps_km": None,
            "odometer_km": None,
            "unexplained_km": None,
            "gps_exceeds_odometer_km": None,
            "split": {
                "on_gap_days": {"days": 0, "km": 0},
                "within_tolerance": {"days": 0, "km": 0},
                "learning": {"days": 0, "km": 0},
            },
            "not_compared": {"days": 0, "gps_km": 0, "reasons": []},
            "energy": [entry("petrol", "litre", 5.0, 4.0, 1.0), entry("cng", "kg", 3.0, 3.22, -0.22)],
            "recorded": [],
        },
    })


def test_am1_every_figure_cell_equals_the_json_and_a_null_is_the_text_not_judged(client, auth):
    fleet(client)
    body = summary(client, auth)
    rows = parse(fetch(client, auth))
    cars = {r["registration"]: r for r in rows if r["row_kind"] == "car"}
    assert set(cars) == {c["registration"] for c in body["cars"]}
    for car in body["cars"]:
        row = cars[car["registration"]]
        d = car["distance"]
        assert int(row["compared_days"]) == d["compared_days"]
        for column, value in (
            ("gps_km", d["gps_km"]),
            ("odometer_km", d["odometer_km"]),
            ("unexplained_km", d["unexplained_km"]),
            ("gps_exceeds_odometer_km", d["gps_exceeds_odometer_km"]),
        ):
            assert same(row[column], value), (column, row[column], value)
        assert int(row["days_with_rows"]) == car["days"]["with_rows"]
        assert int(column_by_prefix(row, "days_judged")) == car["days"]["judged"]
        assert int(row["days_not_judged"]) == car["days"]["not_judged"]
        assert same(row["on_gap_days_km"], d["split"]["on_gap_days"]["km"])
        assert same(row["within_tolerance_km"], d["split"]["within_tolerance"]["km"])
        assert same(row["not_compared_gps_km"], d["not_compared"]["gps_km"])
        assert int(row["not_compared_days"]) == d["not_compared"]["days"]
        assert int(row["decisions"]) == car["decisions"]["count"]
        energy_rows = {
            (r["energy_type"], r["unit"], r["measure_point"]): r
            for r in rows
            if r["row_kind"] == "energy" and r["registration"] == car["registration"]
        }
        for e in car["energy"]:
            row = energy_rows[(e["energy_type"], e["unit"], e["measure_point"] or "")]
            for column in ("used_qty", "expected_qty", "gap_qty", "gap_unconfirmed_qty", "not_judged_qty"):
                assert same(row[column], e[column]), (column, row[column], e[column])
        for r in car["recorded"]:
            row = energy_rows[(r["energy_type"], r["unit"], r["measure_point"] or "")]
            assert float(row["recorded_qty"]) == r["quantity"]
            assert float(row["recorded_held_qty"]) == r["held_quantity"]
            assert row["recorded_value"] == "not priced" and row["currency"] == ""
    unjudged = [r for r in rows if r["row_kind"] == "energy" and r["used_qty"] == "not judged"]
    assert unjudged and all(r["expected_qty"] == "not judged" and r["gap_qty"] == "not judged" for r in unjudged)
    assert all(cell != "" for r in rows if r["row_kind"] == "car" for cell in (r["gps_km"], r["unexplained_km"]))
    totals = [r for r in rows if r["row_kind"] == "total"]
    assert len(totals) == 1 and same(totals[0]["gps_km"], body["totals"]["gps_km"])


def test_am2_every_caveat_line_is_in_the_caveats_cell_and_the_page_shows_those_lines(client, auth):
    fleet(client)
    body = summary(client, auth)
    cars = {r["registration"]: r for r in parse(fetch(client, auth)) if r["row_kind"] == "car"}
    assert any(c["caveat_lines"] for c in body["cars"])
    for car in body["cars"]:
        cell = cars[car["registration"]]["caveats"]
        assert cell == " | ".join(car["caveat_lines"])
        for line in car["caveat_lines"]:
            assert line in cell
    page = SOURCE.read_text()
    assert "caveat_lines" in page
    for composed in ("were not judged for distance", "includes empty running", "fills held", "confirmed ratio covers", "on watch:"):
        assert composed not in page


def test_am3_a_car_with_a_held_trip_says_so_and_a_learning_car_has_the_learning_text(client, auth):
    ids = fleet(client)
    rows = {r["registration"]: r for r in parse(fetch(client, auth)) if r["row_kind"] == "car"}
    held = rows["KA01AA0001"]
    assert held["not_fully_checked"] == "yes" and "not fully checked" in held["caveats"]
    assert "of 28 used days. Nothing is held back" in held["caveats"]
    assert "not fully checked" not in rows["KA01AA0003"]["caveats"]
    assert "of 28 used days. Nothing is held back" in rows["KA01AA0003"]["caveats"]


def test_am4_the_period_as_of_data_through_freshness_and_lag_are_on_every_row(client, auth):
    fleet(client)
    body = summary(client, auth)
    rows = parse(fetch(client, auth))
    assert rows
    for row in rows:
        assert row["period_start"] == body["start"] and row["period_end"] == body["end"]
        assert row["as_of"] == body["as_of"] and row["data_through"] == body["data_through"]
        assert row["freshness"] == body["freshness"]["message"] and "Nothing has been checked since" in row["freshness"]
        assert row["report_lag"] == (body["report_lag"]["message"] or "none")
    first = list(csv.reader(io.StringIO(fetch(client, auth).content.decode("utf-8")[1:])))[0]
    assert first[first.index("as_of") - 2:first.index("as_of")] == ["period_end", "period_rule"] and first.index("freshness") < first.index("days_with_rows")


def test_am5_energy_is_one_row_per_key_and_never_added_across_units(client, auth):
    fleet(client)
    body = summary(client, auth)
    rows = parse(fetch(client, auth))
    total_energy = [r for r in rows if r["row_kind"] == "total_energy"]
    assert len(total_energy) == len({(e["energy_type"], e["unit"], e["measure_point"]) for e in body["totals"]["energy"]})
    assert all(r["unit"] in ("litre", "kg", "kWh") for r in rows if r["row_kind"] in ("energy", "total_energy"))
    for row in rows:
        if row["row_kind"] in ("car", "total"):
            assert row["unit"] == "" and row["used_qty"] == ""
        else:
            assert row["gps_km"] == "" and row["compared_days"] == ""
    assert export.COLUMNS[0] == "row_kind" and len(export.COLUMNS) == len(set(export.COLUMNS))
    out = export.summary_to_rows(hand_summary())
    assert [(r["row_kind"], r.get("unit", "")) for r in out] == [("total", ""), ("total_energy", "kg"), ("total_energy", "litre")]
    assert out[0]["gps_km"] == "not judged"


def test_am6_a_text_cell_starting_with_a_formula_character_is_escaped(client, auth):
    ids = fleet(client)
    with client.session_factory() as s:
        s.get(Vehicle, ids[2]).registration = "=SUM(A1)"
        s.get(Vehicle, ids[1]).registration = "-1+1"
        s.commit()
    rows = parse(fetch(client, auth))
    names = {r["registration"] for r in rows}
    assert "'=SUM(A1)" in names and "'-1+1" in names
    assert "=SUM(A1)" not in names
    assert all(not r["gps_km"].startswith("'") for r in rows)


def test_am6_a_negative_number_is_a_number_and_is_not_escaped():
    text = export.to_csv(hand_summary()).decode("utf-8")
    rows = list(csv.DictReader(io.StringIO(text[1:])))
    assert [r["gap_qty"] for r in rows if r["row_kind"] == "total_energy"] == ["-0.22", "1.00"]


def test_am7_owners_are_separate_a_read_writes_nothing_and_the_name_has_no_registration(client, auth):
    fleet(client)
    other = make_owner(client, "B Cabs", "token-b")
    assert [r["row_kind"] for r in parse(fetch(client, other))] == ["total"]
    with client.session_factory() as s:
        before = s.scalar(select(func.count()).select_from(DecisionLog))
        tables = [s.scalar(select(func.count()).select_from(t)) for t in (EnergyWindow, Vehicle)]
    response = fetch(client, auth)
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(DecisionLog)) == before
        assert [s.scalar(select(func.count()).select_from(t)) for t in (EnergyWindow, Vehicle)] == tables
    body = summary(client, auth)
    disposition = response.headers["content-disposition"]
    assert disposition == f'attachment; filename="odosense-summary-{body["start"]}-{body["end"]}.csv"'
    assert "KA01" not in disposition and response.headers["content-type"].startswith("text/csv; charset=utf-8")
    assert "driver" not in response.content.decode("utf-8").lower()
    assert client.get("/fleet/summary.csv").status_code == 401


def test_am8_last_month_gives_the_same_period_as_the_json(client, auth):
    fleet(client)
    body = summary(client, auth, period="last_month")
    rows = parse(fetch(client, auth, period="last_month"))
    assert rows and {r["period_start"] for r in rows} == {body["start"]} and {r["period_end"] for r in rows} == {body["end"]}
    assert client.get("/fleet/summary.csv", params={"period": "last_month", "start": "2026-11-01"}, headers=auth).status_code == 422


def test_am9_the_file_makes_the_same_queries_as_the_summary_and_builds_it_once(client, auth, monkeypatch):
    fleet(client)
    engine = client.session_factory.kw["bind"]
    seen = []
    event.listen(engine, "before_cursor_execute", lambda *args: seen.append(args[2]))
    summary(client, auth)
    json_queries = len(seen)
    seen.clear()
    fetch(client, auth)
    assert len(seen) == json_queries
    from app.routers import summary as module

    calls = []
    real = module.build_summary
    monkeypatch.setattr(module, "build_summary", lambda *a, **k: calls.append(1) or real(*a, **k))
    fetch(client, auth)
    assert len(calls) == 1


def test_am_the_summary_carries_as_of_and_data_through_and_an_empty_owner_still_downloads(client, auth):
    empty = parse(fetch(client, auth))
    assert [r["row_kind"] for r in empty] == ["total"]
    body = summary(client, auth)
    assert "as_of" in body and body["data_through"] is None
    fleet(client)
    body = summary(client, auth)
    assert body["as_of"] and re.match(r"\d{4}-\d{2}-\d{2}", body["data_through"])
    assert all("caveat_lines" in c for c in body["cars"])
