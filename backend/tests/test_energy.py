from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.config import Settings
from app.engine.energy import apply_overlay, build_energy
from app.models import (
    DayRevision,
    EnergyEvent,
    EnergyEventResult,
    EnergyNotice,
    EnergyWindow,
    GpsTrip,
)
from app.services.rebuild import rebuild
from test_distance import add_reading, seed_car, stored_days
from test_upload import add_vehicles, auth, make_owner, post

ENERGY_HEADER = "registration,occurred_at,event_type,quantity,unit,is_full,odometer_km\n"


def at(day, hour=12, minute=0, month=11):
    return datetime(2026, month, day, hour, minute)


def d(day, month=11):
    return date(2026, month, day)


def ev(id, when, qty, full=True, etype="petrol", unit="litre", mp=None, odo=None):
    return SimpleNamespace(
        id=id,
        occurred_at=when,
        energy_type=etype,
        is_full=full,
        measure_point=mp,
        quantity=qty,
        unit=unit,
        odometer_km=odo,
    )


def review(event_id, status, quantity=None):
    return SimpleNamespace(energy_event_id=event_id, status=status, corrected_quantity=quantity)


def reading(when, km, source="manual"):
    return SimpleNamespace(recorded_at=when, reading_km=km, source=source)


def car(etype="petrol", eff=20.0, unit="km/l", cap=None):
    return SimpleNamespace(
        energy_type=etype, baseline_efficiency=eff, efficiency_unit=unit, capacity_qty=cap
    )


def run(events, readings=(), reviews=(), resets=(), vehicle=None, settings=None, latest=None):
    return build_energy(
        list(events),
        list(reviews),
        list(readings),
        list(resets),
        vehicle or car(),
        settings or Settings(),
        latest,
    )


def pair(first_qty, second_qty, distance=200, **extra):
    return [
        ev(1, at(1), 30, odo=1000, **extra),
        ev(2, at(3), second_qty, odo=1000 + distance, **extra),
    ]


def test_same_loss_gives_equal_gap_pct_in_each_unit():
    petrol, _, _ = run(pair(0, 200 / 20 / 0.7))
    cng, _, _ = run(
        [
            ev(1, at(1), 10, etype="cng", unit="kg", odo=1000),
            ev(2, at(3), 200 / 20 / 0.7, etype="cng", unit="kg", odo=1200),
        ],
        vehicle=car("cng", 20, "km/kg"),
    )
    ev_win, _, _ = run(
        [
            ev(1, at(1), 10, etype="ev", unit="kWh", odo=1000),
            ev(2, at(3), 200 / 6 * 1.12 / 0.7, etype="ev", unit="kWh", odo=1200),
        ],
        vehicle=car("ev", 6, "km/kWh"),
    )
    assert petrol[0]["unit"] == "litre" and cng[0]["unit"] == "kg" and ev_win[0]["unit"] == "kWh"
    for window in (petrol[0], cng[0], ev_win[0]):
        assert window["state"] == "gap" and window["gap_pct"] == pytest.approx(0.4286, abs=1e-3)
        assert window["boundary_estimated"] is False and window["uncertainty_km"] == 0


def test_partial_fills_form_one_window_and_pending_before_close():
    events = [
        ev(1, at(1), 30, odo=1000),
        ev(2, at(2), 3, full=False),
        ev(3, at(3), 3, full=False),
    ]
    windows, results, _ = run(events, latest=d(4))
    assert len(windows) == 1 and windows[0]["state"] == "pending"
    assert windows[0]["event_ids"] == [2, 3] and windows[0]["used_qty"] == 6
    days = [
        {"day": d(n), "state": "ok", "problem": "none", "counts_for_persistence": True}
        for n in range(1, 5)
    ]
    rows = apply_overlay(days, windows, Settings())
    assert [r["state"] for r in rows] == ["energy_pending"] * 4
    assert all(r["counts_for_persistence"] for r in rows)
    closed, _, _ = run(events + [ev(4, at(5), 4, odo=1200)], latest=d(5))
    assert closed[0]["state"] == "ok" and closed[0]["used_qty"] == 10
    assert [r["quantity_used"] for r in results] == [30, 3, 3]


