from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import func, select

from app.config import Settings
from app.engine.explain import LOW_CAUSES, low_window_text
from app.engine.flagging import _gap_units
from app.models import (
    DailyReconciliation,
    DecisionLog,
    EnergyNotice,
    EnergyWindow,
    Flag,
)
from app.notes import NOTE_REGISTER
from test_energy import add_event, at, car, closed, ev, reading, run, sequence
from test_report import build, report
from test_summary import summary
from test_upload import auth, make_owner


def low_window(client, auth, fills=(1, 1, 1)):
    def setup(session, owner, vehicle):
        add_event(session, owner, vehicle, datetime(2026, 11, 1, 13), 30, odo=1100)
        for i, qty in enumerate(fills):
            add_event(session, owner, vehicle, datetime(2026, 11, 2 + i, 13), qty, odo=1200 + 100 * i)

    return build(client, [("OOOOO", setup)])[0]


def test_1_a_window_using_under_three_quarters_of_the_expected_energy_is_low_with_its_words():
    window = sequence([5])[0]
    assert window["state"] == "low" and window["reason"] == "less_energy_than_expected"
    assert window["gap_qty"] == -5 and window["gap_pct"] == -0.5
    text = low_window_text("litre", 5, 10, 200, "2026-11-01", "2026-11-03", -0.5)
    assert text.startswith("Used 5.00 litre against 10.00 litre expected over 200.0 km between 2026-11-01 and 2026-11-03, 50.0 percent less.")
    assert "not a gap" in text and "not counted toward a flag" in text and LOW_CAUSES in text
    assert "not used for this car's own efficiency" in text


def test_2_forty_two_against_fifty_litre_is_ok_and_thirty_is_low():
    assert sequence([42], distance=1000)[0]["state"] == "ok"
    assert sequence([38], distance=1000)[0]["state"] == "ok"
    assert sequence([37.5], distance=1000)[0]["state"] == "ok"
    window = sequence([30], distance=1000)[0]
    assert window["expected_qty"] == 50 and window["state"] == "low"
    assert sequence([37], distance=1000)[0]["state"] == "low"


def test_3_a_shortfall_under_the_minimum_is_ok():
    window = sequence([4.4], distance=120)[0]
    assert window["gap_pct"] < -0.25 and abs(window["gap_qty"]) < 2
    assert window["state"] == "ok"
    assert sequence([3.9], distance=120)[0]["state"] == "low"


def test_4_a_shortfall_within_the_boundary_uncertainty_is_ok():
    readings = [reading(at(1), 1000), reading(at(3), 1100), reading(at(5), 1200)]
    fills = [ev(1, at(2), 30), ev(2, at(4), 2.5)]
    windows, _, _ = run(fills, readings)
    window = windows[0]
    assert window["boundary_estimated"] is True and window["expected_qty"] == 5
    assert window["expected_uncertainty_qty"] == 5 and window["gap_pct"] == -0.5
    assert window["state"] == "ok"


def test_5_a_low_window_does_not_feed_the_cars_own_efficiency():
    windows = sequence([8, 8, 5, 8, 8, 8])
    assert [w["state"] for w in windows] == ["ok", "ok", "low", "ok", "ok", "ok"]
    assert windows[3]["efficiency_source"] == "model_baseline"
    assert windows[4]["efficiency_source"] == "own" and windows[4]["efficiency"] == 25
    assert windows[5]["efficiency"] == 25


def unit(id, state, day, gap):
    return SimpleNamespace(
        id=id,
        state=state,
        closed_at=datetime(2026, 11, day, 12),
        close_day=datetime(2026, 11, day).date(),
        no_distance=False,
        netted_with_id=None,
        net_gap_qty=None,
        net_state=None,
        gap_qty=gap,
    )


def test_6_a_low_window_neither_counts_nor_breaks_a_run_of_gaps():
    units = _gap_units([unit(1, "gap", 2, 5), unit(2, "low", 4, -5), unit(3, "gap", 6, 5)])
    assert [u["state"] for u in units] == ["gap", "gap"]
    assert [u["day"].day for u in units] == [2, 6]
    assert _gap_units([unit(1, "low", 2, -5)]) == []


def test_7_the_notice_needs_two_low_windows_in_a_row_and_a_later_ok_clears_it():
    _, _, notices = run(_triple_events([5, 10, 5]))
    assert [n for n in notices if n["kind"] == "energy_low"] == []
    _, _, notices = run(_triple_events([5, 5]))
    found = [n for n in notices if n["kind"] == "energy_low"]
    assert len(found) == 1
    assert found[0]["window_indexes"] == [0, 1] and found[0]["unit"] == "litre"
    assert found[0]["net_gap_qty"] == -10 and found[0]["code"] == "two_low_windows"
    _, _, notices = run(_triple_events([5, 5, 10]))
    assert [n for n in notices if n["kind"] == "energy_low"] == []
    _, _, notices = run(_triple_events([5, 5, 5]))
    assert [n["window_indexes"] for n in notices if n["kind"] == "energy_low"] == [[1, 2]]


def _triple_events(used_list):
    events = [ev(1, at(1), 30, odo=1000)]
    for i, used in enumerate(used_list):
        events.append(ev(i + 2, at(3 + 2 * i), used, odo=1200 + 200 * i))
    return events


def test_8_a_low_window_next_to_a_gap_nets_as_before():
    windows, _, notices = run(_triple_events([5, 15]))
    first, second = closed(windows)
    assert first["state"] == "netted" and second["state"] == "netted"
    assert first["net_gap_qty"] == 0 and first["net_state"] == "ok"
    assert [n["kind"] for n in notices] == ["fullfill_flag_suspect"]


