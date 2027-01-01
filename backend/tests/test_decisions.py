import json
from datetime import datetime

import pytest
from sqlalchemy import func, select

from app.main import app
from app.models import DecisionLog, GpsTrip, TripReview
from app.services import decisions
from test_checked import persistent, seed_car_api
from test_energy import i4_car, i4_fills, typo_car
from test_fill_time import scene as fill_scene
from test_lapse import confirm as confirm_ratio
from test_notes import big_fill_sixty, capacity_car, pending_match
from test_ratio import noisy
from test_readings import scene as reading_scene
from test_report import build, report
from test_resolution import set_resolution
from test_summary import summary
from test_trips import fast, trip_id
from test_upload import auth, make_owner

MODULES = (
    "app.routers.trips",
    "app.routers.energy",
    "app.routers.readings",
    "app.routers.flags",
    "app.routers.matches",
    "app.routers.vehicles",
)


class Clock:
    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch
        self.value = datetime(2026, 12, 2, 9)
        for name in MODULES:
            monkeypatch.setattr(f"{name}.now_ist", lambda: self.value)

    def set(self, value):
        self.value = value


@pytest.fixture()
def clock(monkeypatch):
    return Clock(monkeypatch)


def log(client):
    with client.session_factory() as s:
        return list(
            s.scalars(
                select(DecisionLog).where(DecisionLog.kind != "source_recorded").order_by(DecisionLog.id)
            )
        )


