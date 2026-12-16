from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import select

from app.config import Settings
from app.engine.energy import _verdict, apply_overlay
from app.engine.explain import EV_LEVELS_MISSING
from app.engine.flagging import build_energy_flags
from app.models import EnergyEvent, EnergyWindow, GpsTrip, OdometerReading, Owner, TripSource, Vehicle
from app.services.rebuild import rebuild
from test_energy import at, car, d, ev, reading, run
from test_report import report
from test_upload import auth

OFF = replace(Settings(), window_min_km=0, window_max_round_share=1.0)


def evl(id, when, qty, level=None, odo=None, full=True, mp="wall"):
    event = ev(id, when, qty, full=full, etype="ev", unit="kWh", mp=mp, odo=odo)
    event.charge_level_pct = level
    return event


def ev_car(cap=60):
    return car("ev", 6, "km/kWh", cap=cap)


def test_l1_a_short_full_fill_does_not_close_a_window_and_is_joined():
    vehicle = car("cng", 13, "km/kg")
    events = [
        ev(1, at(1), 10, etype="cng", unit="kg", odo=1000),
        ev(2, at(2), 0.8, etype="cng", unit="kg", odo=1012),
        ev(3, at(4), 7.0, etype="cng", unit="kg", odo=1102),
    ]
    windows, results, _ = run(events, vehicle=vehicle)
    closed = [w for w in windows if w["closed_at"] is not None]
    assert len(closed) == 1
    window = closed[0]
    assert window["event_ids"] == [2, 3] and window["joined_windows"] == 1
    assert window["used_qty"] == 7.8 and window["distance_km"] == 102 and window["unit"] == "kg"
    assert window["state"] == "ok" and window["rounding_qty"] == 0.1
    assert window["distance_km"] / window["used_qty"] == 102 / 7.8
    assert [r["window_index"] for r in results] == [None, window["index"], window["index"]]
    off, _, _ = run(events, vehicle=vehicle, settings=OFF)
    closed_off = [w for w in off if w["closed_at"] is not None]
    assert len(closed_off) == 2 and all(w["joined_windows"] == 0 for w in closed_off)
    assert closed_off[0]["used_qty"] == 0.8 and closed_off[0]["distance_km"] == 12


def test_l2_a_gap_below_the_minimum_is_ok_and_a_rounding_sized_gap_is_uncertain():
    vehicle = car("cng", 10, "km/kg")
    events = [ev(1, at(1), 10, etype="cng", unit="kg", odo=1000), ev(2, at(2), 1.9, etype="cng", unit="kg", odo=1015)]
    windows, _, _ = run(events, vehicle=vehicle, settings=OFF)
    assert windows[0]["gap_qty"] == 0.4 and windows[0]["state"] == "ok"
    assert _verdict(1.55, 0.19, 0.6, 1.5, 1.0, False, None, Settings()) == ("uncertain", "within_rounding")
    assert _verdict(1.65, 0.2, 0.6, 1.5, 1.0, False, None, Settings()) == ("gap", None)
    assert _verdict(1.55, 0.19, 0.6, 1.5, 0.0, False, None, Settings()) == ("gap", None)
    assert _verdict(1.0, 0.19, 0.6, 1.5, 1.0, False, None, Settings()) == ("ok", None)
    assert _verdict(2.0, 0.19, 2.5, 1.5, 0.0, False, None, Settings()) == ("uncertain", "within_uncertainty")


