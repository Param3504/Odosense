from datetime import datetime, timedelta

from sqlalchemy import select

from app.models import Flag, Owner, TripSource, Vehicle
from app.services.rebuild import rebuild
from test_flagging import START
from test_ratio import add_days, make_car
from test_upload import auth, make_owner

NOW = datetime(2026, 12, 20, 9)
ODO = 120.0
FIRST = 1000.0


def use_settings(client, auth, **values):
    response = client.put("/settings", json={**values, "note": "checked"}, headers=auth)
    assert response.status_code == 200
    return response


def seed(client, gps, per_day=ODO, owner_name="A Cabs", registration="KA01AA0001"):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner).where(Owner.name == owner_name)).one()
        if s.scalars(select(TripSource).where(TripSource.owner_id == owner.id)).first() is None:
            s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        car = make_car(s, owner, registration)
        add_days(s, owner, car, gps, per_day=per_day, first=FIRST)
        s.commit()
        rebuild(s, owner.id, {car.id}, None, NOW, "data_changed")
        s.commit()
        return car.id


def extend(client, car_id, done, gps, per_day=ODO):
    with client.session_factory() as s:
        car = s.get(Vehicle, car_id)
        owner = s.get(Owner, car.owner_id)
        add_days(
            s,
            owner,
            car,
            gps,
            per_day=per_day,
            start=START + timedelta(days=done),
            first=FIRST + per_day * done,
            baseline=False,
        )
        s.commit()
        rebuild(s, owner.id, {car.id}, None, NOW, "data_changed")
        s.commit()


def flags(client, auth, car_id=None, **params):
    if car_id is not None:
        params["vehicle_id"] = car_id
    response = client.get("/flags", params=params, headers=auth)
    assert response.status_code == 200
    return response.json()


def cumulative(client, auth, car_id):
    rows = [f for f in flags(client, auth, car_id, kind="distance_cumulative") if f["status"] != "withdrawn"]
    assert len(rows) == 1
    return rows[0]


def report(client, auth):
    return client.get("/fleet/report", headers=auth).json()


def drip(days, excess=8.0):
    return [ODO - excess] * days


def test_a_drip_car_is_a_watch_row_and_not_a_flag(client, auth):
    use_settings(client, auth, steady_ratio_days=60)
    car_id = seed(client, drip(10))
    row = cumulative(client, auth, car_id)
    assert row["tier"] == "watch" and row["promoted_at"] is None and row["promotion_reason"] is None
    assert "small gap building up, not yet a flag" in row["explanation"].lower()
    body = report(client, auth)
    car = body["cars"][0]
    assert car["flagged"] is False and car["flags"] == []
    assert body["cars_flagged"] == 0 and body["cars_watched"] == 1
    assert len(car["watch"]) == 1
    entry = car["watch"][0]
    assert entry["unexplained_km"] == row["unexplained_km"] and entry["unexplained_km"] > 0
    assert len(entry["evidence_days"]) >= 6
    assert "small gap building up, not yet a flag" in entry["explanation"].lower()


def test_promotion_on_the_day_the_episode_spans_the_promote_days(client, auth):
    use_settings(client, auth, steady_ratio_days=60)
    car_id = seed(client, drip(25))
    before = cumulative(client, auth, car_id)
    assert before["tier"] == "watch"
    extend(client, car_id, 25, drip(1))
    after = cumulative(client, auth, car_id)
    assert after["id"] == before["id"] and after["tier"] == "flag"
    assert after["promoted_at"] is not None and after["promotion_reason"] == "persisted"
    detail = client.get(f"/flags/{after['id']}", headers=auth).json()
    assert "Raised from a watch after 21 days" in detail["explanation"]
    with client.session_factory() as s:
        stored = s.get(Flag, after["id"])
        assert stored.raised_at == s.get(Flag, before["id"]).raised_at
    body = report(client, auth)
    assert body["cars"][0]["flagged"] is True and body["cars_flagged"] == 1
    assert body["cars"][0]["flags"][0]["kind"] == "distance_cumulative"
    assert body["cars"][0]["watch"] == [] and body["cars_watched"] == 0


def ramp(days, switch, low=7.0, high=11.0):
    return [ODO - (low if i < switch else high) for i in range(days)]


def test_growth_promotes_early_and_a_flat_car_is_not_promoted(client, auth):
    use_settings(client, auth, steady_ratio_days=60)
    growing = seed(client, ramp(20, 10))
    flat = seed(client, drip(20, 8.0), registration="KA01AA0002")
    grew = cumulative(client, auth, growing)
    assert grew["tier"] == "flag" and grew["promotion_reason"] == "grew"
    detail = client.get(f"/flags/{grew['id']}", headers=auth).json()
    assert "Raised from a watch because the gap grew" in detail["explanation"]
    assert cumulative(client, auth, flat)["tier"] == "watch"


def test_an_open_proposal_delays_promotion_until_the_ratio_is_confirmed_or_removed(client, auth):
    steady = [93.0] * 27
    car_id = seed(client, steady, per_day=100.0)
    assert client.get(f"/vehicles/{car_id}/steady-ratio", headers=auth).json()["status"] == "proposed"
    row = cumulative(client, auth, car_id)
    assert row["tier"] == "watch" and "confirm it" in row["explanation"]
    client.post(f"/vehicles/{car_id}/steady-ratio", json={"note": "checked"}, headers=auth)
    rows = flags(client, auth, car_id)
    assert rows and all(f["status"] == "withdrawn" and f["tier"] == "watch" for f in rows)
    assert all(f["withdrawn_reason"] == "data_changed" and "steady ratio" in f["withdrawn_note"] for f in rows)