def listing(client, auth, **params):
    response = client.get("/fleet/decisions", params=params, headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def test_al1_excluding_a_412_km_trip_writes_one_entry_with_its_effect_and_the_week_counts_it(client, auth, clock):
    build(client, [("OOOOO", fast(km=412))])
    trip = trip_id_for(client, 412)
    assert client.post(f"/trips/{trip}/review", json={"status": "excluded", "note": "checked"}, headers=auth).status_code == 200
    rows = log(client)
    assert len(rows) == 1
    entry = rows[0]
    assert entry.kind == "trip_review" and entry.choice == "excluded" and entry.leaves_evidence_out is True
    assert entry.effect["distance_km"] == 412 and entry.effect["held_days"] == 1
    assert entry.effect["held_from"] == "2026-11-02" and entry.effect["odometer_km"] == 100.0
    assert entry.item_kind == "trip" and entry.item_id == trip and entry.item_date.isoformat() == "2026-11-02"
    body = listing(client, auth, start="2026-12-01", end="2026-12-31")
    text = body["cars"][0]["decisions"][0]["text"]
    assert text.startswith("Left out 412 km of trips on 2026-11-02 (trip 10:00 to 10:20; held 2026-11-02).")
    assert text.endswith("Note: checked")
    headline = report(client, auth, end="2026-12-02", as_of="2026-12-02")["headline"]["decisions"]
    assert headline["week_count"] == 1 and headline["leaving_evidence_out"] == 1
    assert [c["count"] for c in headline["cars"]] == [1]


def trip_id_for(client, km):
    with client.session_factory() as s:
        return s.scalars(select(GpsTrip).where(GpsTrip.distance_km == km)).one().id


def test_al2_deciding_the_same_trip_again_adds_an_entry_that_reverses_the_first(client, auth, clock):
    build(client, [("OOOOO", fast(km=412))])
    trip = trip_id_for(client, 412)
    client.post(f"/trips/{trip}/review", json={"status": "excluded", "note": "meter fault"}, headers=auth)
    clock.set(datetime(2026, 12, 3, 9))
    client.post(f"/trips/{trip}/review", json={"status": "confirmed"}, headers=auth)
    first, second = log(client)
    assert second.reverses_id == first.id and first.reverses_id is None
    body = listing(client, auth, start="2026-12-01", end="2026-12-31")
    rows = body["cars"][0]["decisions"]
    assert [r["id"] for r in rows] == [second.id, first.id]
    assert rows[1]["reversed_by_id"] == second.id and rows[1]["reversed_on"] == "2026-12-03"
    assert rows[0]["reversed_by_id"] is None and rows[0]["reverses_id"] == first.id
    assert "Note: meter fault" in rows[1]["text"]
    clock.set(datetime(2026, 12, 4, 9))
    client.post(f"/trips/{trip}/review", json={"status": "confirmed"}, headers=auth)
    third = log(client)[2]
    assert third.reverses_id is None


def exclude_a_trip(client, auth, clock, when=None):
    build(client, [("OOOOO", fast(km=412))])
    if when:
        clock.set(when)
    trip = trip_id_for(client, 412)
    assert client.post(f"/trips/{trip}/review", json={"status": "excluded", "note": "checked"}, headers=auth).status_code == 200


WRITE_ROUTES = {
    ("POST", "/uploads/{kind}"),
    ("POST", "/rebuild"),
    ("POST", "/settings/preview"),
    ("POST", "/prices"),
    ("DELETE", "/prices/{price_id}"),
    ("POST", "/vehicles/{vehicle_id}/retire"),
    ("DELETE", "/vehicles/{vehicle_id}/retire"),
}


def write_routes():
    found = set()
    for path, methods in app.openapi()["paths"].items():
        for method in methods:
            if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
                found.add((method.upper(), path))
    return found


def test_al3_every_write_route_is_a_registered_decision_or_a_known_non_decision():
    known = set(decisions.DECISION_ENDPOINTS) | WRITE_ROUTES | decisions.NOT_DECISIONS
    assert write_routes() <= known
    assert set(decisions.DECISION_ENDPOINTS) <= write_routes()


def only_entry(client, kind, count=1):
    rows = log(client)
    assert len(rows) == count and rows[-1].kind == kind
    return rows[-1]


def test_al3_trip_fill_and_reading_endpoints_each_write_one_entry(client, auth):
    build(client, [("OOOOO", fast(km=412))])
    client.post(f"/trips/{trip_id_for(client, 412)}/review", json={"status": "confirmed"}, headers=auth)
    only_entry(client, "trip_review")


def test_al3_fill_review_writes_one_entry(client, auth):
    capacity_car(client, auth, corrected=35)
    entry = only_entry(client, "fill_review")
    assert entry.choice == "corrected" and entry.effect["quantity"] == 60 and entry.effect["corrected_quantity"] == 35
    assert entry.effect["unit"] == "litre" and entry.leaves_evidence_out is True


def test_al3_fill_odometer_and_time_endpoints_write_one_entry_each(client, auth):
    car_id, event_id = typo_car(client)
    assert client.post(f"/energy-events/{event_id}/odometer", json={"status": "corrected", "reading_km": 50060, "note": "checked"}, headers=auth).status_code == 200
    entry = only_entry(client, "fill_odometer_review")
    assert entry.effect["stated_km"] == 5060 and entry.effect["corrected_km"] == 50060


def test_al3_fill_time_writes_one_entry(client, auth):
    event = fill_scene(client, auth, "10:30:00")
    assert client.post(f"/energy-events/{event}/time", json={"status": "confirmed"}, headers=auth).status_code == 200
    entry = only_entry(client, "fill_time_review")
    assert entry.effect["occurred_at"] == "2026-11-04T10:30:00" and entry.effect["corrected_at"] is None


def test_al3_reading_review_writes_one_entry(client, auth):
    car_id, ids = reading_scene(client, [1000, 1020, 1200], [100, 100])
    assert client.post(f"/odometer-readings/{ids[1]}/review", json={"status": "confirmed"}, headers=auth).status_code == 200
    entry = only_entry(client, "reading_review")
    assert entry.effect["reading_km"] == 1020 and entry.vehicle_id == car_id


def test_al3_registration_endpoints_write_one_entry_per_match(client, auth):
    pending_match(client, auth)
    match = report(client, auth)["checks"]["registration_matches_held"][0]["match_id"]
    assert client.post(f"/registration-matches/{match}", json={"decision": "different_car"}, headers=auth).status_code == 200
    entry = only_entry(client, "registration_match")
    assert entry.choice == "different_car" and entry.effect["rows_held"] == 1


def test_al3_the_bulk_registration_decision_writes_one_entry_per_match(client, auth):
    pending_match(client, auth)
    done = client.post("/registration-matches/decide", json={"decision": "different_car"}, headers=auth).json()
    assert len(done["decided"]) == 1
    only_entry(client, "registration_match")


def test_al3_flag_check_writes_one_entry_that_leaves_evidence_out(client, auth, clock):
    seed_car_api(client, "GGGGGG")
    flag = persistent(client, auth)[0]
    assert client.post(f"/flags/{flag['id']}/check", json={"note": "asked the manager"}, headers=auth).status_code == 200
    entry = only_entry(client, "flag_checked")
    assert entry.leaves_evidence_out is True and entry.effect["unexplained_km"] == 72.0
    assert entry.effect["flag_kind"] == "distance_persistent" and entry.note == "asked the manager"
    text = listing(client, auth, start="2026-12-01", end="2026-12-31")["cars"][0]["decisions"][0]["text"]
    assert text.startswith("Marked a flag checked: 72.0 km unexplained through 2026-11-06.")
    assert text.endswith("Note: asked the manager")


def test_al3_ratio_endpoints_write_one_entry_each_and_removal_reverses_the_confirmation(client, auth):
    car_id = confirm_ratio(client, auth, noisy(27))
    confirmed = only_entry(client, "ratio_confirmed")
    assert confirmed.leaves_evidence_out is True and confirmed.effect["ratio"] > 0
    assert confirmed.effect["ignored_km_per_week"] is not None
    assert client.delete(f"/vehicles/{car_id}/steady-ratio", headers=auth).status_code == 200
    removed = only_entry(client, "ratio_removed", 2)
    assert removed.reverses_id == confirmed.id and removed.leaves_evidence_out is False


def test_al3_baseline_endpoints_write_one_entry_each(client, auth):
    car_id = i4_car(client)
    i4_fills(client, car_id, 13.0)
    assert client.post(f"/vehicles/{car_id}/baseline/confirm", json={"note": "old car"}, headers=auth).status_code == 200
    confirmed = only_entry(client, "baseline_confirmed")
    assert confirmed.effect["efficiency_unit"] == "km/l" and confirmed.note == "old car"
    assert client.delete(f"/vehicles/{car_id}/baseline", headers=auth).status_code == 200
    removed = only_entry(client, "baseline_removed", 2)
    assert removed.reverses_id == confirmed.id


def test_al3_a_patch_that_changes_the_resolution_writes_one_entry_and_another_field_none(client, auth):
    ids = build(client, ["OOOOOO"])
    assert client.patch(f"/vehicles/{ids[0]}", json={"capacity_qty": 40}, headers=auth).status_code == 200
    assert [e.kind for e in log(client)] == ["car_fact_changed"]
    assert set_resolution(client, auth, ids[0], 10).status_code == 200
    recorded = only_entry(client, "resolution_recorded", 2)
    assert recorded.choice == "recorded" and recorded.leaves_evidence_out is True
    assert set_resolution(client, auth, ids[0], 10).status_code == 200
    assert len(log(client)) == 2
    assert set_resolution(client, auth, ids[0], None).status_code == 200
    cleared = only_entry(client, "resolution_recorded", 3)
    assert cleared.choice == "cleared" and cleared.reverses_id == recorded.id and cleared.leaves_evidence_out is False


def test_al4_a_failed_log_write_rolls_the_decision_back(client, auth, monkeypatch):
    build(client, [("OOOOO", fast(km=412))])
    trip = trip_id_for(client, 412)

    def broken(*args, **kwargs):
        raise RuntimeError("log unavailable")

    monkeypatch.setattr(decisions, "record", broken)
    with pytest.raises(RuntimeError):
        client.post(f"/trips/{trip}/review", json={"status": "excluded", "note": "checked"}, headers=auth)
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(TripReview)) == 0
    assert log(client) == []