def test_l2_a_window_with_twenty_events_carries_rounding_and_is_uncertain_within_rounding():
    vehicle = car("cng", 10, "km/kg")
    readings = [
        reading(at(1, 6), 1000),
        reading(at(1, 18), 1006),
        reading(at(2, 6), 1006),
        reading(at(2, 18), 1012),
        reading(at(3, 6), 1012),
        reading(at(3, 18), 1018),
    ]
    events = [ev(1, at(1, 12), 5, etype="cng", unit="kg")]
    for n in range(19):
        events.append(ev(n + 2, at(2, 0, 10 + n), 0.1, full=False, etype="cng", unit="kg"))
    events.append(ev(21, at(3, 12), 0.85, etype="cng", unit="kg"))
    windows, _, _ = run(events, readings=readings, vehicle=vehicle, settings=OFF)
    window = [w for w in windows if w["closed_at"] is not None][0]
    assert window["distance_km"] == 12 and window["uncertainty_km"] == 6
    assert window["expected_uncertainty_qty"] == 0.6 and window["used_qty"] == 2.75
    assert window["gap_qty"] == 1.55 and window["rounding_qty"] == 1.0 and window["unit"] == "kg"
    assert window["state"] == "uncertain" and window["reason"] == "within_rounding"


def test_l3_a_short_window_below_the_minimum_gap_is_joined_and_a_large_gap_is_judged():
    events = [
        ev(1, at(1), 30, odo=1000),
        ev(2, at(2), 1.4, odo=1012),
        ev(3, at(4), 5.0, odo=1100),
    ]
    windows, _, _ = run(events, vehicle=car("petrol", 18))
    closed = [w for w in windows if w["closed_at"] is not None]
    assert len(closed) == 1 and closed[0]["joined_windows"] == 1 and closed[0]["state"] == "ok"
    assert closed[0]["used_qty"] == 6.4 and closed[0]["distance_km"] == 100
    big = [ev(1, at(1), 30, odo=1000), ev(2, at(2), 6.0, odo=1012)]
    judged, _, _ = run(big, vehicle=car("petrol", 18))
    assert judged[0]["closed_at"] is not None and judged[0]["joined_windows"] == 0
    assert judged[0]["state"] == "gap" and judged[0]["unit"] == "litre"
    none = [ev(1, at(1), 30, odo=1000), ev(2, at(2), 20, odo=1000)]
    zero, _, _ = run(none, vehicle=car("petrol", 18))
    assert zero[0]["closed_at"] is not None and zero[0]["joined_windows"] == 0
    assert zero[0]["state"] == "gap" and zero[0]["reason"] == "no_distance" and zero[0]["no_distance"] is True


def test_l4_a_last_window_that_is_short_stays_open_and_becomes_unverifiable():
    events = [ev(1, at(1), 30, odo=1000), ev(2, at(3), 1.0, odo=1010)]
    windows, _, _ = run(events, vehicle=car("petrol", 18), latest=d(4))
    assert len(windows) == 1 and windows[0]["closed_at"] is None
    assert windows[0]["state"] == "pending" and windows[0]["reason"] == "too_short" and windows[0]["joined_windows"] == 1
    days = [{"day": d(n), "state": "ok", "problem": "none", "counts_for_persistence": True} for n in range(1, 5)]
    assert [r["state"] for r in apply_overlay(days, windows, Settings())] == ["energy_pending"] * 4
    late, _, _ = run(events, vehicle=car("petrol", 18), latest=d(25))
    assert late[0]["state"] == "unverifiable" and late[0]["is_estimate"] is True


def ev_pair(first_level, second_level, used=59.8, vehicle=None, mp="wall"):
    events = [evl(1, at(1), 30, first_level, odo=1000, mp=mp), evl(2, at(3), used, second_level, odo=1240, mp=mp)]
    windows, _, _ = run(events, vehicle=vehicle or ev_car())
    return windows[0]


def test_l5_equal_levels_are_judged_normally():
    window = ev_pair(80, 80)
    assert window["expected_qty"] == 44.8 and window["gap_qty"] == 15
    assert window["state"] == "gap" and window["level_uncertainty_qty"] is None
    assert (window["level_start_pct"], window["level_end_pct"]) == (80, 80)
    within = ev_pair(100, 97)
    assert within["state"] == "gap" and within["level_uncertainty_qty"] is None


def test_l5_different_levels_widen_the_uncertainty_by_the_level_difference():
    window = ev_pair(100, 70)
    assert window["level_uncertainty_qty"] == 20.16 and window["gap_qty"] == 15
    assert window["state"] == "uncertain" and window["reason"] == "charge_levels_differ"
    assert (window["level_start_pct"], window["level_end_pct"]) == (100, 70)
    battery = ev_pair(100, 70, mp="battery")
    assert battery["level_uncertainty_qty"] == 18.0