def test_the_same_car_without_a_proposal_promotes_at_the_promote_days(client, auth):
    use_settings(client, auth, steady_ratio_days=60)
    car_id = seed(client, [93.0] * 27, per_day=100.0)
    assert client.get(f"/vehicles/{car_id}/steady-ratio", headers=auth).json()["status"] == "insufficient"
    row = cumulative(client, auth, car_id)
    assert row["tier"] == "flag" and row["promotion_reason"] == "persisted"


def test_growth_ignores_the_proposal_delay(client, auth):
    car_id = seed(client, [ODO - (4.0 if i < 4 else 11.9) for i in range(22)])
    stored = client.get(f"/vehicles/{car_id}/steady-ratio", headers=auth).json()
    assert stored["status"] == "proposed"
    row = cumulative(client, auth, car_id)
    assert row["tier"] == "flag" and row["promotion_reason"] == "grew"


def test_a_promoted_row_is_never_demoted_and_is_withdrawn_when_the_rule_stops_holding(client, auth):
    use_settings(client, auth, steady_ratio_days=60)
    car_id = seed(client, drip(26))
    promoted = cumulative(client, auth, car_id)
    assert promoted["tier"] == "flag"
    use_settings(client, auth, watch_promote_days=60)
    again = cumulative(client, auth, car_id)
    assert again["id"] == promoted["id"] and again["tier"] == "flag"
    assert again["promoted_at"] == promoted["promoted_at"]
    client.post("/rebuild", headers=auth)
    assert cumulative(client, auth, car_id)["id"] == promoted["id"]
    use_settings(client, auth, cum_min_km=500)
    rows = flags(client, auth, car_id, kind="distance_cumulative")
    assert len(rows) == 1 and rows[0]["status"] == "withdrawn" and rows[0]["tier"] == "flag"


def test_a_persistent_flag_hides_its_overlapping_watch_row_in_the_report_only(client, auth):
    use_settings(client, auth, steady_ratio_days=60)
    car_id = seed(client, drip(7) + [88.0] * 3)
    rows = flags(client, auth, car_id)
    by_kind = {f["kind"]: f for f in rows}
    assert by_kind["distance_persistent"]["tier"] == "flag"
    assert by_kind["distance_cumulative"]["tier"] == "watch"
    car = report(client, auth)["cars"][0]
    assert [f["kind"] for f in car["flags"]] == ["distance_persistent"]
    assert car["watch"] == [] and car["flagged"] is True
    assert report(client, auth)["cars_watched"] == 0


def test_energy_kinds_are_never_watch(client, auth):
    from test_report import build, two_fills_without_distance

    build(client, [("OOO", two_fills_without_distance)])
    rows = flags(client, auth)
    assert rows and all(f["tier"] == "flag" for f in rows)
    assert any(f["kind"] == "energy_without_distance" for f in rows)


def test_a_held_watch_row_is_listed_under_the_notice_and_never_counted(client, auth):
    use_settings(client, auth, steady_ratio_days=60)
    ids = [seed(client, drip(5) + [0.0] * 3, registration=f"KA01AA{i:04d}") for i in range(1, 5)]
    ids.append(seed(client, [ODO] * 8, registration="KA01AA0005"))
    held = [f for f in flags(client, auth, held=True) if f["kind"] == "distance_cumulative"]
    assert len(held) == 4 and all(f["tier"] == "watch" for f in held)
    notices = client.get("/fleet/notices", headers=auth).json()
    listed = {i for n in notices for i in n["held_flags"]}
    assert {f["id"] for f in held} <= listed
    body = report(client, auth)
    assert body["cars_watched"] == 0
    assert all(c["watch"] == [] for c in body["cars"])


def test_flags_can_be_filtered_by_tier_and_every_row_carries_it(client, auth):
    use_settings(client, auth, steady_ratio_days=60)
    seed(client, drip(7) + [88.0] * 3)
    everything = flags(client, auth)
    assert {f["tier"] for f in everything} == {"flag", "watch"}
    assert {f["kind"] for f in flags(client, auth, tier="watch")} == {"distance_cumulative"}
    assert all(f["tier"] == "flag" for f in flags(client, auth, tier="flag"))
    for key, value, rng in (
        ("watch_promote_days", 3, "7 to 90"),
        ("watch_ratio_factor", 5, "1 to 4"),
        ("watch_growth_mult", 1.0, "1.2 to 5"),
    ):
        response = client.put("/settings", json={key: value, "note": "checked"}, headers=auth)
        assert response.status_code == 422 and rng in response.json()["errors"][0]["message"]
    cross = client.put("/settings", json={"watch_promote_days": 7, "window_days": 10}, headers=auth)
    assert cross.status_code == 422


def test_a_watch_row_can_be_checked_without_changing_its_tier(client, auth):
    use_settings(client, auth, steady_ratio_days=60)
    car_id = seed(client, drip(10))
    row = cumulative(client, auth, car_id)
    checked = client.post(f"/flags/{row['id']}/check", json={"note": "looked at it"}, headers=auth)
    assert checked.status_code == 200
    body = checked.json()
    assert body["tier"] == "watch" and body["checked_note"] == "looked at it"
    client.post("/rebuild", headers=auth)
    assert cumulative(client, auth, car_id)["tier"] == "watch"