def seed_energy_car(session, closing=False, etype="petrol"):
    owner, vehicle = seed_car(session)
    for n in range(1, 6):
        add_reading(session, owner, vehicle, at(n), 1000 + 50 * (n - 1))
        if n > 1:
            session.add(
                GpsTrip(
                    owner_id=owner.id,
                    vehicle_id=vehicle.id,
                    started_at=at(n, 8),
                    ended_at=at(n, 9),
                    distance_km=50,
                    source="platform",
                )
            )
    session.flush()
    return owner, vehicle


def add_event(session, owner, vehicle, when, qty, full=True, odo=None, etype="petrol", unit="litre"):
    event = EnergyEvent(
        owner_id=owner.id,
        vehicle_id=vehicle.id,
        occurred_at=when,
        event_type="refuel",
        energy_type=etype,
        is_full=full,
        quantity=qty,
        unit=unit,
        odometer_km=odo,
        source="manual",
    )
    session.add(event)
    session.flush()
    return event


def test_closing_a_window_is_not_a_revision(session):
    owner, vehicle = seed_energy_car(session)
    add_event(session, owner, vehicle, at(1, 13), 30, odo=1000)
    add_event(session, owner, vehicle, at(2, 13), 1.5, full=False)
    add_event(session, owner, vehicle, at(3, 13), 1.5, full=False)
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 10, 9), "data_changed")
    days = stored_days(session, vehicle)
    assert days[d(1)].state != "problem"
    assert days[d(2)].state == "energy_pending" and days[d(5)].state == "energy_pending"
    assert days[d(3)].counts_for_persistence is True
    window = session.scalars(select(EnergyWindow)).one()
    assert window.state == "pending" and days[d(3)].energy_window_id == window.id
    add_event(session, owner, vehicle, at(5, 13), 5, odo=1200)
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 11, 9), "data_changed")
    days = stored_days(session, vehicle)
    assert days[d(4)].state == "ok" and days[d(4)].energy_state == "ok"
    assert days[d(5)].state == "ok" and days[d(5)].energy_state == "ok"
    assert session.scalars(select(DayRevision)).all() == []
    assert all(row.revision_count == 0 for row in days.values())
    window = closed_row(session)
    assert window.state == "ok" and window.revision_count == 0


def test_measure_points():
    mixed, _, _ = run(
        [
            ev(1, at(1), 10, etype="ev", unit="kWh", odo=1000),
            ev(2, at(2), 5, full=False, etype="ev", unit="kWh", mp="wall"),
            ev(3, at(3), 5, full=True, etype="ev", unit="kWh", mp="battery", odo=1100),
        ],
        vehicle=car("ev", 6, "km/kWh"),
    )
    assert mixed[0]["state"] == "not_assessable" and mixed[0]["reason"] == "mixed_measure_point"
    assert mixed[0]["measure_point"] == "mixed"
    for point in ("wall", "battery"):
        windows, _, _ = run(
            [
                ev(1, at(1), 10, etype="ev", unit="kWh", mp=point, odo=1000),
                ev(2, at(3), 20, etype="ev", unit="kWh", mp=point, odo=1100),
            ],
            vehicle=car("ev", 6, "km/kWh"),
        )
        assert windows[0]["measure_point"] == point and windows[0]["state"] != "not_assessable"
    plain, _, _ = run(
        [
            ev(1, at(1), 10, etype="ev", unit="kWh", odo=1000),
            ev(2, at(3), 20, etype="ev", unit="kWh", odo=1100),
        ],
        vehicle=car("ev", 6, "km/kWh"),
    )
    assert plain[0]["measure_point"] == "unspecified"


def closed(windows):
    return [w for w in windows if w["closed_at"] is not None]