def test_l5_a_surplus_larger_than_the_level_uncertainty_is_still_a_gap():
    window = ev_pair(100, 70, used=67.0)
    assert window["gap_qty"] == 22.2 and window["state"] == "gap" and window["reason"] is None


def test_l5_different_levels_without_a_capacity_are_uncertain_and_state_no_number():
    window = ev_pair(100, 70, vehicle=ev_car(cap=None))
    assert window["state"] == "uncertain" and window["reason"] == "charge_levels_differ"
    assert window["level_uncertainty_qty"] is None


def test_l5_a_missing_level_on_one_end_is_judged_as_before():
    assert ev_pair(None, 70)["state"] == "gap"
    assert ev_pair(100, None)["state"] == "gap"


def test_l5_levels_do_not_matter_when_the_window_is_within_tolerance():
    window = ev_pair(100, 60, used=48.0)
    assert window["state"] == "ok"


def test_l5_an_uncertain_level_window_is_not_counted_by_energy_persistence():
    events = [
        evl(1, at(1), 30, 100, odo=1000),
        evl(2, at(3), 59.8, 70, odo=1240),
        evl(3, at(5), 59.8, 100, odo=1480),
        evl(4, at(7), 59.8, 70, odo=1720),
    ]
    windows, results, _ = run(events, vehicle=ev_car())
    assert [w["state"] for w in windows if w["closed_at"]] == ["uncertain", "uncertain", "uncertain"]
    rows = [SimpleNamespace(id=w["index"] + 1, **w) for w in windows]
    flags = build_energy_flags(rows, [SimpleNamespace(**r) for r in results], Settings(), d(8))
    assert [f for f in flags if f["kind"] == "energy_gap"] == []
    plain = [evl(i, at(1 + 2 * (i - 1)), 59.8 if i > 1 else 30, None, odo=1000 + 240 * (i - 1)) for i in range(1, 5)]
    gaps, gap_results, _ = run(plain, vehicle=ev_car())
    assert [w["state"] for w in gaps if w["closed_at"]] == ["gap", "gap", "gap"]
    control = build_energy_flags(
        [SimpleNamespace(id=w["index"] + 1, **w) for w in gaps], [SimpleNamespace(**r) for r in gap_results], Settings(), d(8)
    )
    assert [f["kind"] for f in control].count("energy_gap") == 1


def own_history_events(first_level):
    return [
        evl(1, at(1), 30, first_level, odo=1000),
        evl(2, at(3), 59.8, 70 if first_level == 100 else None, odo=1240),
        evl(3, at(5), 44.8, None, odo=1480),
        evl(4, at(7), 44.8, None, odo=1720),
        evl(5, at(9), 44.8, None, odo=1960),
        evl(6, at(11), 44.8, None, odo=2200),
    ]


def test_l9_own_history_counts_only_ok_windows():
    windows, _, _ = run(own_history_events(100), vehicle=ev_car())
    closed = [w for w in windows if w["closed_at"]]
    assert [w["state"] for w in closed] == ["uncertain", "ok", "ok", "ok", "ok"]
    assert [w["efficiency_source"] for w in closed] == ["model_baseline"] * 4 + ["own"]
    plain, _, _ = run(own_history_events(None), vehicle=ev_car())
    assert [w["state"] for w in plain if w["closed_at"]][0] == "gap"
    assert [w["efficiency_source"] for w in plain if w["closed_at"]] == ["model_baseline"] * 4 + ["own"]


