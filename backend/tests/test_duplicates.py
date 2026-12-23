from datetime import datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import func, select

from app.config import Settings
from app.engine.duplicates import check_duplicate_fills
from app.models import EnergyEvent, EnergyEventResult, EnergyWindow, Flag, HoldMark
from test_energy import add_event
from test_flagging import numbers
from test_report import build, report
from test_summary import summary
from test_upload import auth, make_owner

NOON = datetime(2026, 11, 2, 12)


def event(i, hours=0, qty=30.0, source="pump", unit="litre", etype="petrol"):
    return SimpleNamespace(
        id=i, occurred_at=NOON + timedelta(hours=hours), quantity=qty, source=source, unit=unit,
        energy_type=etype,
    )


def check(*events, reviews=()):
    return check_duplicate_fills(list(events), Settings(), reviews)


def test_ae2_two_feeds_three_hours_apart_hold_the_later_one():
    assert check(event(1), event(2, hours=3, qty=30.6, source="card")) == {2: 1}


def test_ae2_the_same_source_seven_hours_or_a_bigger_difference_does_not():
    assert check(event(1), event(2, hours=3)) == {}
    assert check(event(1), event(2, hours=7, source="card")) == {}
    assert check(event(1), event(2, hours=3, qty=33, source="card")) == {}


def test_ae2_a_tie_holds_the_higher_id_and_a_chain_never_holds_the_first():
    assert check(event(2, source="card"), event(1)) == {2: 1}
    chain = check(event(1), event(2, hours=1, source="card"), event(3, hours=2, source="pump"))
    assert chain == {2: 1, 3: 2}


def test_ae2_different_types_and_units_are_never_compared_and_reviewed_is_never_held():
    assert check(event(1), event(2, source="card", etype="diesel")) == {}
    assert check(event(1), event(2, source="card", unit="kg")) == {}
    reviewed = SimpleNamespace(energy_event_id=2, status="confirmed", corrected_quantity=None)
    assert check(event(1), event(2, source="card"), reviews=[reviewed]) == {}


def pair(session, owner, car, capacity=None):
    car.capacity_qty = capacity
    add_event(session, owner, car, datetime(2026, 11, 1, 20), 30, odo=1100)
    add_event(session, owner, car, datetime(2026, 11, 4, 9), 30, odo=1400)
    add_event(session, owner, car, datetime(2026, 11, 4, 12), 30.5, odo=1400).source = "card"


def pair_under_capacity(session, owner, car):
    pair(session, owner, car, capacity=40)


def results(client):
    with client.session_factory() as s:
        return {
            r.energy_event_id: (r.held, r.held_reason)
            for r in s.scalars(select(EnergyEventResult))
        }


def later_id(client):
    with client.session_factory() as s:
        return s.scalars(select(EnergyEvent).where(EnergyEvent.source == "card")).one().id


def used(client):
    with client.session_factory() as s:
        return sum(w.used_qty for w in s.scalars(select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None))))


def test_ae2_a_duplicate_is_listed_with_both_rows_and_raises_no_flag(client, auth):
    build(client, [("OOOOO", pair_under_capacity)])
    later = later_id(client)
    assert results(client)[later] == (True, "possible_duplicate")
    row = report(client, auth)["checks"]["fills_held"][0]
    assert row["event_id"] == later and row["source"] == "card"
    assert row["duplicate_of"]["source"] == "manual" and row["duplicate_of"]["quantity"] == 30
    assert "from card" in row["text"] and "from manual" in row["text"]
    assert numbers(row["text"]) <= {30.5, 30.0, 2026.0, 11.0, 4.0, 9.0, 12.0, 0.0}
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Flag).where(Flag.kind == "energy_event_held")) == 0
        assert [m.kind for m in s.scalars(select(HoldMark))] == ["fill"]
    assert used(client) == 30


def test_ae2_keep_both_releases_it_for_good(client, auth):
    build(client, [("OOOOO", pair)])
    later = later_id(client)
    ok = client.post(f"/energy-events/{later}/review", json={"status": "confirmed"}, headers=auth)
    assert ok.status_code == 200
    assert client.post("/rebuild", headers=auth).status_code == 200
    assert results(client)[later] == (False, None)
    assert report(client, auth)["checks"]["fills_held"] == []
    assert used(client) == 60.5


def test_ae2_leave_it_out_keeps_the_row_out_of_used_and_counts_it_as_held_in_recorded(client, auth):
    build(client, [("OOOOO", pair_under_capacity)])
    later = later_id(client)
    ok = client.post(f"/energy-events/{later}/review", json={"status": "excluded", "note": "checked"}, headers=auth)
    assert ok.status_code == 200 and ok.json()["status"] == "excluded"
    assert results(client)[later] == (True, "left_out")
    body = report(client, auth)
    assert body["checks"]["fills_held"] == [] and body["headline"]["waiting_for_you"]["total"] == 0
    assert used(client) == 30
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(EnergyEvent)) == 3
        assert s.scalar(select(func.count()).select_from(HoldMark)) == 0
    car = summary(client, auth, start="2026-11-01", end="2026-11-10")["cars"][0]
    assert car["recorded"][0]["held_events"] == 1 and car["recorded"][0]["held_quantity"] == 30.5
    assert car["recorded"][0]["quantity"] == 90.5 and car["events_held"] == 0


def test_ae2_leaving_out_a_capacity_hold_is_refused_and_owners_are_apart(client, auth):
    def big(session, owner, car):
        car.capacity_qty = 40
        add_event(session, owner, car, datetime(2026, 11, 2, 20), 90, odo=1200)

    build(client, [("OOOO", big)])
    event_id = report(client, auth)["checks"]["fills_held"][0]["event_id"]
    refused = client.post(f"/energy-events/{event_id}/review", json={"status": "excluded", "note": "checked"}, headers=auth)
    assert refused.status_code == 422
    other = make_owner(client, "B Cabs", "token-b")
    theirs = client.post(f"/energy-events/{event_id}/review", json={"status": "excluded", "note": "checked"}, headers=other)
    assert theirs.status_code == 404


def test_ae2_a_duplicate_close_in_time_does_not_make_the_first_fill_over_capacity(client, auth):
    def close(session, owner, car):
        car.capacity_qty = 40
        add_event(session, owner, car, datetime(2026, 11, 4, 9), 30, odo=1400)
        add_event(session, owner, car, datetime(2026, 11, 4, 9, 10), 30, odo=1400).source = "card"

    build(client, [("OOOOO", close)])
    assert sorted(results(client).values(), key=str) == [(False, None), (True, "possible_duplicate")]


def test_ae2_the_settings_have_ranges(client, auth):
    for key, bad in (("dup_fill_hours", 0), ("dup_fill_hours", 49), ("dup_fill_share", 0.6)):
        assert client.put("/settings", json={key: bad}, headers=auth).status_code == 422
