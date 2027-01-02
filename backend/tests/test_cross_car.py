from datetime import date, datetime

from sqlalchemy import func, select

from app.engine.cross_car import pair_windows
from app.models import DecisionLog, EnergyNotice, EnergyWindow, Flag
from test_energy import add_event
from test_report import build, report
from test_upload import auth, make_owner


def win(id, vehicle_id, state, qty, u=2.0, unit="litre", first=(1, 2)):
    return {
        "id": id,
        "vehicle_id": vehicle_id,
        "unit": unit,
        "state": state,
        "open_day": date(2026, 11, first[0]),
        "close_day": date(2026, 11, first[1]),
        "gap_qty": qty,
        "expected_uncertainty_qty": u,
    }


def fills(quantity):
    def setup(session, owner, vehicle):
        add_event(session, owner, vehicle, datetime(2026, 11, 1, 13), 30, odo=1100)
        add_event(session, owner, vehicle, datetime(2026, 11, 2, 13), quantity, odo=1280)

    return setup


def two_cars(client, a=1, b=19, **kwargs):
    return build(client, [("OOOOO", fills(a)), ("OOOOO", fills(b))], **kwargs)


def test_1_a_low_and_a_gap_window_overlapping_within_uncertainty_pair_on_the_low_car():
    found = pair_windows([win(1, 1, "low", -20), win(2, 2, "gap", 19)])
    assert len(found) == 1
    assert found[0]["low"]["vehicle_id"] == 1 and [p["vehicle_id"] for p in found[0]["partners"]] == [2]


def test_2_quantities_too_far_apart_do_not_pair():
    assert pair_windows([win(1, 1, "low", -20), win(2, 2, "gap", 9)]) == []


def test_3_litre_against_kwh_never_pairs():
    assert pair_windows([win(1, 1, "low", -20), win(2, 2, "gap", 19, unit="kWh")]) == []


def test_4_windows_that_do_not_overlap_do_not_pair():
    assert pair_windows([win(1, 1, "low", -20), win(2, 2, "gap", 19, first=(3, 4))]) == []
    assert pair_windows([win(1, 1, "low", -20), win(2, 2, "gap", 19, first=(2, 4))]) != []


def test_a_car_never_pairs_with_itself_and_an_open_window_is_left_out():
    assert pair_windows([win(1, 1, "low", -20), win(2, 1, "gap", 19)]) == []
    open_window = win(2, 2, "gap", 19)
    open_window["close_day"] = None
    assert pair_windows([win(1, 1, "low", -20), open_window]) == []


def test_5_the_notice_is_a_guess_on_the_low_car_and_both_windows_keep_their_states(client, auth):
    a, b = two_cars(client)
    with client.session_factory() as s:
        windows = list(s.scalars(select(EnergyWindow).where(EnergyWindow.state != "pending").order_by(EnergyWindow.vehicle_id)))
        assert [w.state for w in windows] == ["low", "gap"]
        notice = s.scalars(select(EnergyNotice).where(EnergyNotice.kind == "fill_other_car")).one()
        assert notice.vehicle_id == a and notice.code == "maybe_other_car" and notice.unit == "litre"
        assert notice.window_ids == [windows[0].id, windows[1].id] and notice.owner_id is not None
        assert s.scalar(select(func.count()).select_from(Flag).where(Flag.kind == "energy_gap", Flag.vehicle_id == a)) == 0
    body = report(client, auth)
    rows = [r for r in body["checks"]["energy_low"] if r["kind"] == "fill_other_car"]
    assert len(rows) == 1 and rows[0]["vehicle_id"] == a
    assert rows[0]["text"].startswith("A fill may have been recorded against KA01AA0002 that belongs to KA01AA0001:")
    assert "litre less than expected" in rows[0]["text"] and "2026-11-01 to 2026-11-02" in rows[0]["text"]
    assert rows[0]["text"].endswith("This is a guess from two figures, not a finding; check the fill records of both cars.")
    assert body["headline"]["waiting_for_you"]["total"] == 0 or all(
        i["kind"] != "fill_other_car" for i in body["headline"]["waiting_for_you"]["items"]
    )
    assert body["headline"]["cars_energy_low"]["count"] == 0


def test_a_low_and_a_gap_far_apart_leave_no_notice(client, auth):
    two_cars(client, b=40)
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(EnergyNotice).where(EnergyNotice.kind == "fill_other_car")) == 0


def test_6_cars_of_another_owner_never_pair(client, auth):
    make_owner(client, "Other Cabs", "token-other")
    build(client, [("OOOOO", fills(1))])
    build(client, [("OOOOO", fills(10.11))], owner_name="Other Cabs")
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(EnergyNotice).where(EnergyNotice.kind == "fill_other_car")) == 0


def test_7_reads_write_nothing(client, auth):
    two_cars(client)
    with client.session_factory() as s:
        before = (
            s.scalar(select(func.count()).select_from(EnergyNotice)),
            s.scalar(select(func.count()).select_from(DecisionLog)),
            s.scalar(select(func.count()).select_from(EnergyWindow)),
        )
    report(client, auth)
    report(client, auth)
    with client.session_factory() as s:
        after = (
            s.scalar(select(func.count()).select_from(EnergyNotice)),
            s.scalar(select(func.count()).select_from(DecisionLog)),
            s.scalar(select(func.count()).select_from(EnergyWindow)),
        )
    assert before == after
