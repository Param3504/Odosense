from datetime import date, datetime

from sqlalchemy import func, select

from app.models import (
    DecisionLog,
    EnergyEvent,
    HoldMark,
    Owner,
    Vehicle,
)
from app.services.waiting import count_text
from test_after_retirement import later as retired_rows
from test_after_retirement import scene as retired_scene
from test_bulk_conflicts import group_body, scene
from test_conflicts import TRIPS
from test_energy import add_event
from test_matches import NEAR as _NEAR
from test_notes import report
from test_prices import add_car, put_price
from test_unknown_plates import ENERGY, STRANGER, fill
from test_upload import auth, make_owner, post

PLATE_NEAR = "KA01AA0002"
AS_OF = "2026-12-01"


def held_fill(client, vid, quantity=90, day=5):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).first()
        car = s.get(Vehicle, vid)
        car.capacity_qty = 40
        add_event(s, owner, car, datetime(2026, 11, day, 12), quantity, full=False)
        s.commit()
    assert client.post("/rebuild", headers={"Authorization": "Bearer token-a"}).status_code == 200


def near_match(client, auth):
    body = post(
        client, auth, "trips", TRIPS + f"{PLATE_NEAR},2026-11-01T09:00:00,2026-11-01T10:00:00,20,gps\n"
    ).json()
    assert body["held"] == 1


def waiting(client, auth, as_of=AS_OF):
    return report(client, auth, as_of=as_of)["headline"]["waiting_for_you"]


def fleet(client, auth):
    vid, upload = scene(client, auth)
    held_fill(client, vid)
    near_match(client, auth)
    return vid, upload


def set_first_seen(client, kind, days_ago_from):
    with client.session_factory() as s:
        for mark in s.scalars(select(HoldMark).where(HoldMark.kind == kind)):
            mark.first_seen_on = days_ago_from
        s.commit()


def test_cg_today_the_report_names_the_kinds_bulk_actions_and_figures(client, auth):
    fleet(client, auth)
    body = waiting(client, auth)
    assert body["total"] == 22
    assert {i["kind"]: i["count"] for i in body["items"]} == {
        "fills_held": 1,
        "registration_matches": 1,
        "row_conflicts": 20,
    }


def test_1_twenty_conflicts_one_held_fill_one_match_are_22_items_and_3_decisions(client, auth):
    vid, upload = fleet(client, auth)
    body = waiting(client, auth)
    assert body["total"] == 22 and body["decisions"] == 3 and body["text"] == "22 items, 3 decisions"
    assert body["period_text"] == "all dates, as of now"
    group = [e for e in body["ordered"] if e["kind"] == "row_conflicts"]
    assert len(group) == 1 and group[0]["members"] == 20 and group[0]["group"].startswith("conflict:")
    done = client.post(
        "/row-conflicts/bulk/use", json={**group_body(upload), "note": "the platform log says 80"}, headers=auth
    )
    assert done.status_code == 200
    after = waiting(client, auth)
    assert after["text"] == "2 items, 2 decisions" and after["total"] == 2 and after["decisions"] == 2


def test_2_without_a_price_the_older_item_ranks_first_and_with_a_price_the_value_does(client, auth):
    vid, upload = fleet(client, auth)
    set_first_seen(client, "conflict", date(2026, 11, 10))
    set_first_seen(client, "fill", date(2026, 11, 28))
    body = waiting(client, auth)
    assert [e["kind"] for e in body["ordered"]][0] == "row_conflicts"
    assert body["ordered"][0]["age_days"] == 21 and body["ordered"][0]["value"] is None
    assert all(e["value"] is None for e in body["ordered"])
    put = client.post(
        "/prices",
        json={"energy_type": "petrol", "price_per_unit": 100.0, "currency": "INR", "effective_from": "2026-10-01"},
        headers=auth,
    )
    assert put.status_code == 201
    priced = waiting(client, auth)["ordered"]
    assert priced[0]["kind"] == "fills_held" and priced[0]["value"]["amount"] == 9000.0
    assert priced[0]["value"]["currency"] == "INR" and priced[0]["value"]["shown"] == "9000.00"
    assert [e["rank"] for e in priced] == [1, 2, 3] and all(e["first"] for e in priced)
    assert priced[1]["kind"] == "row_conflicts"