def sequence(used_list, distance=200, eff=20.0, settings=None):
    events = [ev(1, at(1), 30, odo=1000)]
    for i, used in enumerate(used_list):
        events.append(ev(i + 2, at(1 + 2 * (i + 1)), used, odo=1000 + distance * (i + 1)))
    return closed(run(events, vehicle=car(eff=eff), settings=settings)[0])


def test_own_history_after_three_ok_windows():
    windows = sequence([8, 8, 8, 8])
    assert [w["efficiency_source"] for w in windows] == ["model_baseline"] * 3 + ["own"]
    assert windows[3]["efficiency"] == 25
    assert windows[3]["expected_qty"] == 8 and windows[3]["state"] == "ok"


def test_gap_windows_do_not_feed_own_history():
    windows = sequence([10, 10, 20, 10])
    assert windows[2]["state"] == "gap"
    assert windows[3]["efficiency_source"] == "model_baseline"


def test_no_distance_on_event_and_window():
    windows, results, _ = run([ev(1, at(1), 30, odo=1000), ev(2, at(2), 30, odo=1000)])
    assert windows[0]["state"] == "gap" and windows[0]["reason"] == "no_distance"
    assert windows[0]["no_distance"] is True and windows[0]["gap_pct"] is None
    assert results[1]["no_distance"] is True and results[0]["no_distance"] is False
    far = [reading(at(1, 10), 1000), reading(at(6), 1010)]
    windows, results, _ = run([ev(1, at(3, 10), 30), ev(2, at(3, 12), 30)], far)
    assert results[1]["no_distance"] is False and windows[0]["no_distance"] is False
    assert results[1]["distance_uncertainty_km"] == 5


def test_not_assessable_without_reading_or_across_reset():
    windows, _, _ = run([ev(1, at(1), 30, odo=1000), ev(2, at(3), 10)])
    assert windows[0]["state"] == "not_assessable"
    assert windows[0]["reason"] == "no_odometer_at_fill"
    resets = [SimpleNamespace(kind="odometer_reset", effective_at=at(2))]
    windows, _, _ = run(
        [ev(1, at(1), 30, odo=1000), ev(2, at(3), 10, odo=50)], resets=resets
    )
    assert windows[0]["state"] == "not_assessable" and windows[0]["reason"] == "reset_in_window"
    windows, _, _ = run([ev(1, at(1), 30, odo=1000), ev(2, at(3), 10, odo=900)])
    assert windows[0]["reason"] == "odometer_problem"


def test_ev_wall_expected_scales_with_loss_setting():
    events = [
        ev(1, at(1), 10, etype="ev", unit="kWh", odo=1000),
        ev(2, at(3), 30, etype="ev", unit="kWh", odo=1120),
    ]
    vehicle = car("ev", 6, "km/kWh")
    base, _, _ = run(events, vehicle=vehicle)
    assert base[0]["expected_qty"] == 22.4
    raised, _, _ = run(events, vehicle=vehicle, settings=Settings(ev_wall_loss=0.2))
    assert raised[0]["expected_qty"] == 24


def test_capacity_holds_event_and_cluster():
    vehicle = car(cap=40)
    events = [
        ev(1, at(1), 30, odo=1000),
        ev(2, at(2), 55, full=False),
        ev(3, at(3), 12, odo=1200),
    ]
    windows, results, _ = run(events, vehicle=vehicle)
    assert results[1]["held"] is True and results[1]["held_reason"] == "over_capacity"
    assert windows[0]["used_qty"] == 12 and windows[0]["held_event_ids"] == [2]
    assert windows[0]["event_ids"] == [3]
    assert results[1]["window_index"] is None and results[1]["capacity_checked"] is True
    none, results, _ = run(events)
    assert not any(r["held"] for r in results) and not any(r["capacity_checked"] for r in results)
    cluster = [
        ev(1, at(1), 30, odo=1000),
        ev(2, at(2, 10, 0), 25, full=False),
        ev(3, at(2, 10, 10), 25, full=False),
        ev(4, at(3), 12, odo=1200),
    ]
    _, results, _ = run(cluster, vehicle=vehicle)
    assert [r["held_reason"] for r in results[1:3]] == ["cluster_over_capacity"] * 2
    spaced = [cluster[0], cluster[1], ev(3, at(2, 11, 0), 25, full=False), cluster[3]]
    _, results, _ = run(spaced, vehicle=vehicle)
    assert not any(r["held"] for r in results)


