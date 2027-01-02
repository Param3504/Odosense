from datetime import datetime, timedelta

from sqlalchemy import select

from app.models import Flag, Owner, SteadyRatioConfirmation, Vehicle
from app.timeutil import now_ist
from test_flagging import START, fact_numbers, numbers
from test_ratio import EARLY, add_days, api_car, days_of, noisy, rebuild_at, set_confirmed_at, steady_of
from test_upload import auth, make_owner

CONFIRMED = datetime(2026, 12, 1, 9)


def confirm(client, auth, gps, **kwargs):
    car_id = api_car(client, gps, **kwargs)
    assert client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth).status_code == 200
    return car_id


def lapse_row(client, car_id):
    with client.session_factory() as s:
        row = s.scalars(select(SteadyRatioConfirmation).where(SteadyRatioConfirmation.vehicle_id == car_id)).one()
        return row.lapsed_at, row.lapse_reason


def leak_on_top(client, car_id, days=3):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = s.get(Vehicle, car_id)
        add_days(s, owner, car, [60.0] * days, start=START + timedelta(days=27), first=3700.0, baseline=False)
        s.commit()


def live_flags(client, auth, car_id):
    rows = client.get("/flags", params={"vehicle_id": car_id}, headers=auth).json()
    return [f for f in rows if f["status"] != "withdrawn"]


def test_k2_the_ratio_applies_through_the_grace_and_stops_at_its_end(client, auth):
    car_id = confirm(client, auth, noisy(27))
    leak_on_top(client, car_id)
    set_confirmed_at(client, car_id, CONFIRMED)
    rebuild_at(client, car_id, CONFIRMED + timedelta(days=59))
    body = steady_of(client, auth, car_id)
    assert body["review_state"] == "ok" and body["applying"] is True and body["lapses_on"] is None
    rebuild_at(client, car_id, CONFIRMED + timedelta(days=60))
    body = steady_of(client, auth, car_id)
    assert body["review_state"] == "due" and body["applying"] is True
    assert body["lapses_on"] == (CONFIRMED + timedelta(days=74)).date().isoformat()
    assert all(r["steady_ratio"] is not None for r in days_of(client, auth, car_id))
    flag = live_flags(client, auth, car_id)[0]
    assert f"stops applying on {body['lapses_on']}" in flag["explanation"]
    detail = client.get(f"/flags/{flag['id']}", headers=auth).json()
    assert detail["facts"]["steady_ratio_lapses_on"] == body["lapses_on"]
    assert numbers(detail["explanation"]) <= fact_numbers(detail["facts"])
    rebuild_at(client, car_id, CONFIRMED + timedelta(days=73))
    body = steady_of(client, auth, car_id)
    assert body["review_state"] == "due" and body["applying"] is True and body["lapsed_at"] is None
    rebuild_at(client, car_id, CONFIRMED + timedelta(days=74))
    body = steady_of(client, auth, car_id)
    assert body["review_state"] == "overdue" and body["applying"] is False and body["lapses_on"] is None
    assert body["lapse_reason"] == "review_overdue" and body["lapsed_at"] is not None
    assert body["ignored_km_week"] == 84.0
    assert all(r["steady_ratio"] is None for r in days_of(client, auth, car_id))
    flag = live_flags(client, auth, car_id)[0]
    detail = client.get(f"/flags/{flag['id']}", headers=auth).json()
    assert "was taking off about 84.0 km a week" in detail["explanation"]
    assert "Judged after taking off" not in detail["explanation"]
    assert numbers(detail["explanation"]) <= fact_numbers(detail["facts"])


def test_k2_flags_that_the_ratio_hid_return_as_the_same_flag_after_the_lapse(client, auth):
    car_id = api_car(client, [93.0] * 27)
    cumulative = [f for f in live_flags(client, auth, car_id) if f["kind"] == "distance_cumulative"]
    assert len(cumulative) == 1
    first_id = cumulative[0]["id"]
    assert client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth).status_code == 200
    assert [f for f in live_flags(client, auth, car_id) if f["kind"] == "distance_cumulative"] == []
    set_confirmed_at(client, car_id, CONFIRMED)
    rebuild_at(client, car_id, CONFIRMED + timedelta(days=74))
    after = [f for f in live_flags(client, auth, car_id) if f["kind"] == "distance_cumulative"]
    assert len(after) == 1 and after[0]["id"] == first_id and after[0]["raised_times"] == 2
    old = client.get(f"/flags/{first_id}", headers=auth).json()
    assert old["status"] != "withdrawn" and old["withdrawn_at"] is None


