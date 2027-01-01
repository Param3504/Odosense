import csv
import io
from datetime import date

from app.config import Settings
from app.engine.explain import flag_text, mixed_label, qty
from app.engine.figures import NOT_JUDGED, add_twins, against, shown, total_shown
from app.engine.flagging import build_energy_flags
from test_conflicts import ODO
from test_fleet import gw
from test_summary import summary
from test_upload import add_vehicles, auth, post


def mixed_scene(client, auth):
    add_vehicles(client, auth, rows=("TN09CC0909,Nexon,ev,6,km/kWh",))
    post(client, auth, "odometer", ODO + "".join(f"TN09CC0909,2026-11-{d:02d}T20:00:00,{1000 + 100 * d}\n" for d in range(1, 21)))
    text = "registration,occurred_at,event_type,quantity,unit,is_full,odometer_km,measure_point\n" + (
        "TN09CC0909,2026-11-05T13:00:00,charge,30,kWh,true,1500,wall\n"
        "TN09CC0909,2026-11-08T13:00:00,charge,30,kWh,false,,wall\n"
        "TN09CC0909,2026-11-09T13:00:00,charge,20,kWh,true,1900,battery\n"
    )
    assert post(client, auth, "energy", text).status_code == 200
    return summary(client, auth, start="2026-11-01", end="2026-11-20")


def csv_rows(client, auth):
    response = client.get("/fleet/summary.csv", params={"start": "2026-11-01", "end": "2026-11-20"}, headers=auth)
    assert response.status_code == 200
    return list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))


def energy_episode(gap, expected=100.0, settings=None):
    windows = [gw(1, 3, gap=gap, expected_qty=expected), gw(2, 5, gap=gap, expected_qty=expected)]
    found = build_energy_flags(windows, [], settings or Settings(), date(2026, 11, 30))
    return next(e for e in found if e["kind"] == "energy_gap")


def test_bv1_the_mixed_window_shows_the_same_text_on_the_page_in_the_text_and_in_the_csv(client, auth):
    body = mixed_scene(client, auth)
    car = body["cars"][0]
    window = next(w for w in car["windows"] if w["parts"])
    assert window["used_qty"] != 46.79 and window["used_qty_shown"] == "46.79"
    assert window["label"].startswith("wall and battery energy in one window: 30.00 kWh at the wall, 20.00 kWh at the battery;")
    assert "(3.21 kWh)" in window["label"] and "12.0 percent loss" in window["label"]
    mixed = next(e for e in car["energy"] if e["measure_point"] == "mixed")
    row = next(r for r in csv_rows(client, auth) if r["row_kind"] == "energy" and r["measure_point"] == "mixed")
    assert row["used_qty"] == mixed["used_qty_shown"] == window["used_qty_shown"]
    assert mixed_label({"wall_qty": 30, "unspecified_qty": 0, "battery_qty": 20, "loss_share": 0.12, "loss_qty": 3.2142857}) == window["label"]
    assert shown(33.39285714285714, "kWh") == "33.39"
    assert qty(33.39285714285714, "kWh") == "33.39"


def test_bv2_places_are_fixed_per_unit_with_trailing_zeros_kept():
    assert shown(42, "litre") == "42.00" and shown(42.5, "litre") == "42.50"
    assert shown(12.345, "km") == "12.3" and shown(20, "km") == "20.0"
    assert shown(3, "kg") == "3.00" and shown(0.1234, "multiple") == "0.1"
    assert shown(12.5, "percent") == "12.5" and shown(540, "currency") == "540.00"
    assert shown(-0.001, "kWh") == "0.00"


def test_bv3_a_gap_just_over_the_limit_is_flagged_and_says_so():
    episode = energy_episode(15.004)
    assert episode["facts"]["lowest_gap_pct"] > episode["facts"]["tol_pct"] == 15.0
    text = flag_text("energy_gap", episode["facts"])
    assert "15.0 percent, just over the 15.0 percent limit" in text
    assert "15.0 against 15.0" not in text and "15 against 15" not in text
    far = flag_text("energy_gap", energy_episode(30.0)["facts"])
    assert "30.0 percent, over the 15.0 percent limit" in far and "just over" not in far


def test_bv4_a_gap_exactly_at_the_limit_says_at():
    assert against(15.0, 15.0, "percent") == "15.0 percent, at the 15.0 percent limit"
    assert against(14.996, 15.0, "percent") == "15.0 percent, just under the 15.0 percent limit"
    assert against(1.5, 2.0, "litre") == "1.50 litre, under the 2.00 litre limit"