def test_ev_wall_capacity_uses_loss_factor():
    vehicle = car("ev", 6, "km/kWh", cap=40)

    def held(quantity, mp):
        _, results, _ = run(
            [ev(1, at(1), quantity, etype="ev", unit="kWh", mp=mp)], vehicle=vehicle
        )
        return results[0]["held"]

    assert held(44, "wall") is False and held(46, "wall") is True
    assert held(44, "battery") is True


def test_review_confirm_and_correct_in_engine():
    vehicle = car(cap=40)
    events = [ev(1, at(1), 30, odo=1000), ev(2, at(2), 55, full=False), ev(3, at(3), 12, odo=1200)]
    windows, results, _ = run(events, [], [review(2, "confirmed")], vehicle=vehicle)
    assert results[1]["held"] is False and results[1]["reviewed"] == "confirmed"
    assert windows[0]["used_qty"] == 67
    windows, results, _ = run(events, [], [review(2, "corrected", 5.5)], vehicle=vehicle)
    assert windows[0]["used_qty"] == 17.5 and results[1]["quantity_used"] == 5.5
    windows, results, _ = run(events, [], [review(2, "corrected", 50)], vehicle=vehicle)
    assert results[1]["held"] is True and windows[0]["used_qty"] == 12


def stale_events(extra=()):
    return [ev(1, at(1), 30, odo=1000), *extra]


def test_unverifiable_estimate_is_one_sided():
    readings = [reading(at(1), 1000), reading(at(21), 1100)]
    surplus, _, _ = run(stale_events([ev(2, at(2), 10, full=False)]), readings, latest=d(21))
    window = surplus[0]
    assert window["state"] == "unverifiable" and window["is_estimate"] is True
    assert window["estimate_suspect"] is True and window["expected_qty"] == 5
    days = [
        {"day": d(n), "state": "ok", "problem": "none", "counts_for_persistence": True}
        for n in (3, 4)
    ]
    rows = apply_overlay(days, surplus, Settings())
    assert all(r["state"] == "problem" and r["problem"] == "energy_unverifiable" for r in rows)
    assert all(r["counts_for_persistence"] for r in rows)
    deficit, _, _ = run(stale_events([ev(2, at(2), 2, full=False)]), readings, latest=d(21))
    assert deficit[0]["state"] == "unverifiable" and deficit[0]["estimate_suspect"] is False
    within, _, _ = run(stale_events([ev(2, at(2), 10, full=False)]), readings, latest=d(15))
    assert within[0]["state"] == "pending" and within[0]["is_estimate"] is False


def test_window_without_any_full_fill():
    events = [
        ev(1, at(1), 30, full=False, odo=1000),
        ev(2, at(3), 30, full=False),
    ]
    readings = [reading(at(1), 1000), reading(at(21), 1100)]
    waiting, _, _ = run(events, readings, latest=d(10))
    assert waiting[0]["open_basis"] == "first_event" and waiting[0]["opened_at"] is None
    assert waiting[0]["state"] == "pending" and waiting[0]["reason"] == "no_full_fill"
    unknown, _, _ = run(events, readings, latest=d(21))
    assert unknown[0]["state"] == "unverifiable" and unknown[0]["estimate_suspect"] is None
    small, _, _ = run(events, readings, vehicle=car(cap=70), latest=d(21))
    assert small[0]["estimate_suspect"] is False
    large, _, _ = run(events, readings, vehicle=car(cap=40), latest=d(21))
    assert large[0]["estimate_suspect"] is True