def test_k2_review_of_an_overdue_ratio_applies_the_same_figure_again(client, auth):
    car_id = confirm(client, auth, noisy(27))
    assert client.post(f"/vehicles/{car_id}/steady-ratio/review", json={"note": "checked"}, headers=auth).status_code == 409
    set_confirmed_at(client, car_id, now_ist() - timedelta(days=100))
    client.post("/rebuild", headers=auth)
    overdue = steady_of(client, auth, car_id)
    assert overdue["review_state"] == "overdue" and overdue["applying"] is False
    reviewed = client.post(f"/vehicles/{car_id}/steady-ratio/review", json={"note": "checked"}, headers=auth)
    assert reviewed.status_code == 200
    body = reviewed.json()
    assert body["review_state"] == "ok" and body["applying"] is True and body["lapsed_at"] is None
    assert body["reviewed_at"] is not None and body["confirmed_ratio"] == overdue["confirmed_ratio"]
    assert all(r["steady_ratio"] == body["confirmed_ratio"] for r in days_of(client, auth, car_id))
    other = make_owner(client, "B Cabs", "token-b")
    assert client.post(f"/vehicles/{car_id}/steady-ratio/review", json={"note": "checked"}, headers=other).status_code == 404


def test_k2_review_of_an_outside_band_ratio_is_refused(client, auth):
    car_id = confirm(client, auth, noisy(27))
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = s.get(Vehicle, car_id)
        add_days(s, owner, car, [80.0] * 25, start=START + timedelta(days=27), first=3700.0, baseline=False)
        s.commit()
    client.post("/rebuild", headers=auth)
    refused = client.post(f"/vehicles/{car_id}/steady-ratio/review", json={"note": "checked"}, headers=auth)
    assert refused.status_code == 409
    assert refused.json()["detail"]["sentence"].endswith("moved: confirm the new figure or remove the old one. Nothing was changed.")


def test_k2_outside_band_is_immediate_and_sticky_until_the_owner_confirms(client, auth):
    car_id = confirm(client, auth, noisy(27), start=EARLY)
    confirmed_ratio = steady_of(client, auth, car_id)["confirmed_ratio"]
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = s.get(Vehicle, car_id)
        add_days(s, owner, car, [80.0] * 25, start=EARLY + timedelta(days=27), first=3700.0, baseline=False)
        s.commit()
    client.post("/rebuild", headers=auth)
    body = steady_of(client, auth, car_id)
    assert body["review_state"] == "outside_band" and body["applying"] is False
    assert body["lapse_reason"] == "outside_band" and body["lapsed_at"] is not None
    assert body["status"] == "changed" and body["proposed_ratio"] is None
    refused = client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    assert refused.status_code == 409
    assert refused.json()["detail"]["sentence"] == "No proposal to confirm: remove the old figure. Nothing was changed."
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = s.get(Vehicle, car_id)
        add_days(
            s, owner, car, noisy(60), start=EARLY + timedelta(days=52), first=6200.0, baseline=False
        )
        s.commit()
    client.post("/rebuild", headers=auth)
    body = steady_of(client, auth, car_id)
    assert body["status"] == "confirmed" and abs(body["proposed_ratio"] - confirmed_ratio) < 0.02
    assert body["review_state"] == "outside_band" and body["applying"] is False
    assert all(r["steady_ratio"] is None for r in days_of(client, auth, car_id))
    replaced = client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth).json()
    assert replaced["review_state"] == "ok" and replaced["applying"] is True
    assert replaced["lapsed_at"] is None and replaced["lapse_reason"] is None
    assert all(r["steady_ratio"] is not None for r in days_of(client, auth, car_id))


def test_k2_a_lapsed_ratio_with_no_proposal_can_only_be_removed(client, auth):
    car_id = confirm(client, auth, noisy(27))
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = s.get(Vehicle, car_id)
        add_days(s, owner, car, [80.0] * 25, start=START + timedelta(days=27), first=3700.0, baseline=False)
        s.commit()
    client.post("/rebuild", headers=auth)
    assert steady_of(client, auth, car_id)["status"] == "changed"
    removed = client.delete(f"/vehicles/{car_id}/steady-ratio", headers=auth)
    assert removed.status_code == 200 and removed.json()["review_state"] == "none"
    assert removed.json()["applying"] is False