def test_al5_a_rebuild_and_a_dry_run_leave_the_log_unchanged_and_nothing_deletes_it(client, auth, clock):
    exclude_a_trip(client, auth, clock)
    before = [(r.id, r.kind, r.effect, r.decided_at) for r in log(client)]
    assert client.post("/rebuild", headers=auth).status_code == 200
    assert client.post("/settings/preview", json={"persistence_days": 4}, headers=auth).status_code == 200
    assert [(r.id, r.kind, r.effect, r.decided_at) for r in log(client)] == before
    for method, path in write_routes():
        assert "decision" not in path
    assert client.delete("/fleet/decisions", headers=auth).status_code == 405
    assert client.put("/fleet/decisions", headers=auth).status_code == 405


def test_al6_the_period_follows_the_day_of_the_decision_not_the_day_of_the_item(client, auth, clock):
    exclude_a_trip(client, auth, clock, datetime(2026, 12, 20, 9))
    december = listing(client, auth, start="2026-12-01", end="2026-12-31")
    assert december["totals"]["count"] == 1
    row = december["cars"][0]["decisions"][0]
    assert row["item_date"] == "2026-11-02"
    assert "Decided on 2026-12-20; the item is dated 2026-11-02." in row["text"]
    november = listing(client, auth, start="2026-11-01", end="2026-11-30")
    assert november["cars"] == [] and november["totals"]["count"] == 0