def test_estimated_boundary_is_uncertain_while_exact_is_gap():
    readings = [reading(at(1), 1000), reading(at(3), 1100), reading(at(5), 1200)]
    fills = [ev(1, at(2), 30), ev(2, at(4), 7.5)]
    windows, _, _ = run(fills, readings)
    window = windows[0]
    assert window["boundary_estimated"] is True
    assert window["distance_km"] == 100 and window["uncertainty_km"] == 100
    assert window["state"] == "uncertain" and window["reason"] == "within_uncertainty"
    exact = [ev(1, at(2), 30, odo=1050), ev(2, at(4), 7.5, odo=1150)]
    windows, _, _ = run(exact, readings)
    assert windows[0]["state"] == "gap" and windows[0]["uncertainty_km"] == 0
    chip = [reading(at(1), 1000, "chip"), reading(at(3), 1100, "chip"), reading(at(5), 1200, "chip")]
    windows, _, _ = run(exact, chip)
    assert windows[0]["boundary_estimated"] is True and windows[0]["state"] == "uncertain"


def triple(*used_list):
    events = [ev(1, at(1), 30, odo=1000)]
    for i, used in enumerate(used_list):
        events.append(ev(i + 2, at(3 + 2 * i), used, odo=1200 + 200 * i))
    return events


def test_adjacent_opposite_windows_are_netted():
    windows, _, notices = run(triple(4, 15.5))
    first, second = closed(windows)
    assert first["state"] == "netted" and second["state"] == "netted"
    assert first["netted_with_index"] == 1 and second["netted_with_index"] == 0
    assert first["net_gap_qty"] == -0.5 and first["net_state"] == "ok"
    assert first["gap_qty"] == -6 and second["gap_qty"] == 5.5
    assert len(notices) == 1 and notices[0]["kind"] == "fullfill_flag_suspect"
    assert notices[0]["window_indexes"] == [0, 1] and notices[0]["net_gap_qty"] == -0.5
    windows, _, notices = run(triple(4, 12))
    assert [w["state"] for w in closed(windows)] == ["ok", "gap"] and notices == []
    windows, _, notices = run(triple(4, 15.5, 15.5))
    assert [w["state"] for w in closed(windows)] == ["netted", "netted", "gap"]
    assert len(notices) == 1


def test_net_is_judged_on_the_combined_quantities():
    windows, _, _ = run(triple(2, 10.0 + 9.0))
    windows = closed(windows)
    assert windows[0]["gap_qty"] == -8 and windows[1]["gap_qty"] == 9
    assert [w["state"] for w in windows] == ["netted", "netted"]
    assert windows[0]["net_gap_qty"] == 1 and windows[0]["net_state"] == "ok"


def test_netted_window_does_not_feed_own_history():
    windows = sequence([4, 15.5, 10, 10, 10, 10])
    assert windows[0]["state"] == "netted"
    assert windows[5]["efficiency_source"] == "own"
    assert windows[4]["efficiency_source"] == "model_baseline"


def closed_row(session):
    return session.scalars(select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None))).one()


def test_revision_of_a_closed_window(session):
    owner, vehicle = seed_car(session)
    add_reading(session, owner, vehicle, at(1), 1000)
    add_reading(session, owner, vehicle, at(6), 1300)
    add_event(session, owner, vehicle, at(2), 30)
    add_event(session, owner, vehicle, at(5), 9)
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 10, 9), "data_changed")
    first = closed_row(session)
    state, gap = first.state, first.gap_qty
    assert first.revision_count == 0 and first.distance_km == 150
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 10, 10), "data_changed")
    assert closed_row(session).revision_count == 0
    add_reading(session, owner, vehicle, at(3), 1100)
    add_reading(session, owner, vehicle, at(5, 11), 1250)
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 11, 9), "data_changed")
    window = closed_row(session)
    assert window.distance_km == 225 and window.revision_count == 1
    assert window.previous_state == state and window.previous_gap_qty == gap
    assert window.revised_at == datetime(2026, 11, 11, 9)
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 12, 9), "data_changed")
    again = closed_row(session)
    assert again.revision_count == 1 and again.previous_gap_qty == gap