def test_k2_zero_grace_goes_straight_from_ok_to_overdue_and_the_range_is_0_to_90(client, auth):
    car_id = confirm(client, auth, noisy(27))
    assert client.put("/settings", json={"ratio_grace_days": 91}, headers=auth).status_code == 422
    assert client.put("/settings", json={"ratio_grace_days": -1}, headers=auth).status_code == 422
    assert client.put("/settings", json={"ratio_grace_days": 90}, headers=auth).status_code == 200
    assert client.put("/settings", json={"ratio_grace_days": 0}, headers=auth).status_code == 200
    items = {i["key"]: i for i in client.get("/settings", headers=auth).json()}
    assert (items["ratio_grace_days"]["min"], items["ratio_grace_days"]["max"]) == (0, 90)
    set_confirmed_at(client, car_id, CONFIRMED)
    rebuild_at(client, car_id, CONFIRMED + timedelta(days=59))
    assert steady_of(client, auth, car_id)["review_state"] == "ok"
    rebuild_at(client, car_id, CONFIRMED + timedelta(days=60))
    body = steady_of(client, auth, car_id)
    assert body["review_state"] == "overdue" and body["applying"] is False


def test_k2_a_preview_does_not_write_the_lapse_and_a_real_rebuild_writes_it_once(client, auth):
    car_id = confirm(client, auth, noisy(27))
    set_confirmed_at(client, car_id, now_ist() - timedelta(days=65))
    client.post("/rebuild", headers=auth)
    assert steady_of(client, auth, car_id)["review_state"] == "due"
    preview = client.post("/settings/preview", json={"ratio_grace_days": 0}, headers=auth)
    assert preview.status_code == 200
    assert lapse_row(client, car_id) == (None, None)
    assert steady_of(client, auth, car_id)["review_state"] == "due"
    assert client.put("/settings", json={"ratio_grace_days": 0}, headers=auth).status_code == 200
    written, reason = lapse_row(client, car_id)
    assert written is not None and reason == "review_overdue"
    rebuild_at(client, car_id, now_ist() + timedelta(days=10))
    assert lapse_row(client, car_id) == (written, reason)


def test_k2_the_report_lists_due_overdue_and_outside_band_cars_with_the_new_fields(client, auth):
    due = confirm(client, auth, noisy(27))
    overdue = confirm(client, auth, noisy(27), registration="KA01AA0002")
    ok = confirm(client, auth, noisy(27), registration="KA01AA0003")
    set_confirmed_at(client, due, now_ist() - timedelta(days=65))
    set_confirmed_at(client, overdue, now_ist() - timedelta(days=100))
    client.post("/rebuild", headers=auth)
    body = client.get("/fleet/report", headers=auth).json()
    assert sorted(body["checks"]["ratio_reviews_due"]) == sorted([due, overdue])
    cars = {c["vehicle_id"]: c["steady_ratio"] for c in body["cars"]}
    for car_id in (due, overdue, ok):
        assert {"review_state", "applying", "lapses_on", "ignored_km_week", "proposed_ignored_km_week"} <= set(
            cars[car_id]
        )
    assert cars[due]["applying"] is True and cars[due]["lapses_on"] is not None
    assert cars[overdue]["applying"] is False and cars[overdue]["ignored_km_week"] == 84.0
    assert "no longer applies" in cars[overdue]["applied_text"]
    assert cars[ok]["review_state"] == "ok" and cars[ok]["lapses_on"] is None


def test_k2_the_baseline_sentence_says_less_distance_on_the_same_energy():
    from app.engine.explain import baseline_text

    text = baseline_text(
        {
            "state": "worse",
            "worse_share": (15.0 - 13.0) / 15.0,
            "own_efficiency": 13.0,
            "model_efficiency": 15.0,
            "efficiency_unit": "km/l",
            "measure_point": None,
            "confirmed_at": None,
        }
    )
    assert text == (
        "This car has covered about 13.3 percent less distance on the same energy than the model figure "
        "(13.0 against 15.0 km/l)."
    )
    assert numbers(text) == {13.3, 13.0, 15.0}


def test_k2_lapse_columns_exist_and_a_flag_row_is_still_one_row_per_episode(client, auth):
    car_id = confirm(client, auth, noisy(27))
    with client.session_factory() as s:
        row = s.scalars(select(SteadyRatioConfirmation).where(SteadyRatioConfirmation.vehicle_id == car_id)).one()
        assert row.lapsed_at is None and row.lapse_reason is None
        assert s.scalars(select(Flag).where(Flag.vehicle_id == car_id, Flag.status != "withdrawn")).first() is None