def test_al6_the_period_rules_are_those_of_the_summary(client, auth, clock):
    exclude_a_trip(client, auth, clock, datetime(2026, 12, 2, 9))
    assert listing(client, auth)["period"] == "week"
    assert client.get("/fleet/decisions", params={"period": "year"}, headers=auth).status_code == 422
    assert client.get("/fleet/decisions", params={"period": "month", "start": "2026-12-01", "end": "2026-12-02"}, headers=auth).status_code == 422
    assert client.get("/fleet/decisions", params={"period": "last_month", "start": "2026-12-01"}, headers=auth).status_code == 422
    assert client.get("/fleet/decisions", params={"start": "2026-12-05", "end": "2026-12-01"}, headers=auth).status_code == 422
    assert listing(client, auth, period="last_month")["period"] == "last_month"


def test_al7_two_owners_see_only_their_own_and_a_foreign_car_is_404(client, auth, clock):
    exclude_a_trip(client, auth, clock)
    other = make_owner(client, "B Cabs", "token-b")
    assert listing(client, other, start="2026-12-01", end="2026-12-31")["cars"] == []
    with client.session_factory() as s:
        car_id = s.scalars(select(DecisionLog.vehicle_id)).first()
    assert client.get("/fleet/decisions", params={"vehicle_id": car_id}, headers=other).status_code == 404
    mine = listing(client, auth, start="2026-12-01", end="2026-12-31", vehicle_id=car_id)
    assert mine["totals"]["count"] == 1
    theirs = report(client, other)["headline"]["decisions"]
    assert (theirs["week_count"], theirs["leaving_evidence_out"], theirs["cars"]) == (0, 0, [])


def test_al8_reads_write_nothing_and_no_key_says_driver(client, auth, clock):
    exclude_a_trip(client, auth, clock)
    before = len(log(client))
    body = listing(client, auth, start="2026-12-01", end="2026-12-31")
    report(client, auth, end="2026-12-02")
    summary(client, auth)
    assert len(log(client)) == before
    assert "driver" not in json.dumps(body).lower()
    assert "cannot tell who used it" in body["note"]


def test_al9_recording_a_100_km_resolution_writes_the_figures_of_the_allowance(client, auth):
    ids = build(client, ["OOOOOO"])
    body = set_resolution(client, auth, ids[0], 100).json()
    entry = only_entry(client, "resolution_recorded")
    assert entry.effect["ignored_km_per_week"] == body["resolution_effect"]["ignored_km_per_week"]
    assert entry.effect["step_km"] == 100 and entry.effect["allowed_km_per_reading"] == 1.0