def test_pending_to_closed_is_not_a_window_revision(session):
    owner, vehicle = seed_energy_car(session)
    add_event(session, owner, vehicle, at(1, 13), 30, odo=1000)
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 10, 9), "data_changed")
    add_event(session, owner, vehicle, at(5, 13), 10, odo=1200)
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 11, 9), "data_changed")
    windows = session.scalars(select(EnergyWindow).order_by(EnergyWindow.id)).all()
    assert [w.state for w in windows] == ["ok", "pending"]
    assert all(w.revision_count == 0 for w in windows)


def test_hybrid_has_no_windows_and_distance_rows_unchanged(session):
    owner, vehicle = seed_energy_car(session)
    vehicle.energy_type = "hybrid"
    session.flush()
    add_event(session, owner, vehicle, at(1, 13), 30, odo=1000)
    add_event(session, owner, vehicle, at(5, 13), 10, odo=1200)
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 10, 9), "data_changed")
    days = stored_days(session, vehicle)
    assert session.scalars(select(EnergyWindow)).all() == []
    assert all(row.energy_state == "not_assessable" for row in days.values())
    assert days[d(3)].state == "ok" and days[d(3)].odo_km == 50
    assert len(session.scalars(select(EnergyEventResult)).all()) == 2


def test_days_outside_windows_have_no_energy_state(session):
    owner, vehicle = seed_energy_car(session)
    add_event(session, owner, vehicle, at(2, 13), 30, odo=1050)
    add_event(session, owner, vehicle, at(4, 13), 5, odo=1150)
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 10, 9), "data_changed")
    days = stored_days(session, vehicle)
    assert days[d(1)].energy_state is None
    assert days[d(2)].energy_state == "ok" and days[d(4)].energy_state == "ok"
    assert days[d(5)].energy_state == "pending" and days[d(5)].state == "energy_pending"


def test_stale_window_days_still_count_for_persistence(session):
    owner, vehicle = seed_car(session)
    for n in range(1, 21):
        add_reading(session, owner, vehicle, at(n), 1000 + 50 * n)
        session.add(
            GpsTrip(
                owner_id=owner.id,
                vehicle_id=vehicle.id,
                started_at=at(n, 8),
                ended_at=at(n, 9),
                distance_km=50,
                source="platform",
            )
        )
    add_event(session, owner, vehicle, at(1, 13), 30, odo=1050)
    add_event(session, owner, vehicle, at(2, 13), 5, full=False)
    session.flush()
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 25, 9), "data_changed")
    days = stored_days(session, vehicle)
    window = session.scalars(select(EnergyWindow)).one()
    assert window.state == "unverifiable"
    assert days[d(10)].state == "problem" and days[d(10)].problem == "energy_unverifiable"
    assert days[d(10)].counts_for_persistence is True and days[d(10)].energy_state == "unverifiable"
    assert days[d(1)].state != "problem"
    add_reading(session, owner, vehicle, at(21), 2050)
    session.add(
        GpsTrip(
            owner_id=owner.id,
            vehicle_id=vehicle.id,
            started_at=at(21, 8),
            ended_at=at(21, 9),
            distance_km=50,
            source="platform",
        )
    )
    session.flush()
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 26, 9), "data_changed")
    assert session.scalars(select(DayRevision)).all() == []


def energy_csv(rows):
    return ENERGY_HEADER + "\n".join(rows) + "\n"