def test_l9_an_uncertain_window_does_not_net_with_a_negative_neighbour():
    events = [
        evl(1, at(1), 30, 100, odo=1000),
        evl(2, at(3), 59.8, 70, odo=1240),
        evl(3, at(5), 29.8, 70, odo=1480),
    ]
    windows, _, notices = run(events, vehicle=ev_car())
    closed = [w for w in windows if w["closed_at"]]
    assert closed[0]["state"] == "uncertain" and closed[1]["state"] != "netted"
    assert notices == []
    gaps = replace(Settings(), round_kwh=0)
    plain = [evl(1, at(1), 30, None, odo=1000), evl(2, at(3), 59.8, None, odo=1240), evl(3, at(5), 29.8, None, odo=1480)]
    netted, _, notes = run(plain, vehicle=ev_car(), settings=gaps)
    assert [w["state"] for w in netted if w["closed_at"]] == ["netted", "netted"] and len(notes) == 1


def ev_fleet(client, levels):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        s.flush()
        cars = []
        for i, kind in enumerate(("ev", "petrol")):
            vehicle = Vehicle(
                owner_id=owner.id,
                registration=f"KA0{i + 1}BB000{i + 1}",
                model="M",
                energy_type=kind,
                baseline_efficiency=6 if kind == "ev" else 18,
                efficiency_unit="km/kWh" if kind == "ev" else "km/l",
            )
            s.add(vehicle)
            s.flush()
            cars.append(vehicle)
            for n in range(5):
                s.add(OdometerReading(owner_id=owner.id, vehicle_id=vehicle.id, recorded_at=at(1 + n), reading_km=1000 + 100 * n))
                if n:
                    s.add(GpsTrip(owner_id=owner.id, vehicle_id=vehicle.id, started_at=at(1 + n, 8), ended_at=at(1 + n, 9), distance_km=100, source="platform"))
            unit, etype = ("kWh", "ev") if kind == "ev" else ("litre", "petrol")
            for n, qty in ((1, 30), (4, 25)):
                s.add(
                    EnergyEvent(
                        owner_id=owner.id,
                        vehicle_id=vehicle.id,
                        occurred_at=at(n, 14),
                        event_type="charge" if kind == "ev" else "refuel",
                        energy_type=etype,
                        is_full=True,
                        quantity=qty,
                        unit=unit,
                        charge_level_pct=levels[n] if kind == "ev" else None,
                        odometer_km=1000 + 100 * (n - 1),
                        source="manual",
                    )
                )
        s.commit()
        rebuild(s, owner.id, {c.id for c in cars}, None, datetime(2026, 11, 20, 9), "data_changed")
        s.commit()
        return [c.id for c in cars]


def test_l6_an_ev_without_levels_is_listed_with_the_sentence_and_a_fuel_car_is_not(client, auth):
    ids = ev_fleet(client, {1: None, 4: None})
    body = report(client, auth)
    listed = body["checks"]["ev_levels_missing"]
    assert [(e["vehicle_id"], e["text"]) for e in listed] == [(ids[0], EV_LEVELS_MISSING)]
    assert listed[0]["registration"] == "KA01BB0001"
    assert EV_LEVELS_MISSING == "EV windows are less certain than fuel windows because charge levels are not recorded"
    with client.session_factory() as s:
        windows = list(s.scalars(select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None))))
    assert {w.vehicle_id for w in windows} == set(ids)
    assert all(w.rounding_qty is not None and w.joined_windows == 0 for w in windows)
    ev_window = next(w for w in windows if w.vehicle_id == ids[0])
    assert ev_window.level_start_pct is None and ev_window.level_end_pct is None


def test_l6_an_ev_with_levels_on_both_ends_is_not_listed_and_the_levels_are_stored(client, auth):
    ids = ev_fleet(client, {1: 100, 4: 70})
    body = report(client, auth)
    assert body["checks"]["ev_levels_missing"] == []
    with client.session_factory() as s:
        window = s.scalars(select(EnergyWindow).where(EnergyWindow.vehicle_id == ids[0], EnergyWindow.closed_at.is_not(None))).one()
    assert (window.level_start_pct, window.level_end_pct) == (100, 70)


def test_l6_a_fleet_with_no_ev_has_an_empty_list(client, auth):
    assert report(client, auth)["checks"]["ev_levels_missing"] == []
