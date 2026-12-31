from dataclasses import replace
from datetime import datetime

from sqlalchemy import select

from app.config import Settings
from app.models import EnergyEvent, EnergyEventResult, Flag, Vehicle
from test_energy import add_event, at, car, ev, run, review
from test_export import column_by_prefix, fetch, parse
from test_flagging import numbers
from test_not_checked import age
from test_report import build, report
from test_summary import summary
from shownless import plain
from test_upload import auth, make_owner

USUAL = [38, 40, 42, 39, 41, 40, 38, 42, 40, 39]
FAR = "far_above_own_fills"


def stream(quantities, start=1, **extra):
    return [
        ev(start + i, at(1 + i), q, odo=1000 + 800 * i, **extra) for i, q in enumerate(quantities)
    ]


def held(results):
    return {r["energy_event_id"]: r for r in results if r["held"]}


def far_scene(quantities, capacity=None):
    def extra(session, owner, vehicle):
        vehicle.capacity_qty = capacity
        for i, q in enumerate(quantities):
            add_event(session, owner, vehicle, datetime(2026, 11, 1 + i, 13), q, odo=1100 + 100 * i)

    return extra


def far_car(client, quantities, capacity=None):
    return build(client, [("O" * len(quantities), far_scene(quantities, capacity))])[0]


def rows(client):
    with client.session_factory() as s:
        return list(s.scalars(select(EnergyEventResult).order_by(EnergyEventResult.energy_event_id)))


def test_bq1_a_fill_far_above_the_car_s_own_fills_is_held_with_no_flag(client, auth):
    far_car(client, USUAL + [2000])
    body = report(client, auth)
    fills = body["checks"]["fills_held"]
    assert len(fills) == 1
    row = fills[0]
    assert row["reason"] == FAR and row["quantity"] == 2000 and row["capacity_qty"] is None
    assert plain(row["far"]) == {
        "multiple": 47.6,
        "reference_qty": 42,
        "earlier_fills": 10,
        "unit": "litre",
        "capacity_at_least_qty": 42,
    }
    assert numbers(row["text"]) <= {2000.0, 47.6, 42.0, 10.0, 2026.0, 11.0, 13.0, 0.0}
    assert {2000.0, 47.6, 42.0, 10.0} <= numbers(row["text"])
    assert "Nothing is recorded for you." in row["text"] and "no capacity is recorded" in row["text"]
    stored = rows(client)
    assert stored[-1].held_reason == FAR and stored[-1].window_id is None
    assert stored[-1].far_multiple == 47.6 and stored[-1].far_reference_qty == 42 and stored[-1].far_earlier_fills == 10
    assert all(r.far_multiple is None for r in stored[:-1])
    with client.session_factory() as s:
        assert s.scalars(select(Vehicle)).one().capacity_qty is None
        assert s.scalars(select(Flag).where(Flag.kind == "energy_event_held")).first() is None
    items = {i["kind"]: i["count"] for i in body["headline"]["waiting_for_you"]["items"]}
    assert items["fills_held"] == 1


def test_bq2_a_recorded_capacity_turns_the_far_rule_off(client, auth):
    far_car(client, USUAL + [2000], capacity=45)
    row = report(client, auth)["checks"]["fills_held"][0]
    assert row["reason"] == "over_capacity" and row["far"] is None
    with client.session_factory() as s:
        assert s.scalars(select(Flag).where(Flag.kind == "energy_event_held")).first() is not None
    assert all(r.far_multiple is None and r.far_reference_qty is None for r in rows(client))


def test_bq3_four_earlier_fills_are_not_enough():
    _, results, _ = run(stream([40, 40, 40, 40, 2000]))
    assert held(results) == {}
    _, results, _ = run(stream([40, 40, 40, 40, 40, 2000]))
    assert list(held(results)) == [6]