def upload_held_case(client, auth):
    add_vehicles(client, auth)
    vid = client.get("/vehicles", headers=auth).json()[0]["id"]
    odo = "registration,recorded_at,reading_km\n"
    post(
        client,
        auth,
        "odometer",
        odo + "".join(f"KA01AA0001,2026-11-0{n}T20:00:00,{1000 + 100 * n}\n" for n in range(1, 5)),
    )
    post(
        client,
        auth,
        "energy",
        energy_csv(
            [
                "KA01AA0001,2026-11-01T13:00:00,refuel,30,litre,true,1100",
                "KA01AA0001,2026-11-02T13:00:00,refuel,55,litre,false,",
                "KA01AA0001,2026-11-03T13:00:00,refuel,12,litre,true,1300",
            ]
        ),
    )
    return vid


def test_held_event_through_the_api(client, auth):
    vid = upload_held_case(client, auth)
    before = client.get(f"/vehicles/{vid}/days", headers=auth).json()
    assert before["capacity_recorded"] is False and before["held_events"] == []
    assert before["energy_windows"][0]["used_qty"] == 67
    response = client.patch(f"/vehicles/{vid}", json={"capacity_qty": 40}, headers=auth)
    assert response.status_code == 200 and response.json()["capacity_unit"] == "litre"
    data = client.get(f"/vehicles/{vid}/days", headers=auth).json()
    assert data["capacity_recorded"] is True
    held = data["held_events"]
    assert len(held) == 1 and held[0]["label"] == "more than the car can hold"
    assert held[0]["quantity"] == 55 and held[0]["capacity_qty"] == 40
    assert held[0]["reason"] == "over_capacity" and held[0]["capacity_unit"] == "litre"
    window = data["energy_windows"][0]
    assert window["used_qty"] == 12 and window["held_event_ids"] == [held[0]["event_id"]]