def test_al_the_summary_counts_decisions_per_car_for_its_period(client, auth, clock):
    exclude_a_trip(client, auth, clock, datetime(2026, 11, 5, 20))
    client.post(f"/trips/{trip_id_for(client, 412)}/review", json={"status": "confirmed", "note": "checked"}, headers=auth)
    cars = summary(client, auth)["cars"]
    assert cars[0]["decisions"] == {"count": 2, "leaving_evidence_out": 1, "without_note": 0}
    october = summary(client, auth, start="2026-10-01", end="2026-10-31")["cars"]
    assert [c["decisions"]["count"] for c in october] == [0]


def test_al_the_headline_is_zero_with_no_decisions(client, auth):
    build(client, ["OOO"])
    empty = report(client, auth)["headline"]["decisions"]
    assert (empty["week_count"], empty["leaving_evidence_out"], empty["cars"]) == (0, 0, [])


def _entry(kind, choice, effect, item_date=None, decided=datetime(2026, 12, 2, 9)):
    from types import SimpleNamespace

    return SimpleNamespace(
        kind=kind, choice=choice, effect=effect, item_date=item_date, decided_at=decided, note="n"
    )


def test_bz_dec1_computed_figures_follow_the_display_rule_in_new_entries():
    new = {"figure_rule": decisions.FIGURE_RULE}
    text = decisions.decision_text(_entry("flag_checked", "checked", {**new, "unexplained_km": 12.345, "checked_through": "2026-11-06"}))
    assert text.startswith("Marked a flag checked: 12.3 km unexplained through 2026-11-06.")
    text = decisions.decision_text(
        _entry("flag_checked", "checked", {**new, "unexplained_km": None, "unexplained_energy": 42, "energy_unit": "litre", "checked_through": "2026-11-06"})
    )
    assert "42.00 litre unexplained" in text


def test_bz_dec2_ratio_and_ignored_km_use_one_place():
    new = {"figure_rule": decisions.FIGURE_RULE}
    text = decisions.decision_text(_entry("ratio_confirmed", "confirmed", {**new, "ratio_pct": 37.04, "ignored_km_per_week": 88.26}))
    assert text.startswith("Confirmed a steady ratio of 37.0 percent, which takes off about 88.3 km a week.")


def test_bz_dec3_typed_figures_print_as_typed():
    new = {"figure_rule": decisions.FIGURE_RULE}
    effect = {**new, "recorded_at": "2026-11-02T08:00", "reading_km": 150000.5, "corrected_km": 150001.25}
    text = decisions.decision_text(_entry("reading_review", "corrected", effect))
    assert "from 150000.5 km to 150001.25 km" in text


def test_bz_dec4_a_car_fact_edit_prints_a_released_fill_as_a_quantity(client, auth):
    from test_car_facts import held_car, patch

    vid = held_car(client, auth)
    assert patch(client, auth, vid, capacity_qty=60.25, note="the manual says so").status_code == 200
    with client.session_factory() as s:
        entry = s.scalars(select(DecisionLog).where(DecisionLog.kind == "car_fact_changed")).all()[-1]
    assert "from 40 litre to 60.25 litre" in entry.effect["text"] and "55.00 litre" in entry.effect["text"]


def test_bz_dec5_speed_over_the_limit_is_the_only_speed_printed(client, auth):
    from test_trips import build, fast

    build(client, [("OOOOO", fast())])
    rows = report(client, auth)["checks"]["implausible_trips"]
    assert len(rows) == 1 and "km per hour limit" in rows[0]["text"]


def test_bz_dec6_entries_written_before_the_change_read_as_before():
    old = {"unexplained_km": 12.345, "checked_through": "2026-11-06"}
    text = decisions.decision_text(_entry("flag_checked", "checked", old))
    assert text.startswith("Marked a flag checked: 12.35 km unexplained")


def test_bz_dec7_the_two_helpers_are_the_only_formatters():
    import inspect

    from app.services import car_facts

    for module in (decisions, car_facts):
        source = inspect.getsource(module)
        assert "def plain" not in source and "def _num" not in source
    assert "exact" in inspect.getsource(car_facts) and "shown" in inspect.getsource(car_facts)