def test_bq4_two_point_nine_times_is_not_held_and_three_times_is():
    _, results, _ = run(stream([40, 40, 40, 40, 40, 116]))
    assert held(results) == {}
    _, results, _ = run(stream([40, 40, 40, 40, 40, 120]))
    assert held(results)[6]["far_multiple"] == 3.0 and held(results)[6]["held_reason"] == FAR


def test_bq5_confirm_enters_the_reference_and_correction_is_judged_again():
    events = stream(USUAL + [2000, 130])
    _, results, _ = run(events, reviews=[review(11, "confirmed")])
    assert held(results) == {}
    _, results, _ = run(stream(USUAL + [2000, 100]), reviews=[review(11, "corrected", 40)])
    assert held(results) == {}
    _, results, _ = run(events, reviews=[review(11, "corrected", 900)])
    assert held(results)[11]["held_reason"] == FAR and held(results)[11]["quantity_used"] == 900
    _, results, _ = run(events)
    assert list(held(results)) == [11, 12]
    assert held(results)[12]["far_reference_qty"] == 42 and held(results)[12]["far_earlier_fills"] == 10


def test_bq5_a_far_correction_through_the_review_route_needs_a_note(client, auth):
    far_car(client, USUAL + [2000])
    event = report(client, auth)["checks"]["fills_held"][0]["event_id"]
    without = client.post(f"/energy-events/{event}/review", json={"status": "corrected", "corrected_quantity": 40}, headers=auth)
    assert without.status_code == 422
    done = client.post(
        f"/energy-events/{event}/review",
        json={"status": "corrected", "corrected_quantity": 40, "note": "typed an extra zero"},
        headers=auth,
    )
    assert done.status_code == 200
    body = report(client, auth)
    assert body["checks"]["fills_held"] == []
    with client.session_factory() as s:
        stored = s.get(EnergyEventResult, rows(client)[-1].id)
        assert stored.quantity_used == 40 and stored.held is False


def test_bq6_a_held_far_fill_is_not_part_of_the_reference_after_it():
    _, results, _ = run(stream(USUAL + [2000, 130]))
    assert held(results)[12]["far_reference_qty"] == 42 and held(results)[12]["far_earlier_fills"] == 10


def test_bq7_a_fill_dated_before_the_others_is_judged_against_earlier_fills_only():
    events = stream(USUAL, start=2)
    events.append(ev(1, at(1, 6), 2000, odo=1000))
    _, results, _ = run(events)
    assert held(results) == {}
    late = stream([40] * 5 + [2000])
    _, results, _ = run(late)
    assert list(held(results)) == [6]


def test_bq8_left_out_and_duplicate_fills_do_not_count_towards_the_minimum():
    events = stream([40, 40, 40, 40, 40, 2000])
    _, results, _ = run(events, reviews=[review(1, "excluded")])
    assert held(results).get(6) is None
    assert held(results)[1]["held_reason"] == "left_out"


def test_bq8_a_held_over_capacity_fill_does_not_count_either():
    vehicle = car(cap=60)
    events = stream([40, 40, 40, 40, 90])
    _, results, _ = run(events, vehicle=vehicle)
    assert list(held(results)) == [5]
    assert held(results)[5]["held_reason"] == "over_capacity"