def test_review_releases_corrects_and_keeps_raw_event(client, auth):
    vid = upload_held_case(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    client.patch(f"/vehicles/{vid}", json={"capacity_qty": 40}, headers=auth)
    event_id = client.get(f"/vehicles/{vid}/days", headers=auth).json()["held_events"][0]["event_id"]
    url = f"/energy-events/{event_id}/review"
    assert client.post(url, json={"status": "corrected"}, headers=auth).status_code == 422
    assert client.post(url, json={"status": "corrected", "corrected_quantity": 0}, headers=auth).status_code == 422
    assert client.post(url, json={"status": "confirmed"}, headers=other).status_code == 404
    assert client.post(url, json={"status": "confirmed"}).status_code == 401
    response = client.post(url, json={"status": "confirmed", "note": "big can"}, headers=auth)
    assert response.status_code == 200 and response.json()["status"] == "confirmed"
    data = client.get(f"/vehicles/{vid}/days", headers=auth).json()
    assert data["held_events"] == [] and data["energy_windows"][0]["used_qty"] == 67
    response = client.post(url, json={"status": "corrected", "corrected_quantity": 5.5}, headers=auth)
    assert response.json()["corrected_quantity"] == 5.5
    data = client.get(f"/vehicles/{vid}/days", headers=auth).json()
    assert data["energy_windows"][0]["used_qty"] == 17.5
    client.post(url, json={"status": "corrected", "corrected_quantity": 50}, headers=auth)
    data = client.get(f"/vehicles/{vid}/days", headers=auth).json()
    assert data["held_events"][0]["quantity"] == 50
    with client.session_factory() as s:
        raw = s.get(EnergyEvent, event_id)
        assert raw.quantity == 55


def test_owner_isolation_for_energy(client, auth):
    vid = upload_held_case(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    assert client.get(f"/vehicles/{vid}/days", headers=other).status_code == 404
    assert client.get(f"/vehicles/{vid}/days").status_code == 401
    assert client.patch(f"/vehicles/{vid}", json={"capacity_qty": 40}, headers=other).status_code == 404


def test_capacity_patch_rules_and_vehicle_upload(client, auth):
    add_vehicles(
        client,
        auth,
        ("KA01AA0001,Dzire,petrol,18,km/l", "KA01AA0002,Prius,hybrid,20,km/l"),
    )
    cars = {c["registration"]: c["id"] for c in client.get("/vehicles", headers=auth).json()}
    petrol, hybrid = cars["KA01AA0001"], cars["KA01AA0002"]
    assert client.patch(f"/vehicles/{petrol}", json={"capacity_qty": 0}, headers=auth).status_code == 422
    assert client.patch(f"/vehicles/{hybrid}", json={"capacity_qty": 30}, headers=auth).status_code == 422
    ok = client.patch(f"/vehicles/{petrol}", json={"capacity_qty": 35}, headers=auth).json()
    assert ok["capacity_qty"] == 35 and ok["odometer_max_km"] is None
    kept = client.patch(f"/vehicles/{petrol}", json={"odometer_max_km": 900000}, headers=auth).json()
    assert kept["capacity_qty"] == 35 and kept["odometer_max_km"] == 900000
    cleared = client.patch(f"/vehicles/{petrol}", json={"capacity_qty": None}, headers=auth).json()
    assert cleared["capacity_qty"] is None and cleared["odometer_max_km"] == 900000
    header = "registration,model,energy_type,baseline_efficiency,efficiency_unit,capacity\n"
    report = post(
        client,
        auth,
        "vehicles",
        header
        + "KA01AA0003,Tiago,ev,6,km/kWh,26\n"
        + "KA01AA0004,Prius,hybrid,20,km/l,30\n"
        + "KA01AA0005,Dzire,petrol,18,km/l,-4\n"
        + "KA01AA0001,Dzire,petrol,18,km/l,\n",
    ).json()
    assert report["loaded"] == 1 and report["duplicates"] == 1 and report["rejected"] == 2
    cars = {c["registration"]: c for c in client.get("/vehicles", headers=auth).json()}
    assert cars["KA01AA0003"]["capacity_qty"] == 26 and cars["KA01AA0003"]["capacity_unit"] == "kWh"
    conflict = post(
        client, auth, "vehicles", header + "KA01AA0003,Tiago,ev,6,km/kWh,30\n"
    ).json()
    assert conflict["issues"][0]["category"] == "conflict"


def test_hybrid_days_reason_through_the_api(client, auth):
    add_vehicles(client, auth, ("KA01AA0002,Prius,hybrid,20,km/l",))
    vid = client.get("/vehicles", headers=auth).json()[0]["id"]
    post(
        client,
        auth,
        "odometer",
        "registration,recorded_at,reading_km,energy_type\n"
        "KA01AA0002,2026-11-01T20:00:00,1000,\nKA01AA0002,2026-11-02T20:00:00,1050,\n",
    )
    data = client.get(f"/vehicles/{vid}/days", headers=auth).json()
    assert data["energy_reason"] == "bifuel_baseline_missing" and data["energy_windows"] == []
    assert all(row["energy_state"] == "not_assessable" for row in data["days"])


def test_energy_notice_stored_with_window_ids(session):
    owner, vehicle = seed_car(session)
    for n, km in ((1, 1000), (3, 1200), (5, 1400)):
        add_reading(session, owner, vehicle, at(n), km)
    add_event(session, owner, vehicle, at(1), 30, odo=1000)
    add_event(session, owner, vehicle, at(3), 4, odo=1200)
    add_event(session, owner, vehicle, at(5), 18.2, odo=1400)
    rebuild(session, owner.id, {vehicle.id}, None, datetime(2026, 11, 10, 9), "data_changed")
    windows = session.scalars(
        select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None)).order_by(EnergyWindow.id)
    ).all()
    notice = session.scalars(select(EnergyNotice)).one()
    assert [w.state for w in windows] == ["netted", "netted"]
    assert windows[0].netted_with_id == windows[1].id and notice.window_ids == [windows[0].id, windows[1].id]
    assert notice.unit == "litre" and notice.owner_id == owner.id
    assert all(w.owner_id == owner.id for w in windows)