def test_bv5_a_total_is_rounded_from_the_unrounded_sum():
    third = 1 / 3
    assert [shown(third, "kWh")] * 3 == ["0.33"] * 3
    assert total_shown([third, third, third], "kWh") == "1.00"
    assert total_shown([third, None], "kWh") == NOT_JUDGED


def test_bv6_none_is_not_judged_never_zero(client, auth):
    assert shown(None, "km") == NOT_JUDGED and shown(None, "kWh") == NOT_JUDGED
    row = add_twins({"unit": "litre", "used_qty": None, "gps_km": None, "gap_pct": None})
    assert row["used_qty_shown"] == row["gps_km_shown"] == row["gap_pct_shown"] == NOT_JUDGED
    assert shown(0, "km") == "0.0"


def test_bv7_a_csv_figure_column_equals_the_screen_text(client, auth):
    body = mixed_scene(client, auth)
    car = body["cars"][0]
    rows = csv_rows(client, auth)
    car_row = next(r for r in rows if r["row_kind"] == "car")
    assert car_row["gps_km"] == car["distance"]["gps_km_shown"]
    assert car_row["odometer_km"] == car["distance"]["odometer_km_shown"]
    assert car_row["unexplained_km"] == car["distance"]["unexplained_km_shown"]
    battery = next(e for e in car["recorded"] if e["measure_point"] == "battery")
    row = next(r for r in rows if r["row_kind"] == "energy" and r["measure_point"] == "battery")
    assert row["recorded_qty"] == battery["quantity_shown"] == "20.00"
    assert next(r for r in rows if r["row_kind"] == "total")["caveats"] == body["figures_note"]
    assert body["figures_note"] == "Figures are rounded for display; flags and totals use the unrounded figures."


def test_bv8_storage_and_judging_read_unrounded_figures():
    from app.engine.figures import places_of

    assert places_of("kWh") == 2
    episode = energy_episode(15.004)
    assert episode["facts"]["gap_qty"] == 30.01 and episode["unexplained_energy"] == 30.01
    assert episode["facts"]["used_qty"] == 40.0 and abs(episode["facts"]["lowest_gap_pct"] - 15.004) < 1e-9


def test_bz_fig1_exact_prints_what_was_typed_without_scientific_notation():
    from app.engine.figures import exact

    assert exact(150001.25) == "150001.25" and exact(1100.0) == "1100" and exact(1100) == "1100"
    assert exact(0.0000001) == "0.0000001" and exact(12.345) == "12.345" and exact(-0.5) == "-0.5"


def test_bz_fig2_speed_is_shown_in_whole_km_per_hour_with_just_over():
    assert against(200.4, 200, "kmh") == "200 km per hour, just over the 200 km per hour limit"
    assert against(260.0, 200, "kmh") == "260 km per hour, over the 200 km per hour limit"
    assert shown(63.4, "kmh") == "63"


def test_bz_fig3_a_trip_speed_is_stored_unrounded_and_the_threshold_reads_it():
    from types import SimpleNamespace
    from datetime import datetime

    from dataclasses import replace

    from app.engine.trips import check_trips

    trip = SimpleNamespace(
        id=1, source="x", distance_km=200.04, started_at=datetime(2026, 11, 2, 8), ended_at=datetime(2026, 11, 2, 9)
    )
    used, results = check_trips([trip], replace(Settings(), trip_max_speed_kmh=200))
    assert len(results) == 1 and results[0]["speed_kmh"] == 200.04
    slow = SimpleNamespace(
        id=2, source="x", distance_km=200.0, started_at=datetime(2026, 11, 2, 8), ended_at=datetime(2026, 11, 2, 9)
    )
    assert check_trips([slow], replace(Settings(), trip_max_speed_kmh=200))[1] == []


def test_bz_fig4_an_undecided_trip_text_says_just_over_and_the_payload_carries_the_twin(client, auth):
    from test_trips import build, fast, report as trips_report

    build(client, [("OOOOO", fast())])
    row = trips_report(client, auth)["checks"]["implausible_trips"][0]
    assert row["speed_kmh_shown"] == shown(row["speed_kmh"], "kmh")
    assert f"{row['speed_kmh_shown']} km per hour, " in row["text"] and "km per hour limit" in row["text"]