def test_bq9_streams_apart_litre_and_kg_are_never_compared():
    vehicle = car("hybrid", 15.0, "km/l")
    petrol = [ev(i + 1, at(1 + i), 40, odo=1000 + 800 * i) for i in range(5)]
    cng = [ev(10 + i, at(1 + i, 15), 5, etype="cng", unit="kg") for i in range(5)]
    cng.append(ev(20, at(8), 5, etype="cng", unit="kg"))
    petrol.append(ev(21, at(8, 9), 5000, odo=5000))
    _, results, _ = run(petrol + cng, vehicle=vehicle)
    assert list(held(results)) == [21]
    assert held(results)[21]["far_reference_qty"] == 40 and held(results)[21]["far_earlier_fills"] == 5
    assert held(results)[21]["unit"] == "litre"
    petrol_only = [ev(i + 1, at(1 + i), 40, odo=1000 + 800 * i) for i in range(5)] + [
        ev(30, at(8, 9), 5000, etype="petrol", unit="litre", odo=5000)
    ]
    _, results, _ = run(petrol_only, vehicle=car("petrol"))
    assert list(held(results)) == [30]
    kg = [ev(i + 1, at(1 + i), 4, etype="cng", unit="kg", odo=1000 + 800 * i) for i in range(5)]
    kg.append(ev(30, at(8, 9), 4000, etype="cng", unit="kg", odo=5000))
    _, results, _ = run(kg, vehicle=car("cng", 15.0, "km/kg"))
    assert held(results)[30]["far_reference_qty"] == 4


def test_bq10_the_summary_and_the_csv_show_the_held_fill_and_it_waits_by_age(client, auth):
    far_car(client, USUAL + [2000])
    body = report(client, auth)
    text = body["checks"]["fills_held"][0]["text"]
    age(client, fill=15)
    car_row = summary(client, auth)["cars"][0]
    assert "fill" in [i["kind"] for i in car_row["not_fully_checked_items"]]
    sentence = next(line for line in car_row["caveat_lines"] if line.startswith("not fully checked"))
    assert "1 fill held for 15 days" in sentence
    csv_row = next(r for r in parse(fetch(client, auth)) if r["row_kind"] == "car")
    assert sentence in csv_row["caveats"].split(" | ")
    assert report(client, auth)["checks"]["fills_held"][0]["text"] == text


def test_bq11_the_settings_have_ranges_and_raising_them_needs_a_note(client, auth):
    make_owner(client, "B Cabs", "token-b")
    for key, bad in (("fill_far_multiple", 1.4), ("fill_far_multiple", 51), ("fill_far_min_fills", 2), ("fill_far_min_fills", 51), ("fill_far_min_fills", 4.5)):
        response = client.put("/settings", json={key: bad, "note": "x"}, headers=auth)
        assert response.status_code == 422, (key, bad)
    refused = client.put("/settings", json={"fill_far_multiple": 5}, headers=auth)
    assert refused.status_code == 422 and "a note is required: say why" in refused.text
    refused = client.put("/settings", json={"fill_far_min_fills": 8}, headers=auth)
    assert refused.status_code == 422
    assert client.put("/settings", json={"fill_far_multiple": 2}, headers=auth).status_code == 200
    ok = client.put("/settings", json={"fill_far_min_fills": 8, "note": "fewer holds"}, headers=auth)
    assert ok.status_code == 200
    assert Settings().fill_far_multiple == 3.0 and Settings().fill_far_min_fills == 5


def test_bq11_a_higher_multiple_in_the_engine_releases_the_hold():
    events = stream(USUAL + [200])
    _, results, _ = run(events)
    assert list(held(results)) == [11]
    _, results, _ = run(events, settings=replace(Settings(), fill_far_multiple=5.0))
    assert held(results) == {}
    _, results, _ = run(events, settings=replace(Settings(), fill_far_min_fills=11))
    assert held(results) == {}


def test_bq12_another_owner_sees_none_and_a_read_writes_nothing(client, auth):
    far_car(client, USUAL + [2000])
    other = make_owner(client, "B Cabs", "token-b")
    assert report(client, other)["checks"]["fills_held"] == []
    with client.session_factory() as s:
        before = (
            len(list(s.scalars(select(EnergyEventResult)))),
            len(list(s.scalars(select(Flag)))),
            len(list(s.scalars(select(EnergyEvent)))),
        )
    report(client, auth)
    summary(client, auth)
    with client.session_factory() as s:
        after = (
            len(list(s.scalars(select(EnergyEventResult)))),
            len(list(s.scalars(select(Flag)))),
            len(list(s.scalars(select(EnergyEvent)))),
        )
    assert before == after