def test_9_units_are_never_summed_and_a_mixed_window_is_never_low():
    kwh, _, notices = run(
        [
            ev(1, at(1), 10, etype="ev", unit="kWh", odo=1000),
            ev(2, at(3), 30, etype="ev", unit="kWh", odo=1600),
            ev(3, at(5), 30, etype="ev", unit="kWh", odo=2200),
        ],
        vehicle=car("ev", 6, "km/kWh"),
    )
    assert [w["state"] for w in closed(kwh)] == ["low", "low"]
    assert [(n["unit"], n["net_gap_qty"]) for n in notices if n["kind"] == "energy_low"] == [("kWh", closed(kwh)[0]["gap_qty"] + closed(kwh)[1]["gap_qty"])]
    mixed, _, _ = run(
        [
            ev(1, at(1), 10, etype="ev", unit="kWh", odo=1000),
            ev(2, at(2), 15, full=False, etype="ev", unit="kWh", mp="wall"),
            ev(3, at(3), 15, full=True, etype="ev", unit="kWh", mp="battery", odo=1600),
        ],
        vehicle=car("ev", 6, "km/kWh"),
    )
    assert mixed[0]["measure_point"] == "mixed" and mixed[0]["state"] != "low"


def test_10_the_setting_has_a_range_and_raising_it_needs_a_note(client, auth):
    for value in (0.09, 0.61):
        response = client.put("/settings", json={"energy_low_pct": value, "note": "checked"}, headers=auth)
        assert response.status_code == 422
        assert response.json()["errors"][0]["message"] == f"energy_low_pct must be a number from 0.1 to 0.6, got {value}"
    assert Settings().energy_low_pct == 0.25
    refused = client.put("/settings", json={"energy_low_pct": 0.4}, headers=auth)
    assert refused.status_code == 422 and "note is required" in refused.json()["errors"][0]["message"]
    ok = client.put("/settings", json={"energy_low_pct": 0.4, "note": "our cars run lean"}, headers=auth)
    assert ok.status_code == 200
    with client.session_factory() as s:
        entry = s.scalars(select(DecisionLog).where(DecisionLog.item_kind == "setting")).one()
        assert entry.effect["key"] == "energy_low_pct" and entry.effect["loosens"] is True
    tighter = client.put("/settings", json={"energy_low_pct": 0.2}, headers=auth)
    assert tighter.status_code == 200


def test_11_the_page_shows_low_windows_and_the_notice_with_unit_totals_and_no_money(client, auth):
    car_id = low_window(client, auth)
    with client.session_factory() as s:
        states = [w.state for w in s.scalars(select(EnergyWindow).order_by(EnergyWindow.id))]
        assert [x for x in states if x != "pending"] == ["low", "low", "low"]
        notice = s.scalars(select(EnergyNotice)).one()
        assert notice.kind == "energy_low" and notice.unit == "litre" and notice.net_gap_qty < 0
        assert s.scalar(select(func.count()).select_from(Flag)) == 0
    body = report(client, auth)
    checks = body["checks"]["energy_low"]
    assert len(checks) == 1 and checks[0]["vehicle_id"] == car_id and checks[0]["unit"] == "litre"
    assert checks[0]["shortfall_qty_shown"] and "two windows in a row" in checks[0]["text"]
    assert "not counted toward a flag" in checks[0]["text"] or "not a gap" in checks[0]["text"]
    assert body["headline"]["cars_energy_low"]["count"] == 1
    assert body["headline"]["cars_energy_low"]["period_text"] == "all dates, as of now"
    assert {e["kind"] for e in NOTE_REGISTER if e["checks_key"] == "energy_low"} == {"energy_low", "fill_other_car"}
    page = summary(client, auth, start="2026-11-01", end="2026-11-05")
    entry = next(c for c in page["cars"] if c["vehicle_id"] == car_id)["energy"][0]
    assert entry["unit"] == "litre" and entry["windows_judged"] == 3 and entry["windows_not_judged"] == 0
    assert entry["used_qty"] == 3 and entry["gap_qty"] < 0
    assert all("estimated_value" not in w for c in page["cars"] for w in c["windows"])
    assert all(w["text"] for c in page["cars"] for w in c["windows"] if w["state"] == "low")
    vehicle = client.get(f"/vehicles/{car_id}/days", headers=auth)
    assert vehicle.status_code == 200
    lows = [w for w in vehicle.json()["energy_windows"] if w["state"] == "low"]
    assert len(lows) == 3 and all(w["state_label"] == "less energy than expected" for w in lows)
    assert all("Possible causes, none of them assumed" in w["text"] for w in lows)
    assert [n["kind"] for n in vehicle.json()["energy_notices"]] == ["energy_low"]


def test_12_reads_write_nothing_and_another_owner_sees_nothing(client, auth):
    low_window(client, auth)
    other = make_owner(client, "B Cabs", "token-b")

    def counts():
        with client.session_factory() as s:
            return (
                s.scalar(select(func.count()).select_from(EnergyWindow)),
                s.scalar(select(func.count()).select_from(EnergyNotice)),
                s.scalar(select(func.count()).select_from(DecisionLog)),
                s.scalar(select(func.count()).select_from(DailyReconciliation)),
            )

    before = counts()
    first = report(client, auth)["checks"]["energy_low"]
    assert report(client, auth)["checks"]["energy_low"] == first
    assert counts() == before
    assert report(client, other)["checks"]["energy_low"] == []
    assert report(client, other)["headline"]["cars_energy_low"]["count"] == 0