def test_3_a_litre_fill_and_a_kwh_fill_keep_their_own_units_and_are_never_summed(client, auth):
    vid, upload = fleet(client, auth)
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).first()
        ev_car = add_car(s, owner, "KA01EV0001", energy_type="ev", efficiency=6)
        ev_car.capacity_qty = 50
        add_event(s, owner, ev_car, datetime(2026, 11, 6, 12), 120, full=False, etype="ev", unit="kWh")
        s.commit()
    assert client.post("/rebuild", headers=auth).status_code == 200
    fills = [e for e in waiting(client, auth)["ordered"] if e["kind"] == "fills_held"]
    assert len(fills) == 2
    units = {e["unjudged"][0]["unit"]: e["unjudged"][0]["qty"] for e in fills}
    assert units == {"litre": 90, "kWh": 120}
    assert all(len(e["unjudged"]) == 1 for e in fills)
    assert {e["registration"] for e in fills} == {"KA01AA0001", "KA01EV0001"}


def test_4_an_item_without_a_figure_has_unjudged_null_and_is_ordered_by_age(client, auth):
    vid, upload = fleet(client, auth)
    match = [e for e in waiting(client, auth)["ordered"] if e["kind"] == "registration_matches"][0]
    assert match["unjudged"] is None and match["value"] is None and match["age_days"] is not None
    conflict = [e for e in waiting(client, auth)["ordered"] if e["kind"] == "row_conflicts"][0]
    assert conflict["unjudged"] is None


def test_5_every_item_appears_once_and_groups_replace_their_members(client, auth):
    fleet(client, auth)
    body = waiting(client, auth)
    assert sum(e["members"] for e in body["ordered"]) == body["total"]
    groups = [e for e in body["ordered"] if e["members"] > 1]
    assert len(body["ordered"]) == body["total"] - sum(e["members"] for e in groups) + len(groups)
    assert [e["rank"] for e in body["ordered"]] == list(range(1, len(body["ordered"]) + 1))
    assert len({(e["kind"], e["group"], e["text"]) for e in body["ordered"]}) == len(body["ordered"])


def test_5b_more_than_three_entries_print_three_first_and_none_is_dropped(client, auth):
    vid, upload = fleet(client, auth)
    post(client, auth, "energy", ENERGY + fill())
    body = waiting(client, auth)
    assert body["decisions"] == 4 and len(body["ordered"]) == 4
    assert [e["first"] for e in body["ordered"]] == [True, True, True, False]


def test_6_a_retired_car_with_later_rows_and_an_open_unknown_plate_count_once_each(client, auth):
    retired_scene(client, auth)
    retired_rows(client, auth)
    post(client, auth, "energy", ENERGY + fill())
    body = waiting(client, auth, as_of="2026-11-30")
    assert {i["kind"]: i["count"] for i in body["items"]} == {"after_retirement": 1, "unknown_plates": 1}
    assert body["text"] == "2 items, 2 decisions" and len(body["ordered"]) == 2


def test_7_total_and_items_keep_their_old_shape_and_a_single_item_reads_in_the_singular(client, auth):
    assert count_text(1, 1) == "1 item, 1 decision"
    assert count_text(0, 0) == "0 items, 0 decisions"
    assert count_text(22, 3) == "22 items, 3 decisions"
    empty = report(client, auth)["headline"]["waiting_for_you"]
    assert empty["total"] == 0 and empty["items"] == [] and empty["ordered"] == []
    assert empty["text"] == "0 items, 0 decisions" and empty["decisions"] == 0


def test_8_another_owner_sees_none_and_reads_write_nothing(client, auth):
    fleet(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    theirs = report(client, other)["headline"]["waiting_for_you"]
    assert theirs["total"] == 0 and theirs["ordered"] == []
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (HoldMark, DecisionLog, EnergyEvent)]
    waiting(client, auth)
    waiting(client, auth, as_of="2027-01-01")
    with client.session_factory() as s:
        after = [s.scalar(select(func.count()).select_from(t)) for t in (HoldMark, DecisionLog, EnergyEvent)]
    assert before == after


def test_9_a_price_in_another_unit_gives_no_value(client, auth):
    vid, upload = fleet(client, auth)
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).first()
        put_price(s, owner, energy_type="diesel", price=90.0)
        s.commit()
    assert all(e["value"] is None for e in waiting(client, auth)["ordered"])
