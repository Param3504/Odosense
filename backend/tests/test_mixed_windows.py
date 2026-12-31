from app.config import Settings
from app.engine.explain import mixed_label
from test_energy import at, car, ev, run
from test_conflicts import ODO
from test_summary import summary
from test_upload import add_vehicles, auth, post

LOSS = 0.12
EV_CAR = car("ev", 6, "km/kWh")
TUNED = dict(energy_tol_pct=0.05, energy_min_kwh=1)


def equivalent(wall, battery, loss=LOSS):
    return battery + wall / (1 + loss)


def window(surplus, wall=30.0, battery=20.0, settings=None, loss=LOSS):
    expected = equivalent(wall, battery, loss) - surplus
    distance = expected * 6
    windows, _, _ = run(
        [
            ev(1, at(1), 10, etype="ev", unit="kWh", odo=1000),
            ev(2, at(2), wall, full=False, etype="ev", unit="kWh", mp="wall"),
            ev(3, at(3), battery, full=True, etype="ev", unit="kWh", mp="battery", odo=1000 + distance),
        ],
        vehicle=EV_CAR,
        settings=settings or Settings(ev_wall_loss=loss, **TUNED),
    )
    return windows[0]


def test_bp1_a_surplus_inside_the_loss_is_uncertain_with_both_parts_listed():
    w = window(3)
    assert w["measure_point"] == "mixed" and w["state"] == "uncertain" and w["reason"] == "within_uncertainty"
    assert round(w["gap_qty"], 2) == 3 and round(w["loss_uncertainty_qty"], 2) == round(30 - 30 / 1.12, 2) == 3.21
    parts = w["parts"]
    assert parts["wall_qty"] == 30 and parts["battery_qty"] == 20 and parts["unspecified_qty"] == 0
    assert parts["loss_qty"] == 3.2143 and parts["battery_equivalent_qty"] == round(equivalent(30, 20), 4)
    assert parts["wall_event_ids"] == [2] and parts["battery_event_ids"] == [3]
    assert w["used_qty"] == equivalent(30, 20)
    assert w["expected_uncertainty_qty"] >= w["loss_uncertainty_qty"]


def test_bp2_a_larger_surplus_is_a_gap_and_the_label_is_the_stored_numbers():
    w = window(8)
    assert w["state"] == "gap" and w["measure_point"] == "mixed"
    assert mixed_label(w["parts"]) == (
        "wall and battery energy in one window: 30.00 kWh at the wall, 20.00 kWh at the battery; the wall part is "
        "read at 12.0 percent loss and that loss is counted as uncertain (3.21 kWh)."
    )


def test_bp3_wall_and_unspecified_fills_are_wall_not_mixed():
    windows, _, _ = run(
        [
            ev(1, at(1), 10, etype="ev", unit="kWh", odo=1000),
            ev(2, at(2), 15, full=False, etype="ev", unit="kWh", mp="wall"),
            ev(3, at(3), 15, full=True, etype="ev", unit="kWh", odo=1100),
        ],
        vehicle=EV_CAR,
    )
    w = windows[0]
    assert w["measure_point"] == "wall" and w["parts"] is None and w["loss_uncertainty_qty"] is None
    assert w["state"] != "not_assessable"


def test_bp4_battery_only_and_fuel_windows_are_unchanged():
    windows, _, _ = run(
        [
            ev(1, at(1), 10, etype="ev", unit="kWh", mp="battery", odo=1000),
            ev(2, at(3), 20, etype="ev", unit="kWh", mp="battery", odo=1100),
        ],
        vehicle=EV_CAR,
    )
    assert windows[0]["measure_point"] == "battery" and windows[0]["parts"] is None
    fuel, _, _ = run([ev(1, at(1), 30, odo=1000), ev(2, at(3), 10, odo=1200)])
    assert fuel[0]["measure_point"] is None and fuel[0]["parts"] is None and fuel[0]["loss_uncertainty_qty"] is None


def test_bp5_a_mixed_window_never_enters_the_own_history():
    from app.engine.energy import baseline_check

    windows = [window(0.0) for _ in range(1)]
    assert windows[0]["measure_point"] == "mixed" and windows[0]["state"] == "ok"
    settings = Settings(ev_wall_loss=LOSS, own_history_windows=1, **TUNED)
    checked = baseline_check(windows, EV_CAR, settings, None, [])
    assert checked["windows_used"] == 0


def test_bp6_the_summary_row_and_caveat_carry_the_label_once(client, auth):
    add_vehicles(client, auth, rows=("TN09CC0909,Nexon,ev,6,km/kWh",))
    post(client, auth, "odometer", ODO + "".join(f"TN09CC0909,2026-11-{d:02d}T20:00:00,{1000 + 100 * d}\n" for d in range(1, 21)))
    text = "registration,occurred_at,event_type,quantity,unit,is_full,odometer_km,measure_point\n" + (
        "TN09CC0909,2026-11-05T13:00:00,charge,30,kWh,true,1500,wall\n"
        "TN09CC0909,2026-11-08T13:00:00,charge,30,kWh,false,,wall\n"
        "TN09CC0909,2026-11-09T13:00:00,charge,20,kWh,true,1900,battery\n"
    )
    assert post(client, auth, "energy", text).status_code == 200
    body = summary(client, auth, start="2026-11-01", end="2026-11-20")
    car_row = body["cars"][0]
    rows = [w for w in car_row["windows"] if w["parts"]]
    assert len(rows) == 1 and rows[0]["measure_point"] == "mixed"
    label = rows[0]["label"]
    assert label.startswith("wall and battery energy in one window: 30.00 kWh at the wall, 20.00 kWh at the battery;")
    assert car_row["caveat_lines"].count(label) == 1
    assert abs(rows[0]["used_qty"] - rows[0]["parts"]["battery_equivalent_qty"]) < 0.001


def test_bp7_a_loss_of_zero_leaves_no_loss_part_and_follows_the_ordinary_uncertainty():
    w = window(3, settings=Settings(ev_wall_loss=0.0, **TUNED), loss=0.0)
    assert w["parts"]["loss_qty"] == 0 and w["loss_uncertainty_qty"] == 0
    assert w["state"] == "gap"
