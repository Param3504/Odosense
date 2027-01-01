import json
from shownless import no_period
from datetime import date, datetime, timedelta

from sqlalchemy import func, select

from app.config import Settings
from app.db import Base
from app.models import DecisionLog, Flag, OdometerReading, Owner, TripSource, Vehicle
from app.services.checked import since_check_row
from app.services.flags import run_flag_pass
from app.services.rebuild import rebuild
from app.timeutil import now_ist
from test_checked import persistent, window_row
from test_flagging import START, add_pattern
from test_report import report
from test_summary import summary
from test_upload import auth, make_owner


def seed_small(client, letters, registration="KA01AA0001", token_name="A Cabs"):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner).where(Owner.name == token_name)).one()
        if not s.scalars(select(TripSource).where(TripSource.owner_id == owner.id)).first():
            s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        car = Vehicle(owner_id=owner.id, registration=registration, model="Dzire", energy_type="petrol",
                      baseline_efficiency=18, efficiency_unit="km/l")
        s.add(car)
        s.flush()
        add_pattern(s, owner, car, letters, per_day=50.0, gap_gps=40.0)
        s.commit()
        rebuild(s, owner.id, {car.id}, None, datetime(2026, 12, 1, 9), "data_changed")
        s.commit()
        return owner.id, car.id


def grow(client, owner_id, car_id, letters, done):
    with client.session_factory() as s:
        add_pattern(s, s.get(Owner, owner_id), s.get(Vehicle, car_id), letters,
                    start=START + timedelta(days=done), first=1000.0 + 50.0 * done,
                    per_day=50.0, gap_gps=40.0, baseline=False)
        s.commit()
    client.post("/rebuild", headers={"Authorization": "Bearer token-a"})


def checked_flag(client, auth, note="asked the manager"):
    flag = persistent(client, auth)[0]
    client.post(f"/flags/{flag['id']}/check", json={"note": note}, headers=auth)
    return flag["id"]


def car_row(data, vehicle_id):
    return next(c for c in data["cars"] if c["vehicle_id"] == vehicle_id)


def test_an1_a_flag_checked_at_100_km_shows_the_running_line_for_four_steps_and_raises_nothing(client, auth):
    owner_id, car_id = seed_small(client, "G" * 10)
    flag_id = checked_flag(client, auth)
    assert client.get(f"/flags/{flag_id}", headers=auth).json()["unexplained_km"] == 100.0
    before = report(client, auth)["cars_flagged"]
    for step in range(1, 5):
        grow(client, owner_id, car_id, "G", 9 + step)
    flags = persistent(client, auth)
    assert len(flags) == 1 and flags[0]["id"] == flag_id and flags[0]["status"] == "open"
    since = flags[0]["since_check"]
    assert since["value"] == 40.0 and since["unit"] == "km" and since["growth_threshold"] == 50.0
    assert "50.0 km" in since["text"] and "40.0 km more" in since["text"]
    data = report(client, auth)
    assert data["cars_flagged"] == before
    building = data["headline"]["checked_building"]
    assert building["count"] == 1
    row = building["cars"][0]
    assert row["registration"] == "KA01AA0001" and row["since_check_value"] == 40.0 and row["unit"] == "km"
    assert row["checked_figure"] == 100.0 and row["flag_id"] == flag_id
    assert row["text"].startswith("Checked, still building: KA01AA0001 +40.0 km since ")
    assert car_row(data, car_id)["flags"][0]["since_check"] == since


def test_an2_the_fifth_step_ends_the_old_flag_and_raises_one_new_flag(client, auth):
    owner_id, car_id = seed_small(client, "G" * 10)
    flag_id = checked_flag(client, auth)
    for step in range(1, 5):
        grow(client, owner_id, car_id, "G", 9 + step)
    grow(client, owner_id, car_id, "G", 14)
    flags = persistent(client, auth)
    assert len(flags) == 2
    old = next(f for f in flags if f["id"] == flag_id)
    new = next(f for f in flags if f["id"] != flag_id)
    assert old["status"] == "ended" and new["unexplained_km"] == 50.0 and new["since_check"] is None
    assert no_period(report(client, auth)["headline"]["checked_building"]) == {"count": 0, "cars": []}


def test_an3_an_energy_flag_shows_its_figure_in_litres_never_km(session):
    owner = Owner(name="E")
    session.add(owner)
    session.flush()
    car = Vehicle(owner_id=owner.id, registration="KA01AA0009", model="Dzire", energy_type="petrol",
                  baseline_efficiency=18, efficiency_unit="km/l")
    session.add(car)
    session.flush()
    session.add_all([window_row(owner.id, car.id, 3, 6.0), window_row(owner.id, car.id, 5, 6.0)])
    session.flush()

    def run(day, latest):
        run_flag_pass(session, owner.id, Settings(), latest, datetime(2026, 12, day), "data_changed", None, False)
        session.flush()

    run(1, date(2026, 11, 5))
    flag = session.scalars(select(Flag)).one()
    flag.checked_at = datetime(2026, 12, 1)
    flag.checked_through = flag.last_as_of
    flag.checked_unexplained_energy = flag.unexplained_energy
    session.add(window_row(owner.id, car.id, 7, 5.0))
    session.flush()
    run(2, date(2026, 11, 7))
    flag = session.scalars(select(Flag)).one()
    assert flag.since_check_value == 5.0 and flag.since_check_unit == "litre"
    row = since_check_row(flag, Settings())
    assert row["unit"] == "litre" and row["growth_threshold"] == 6.0
    assert "km" not in row["text"] and "5.00 litre more, against 6.00 litre" in row["text"]


def test_an4_a_kind_with_no_figure_says_so_and_has_no_value(client, auth):
    from datetime import datetime as dt

    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        car = Vehicle(owner_id=owner.id, registration="KA01AA0001", model="Dzire", energy_type="petrol",
                      baseline_efficiency=18, efficiency_unit="km/l")
        s.add(car)
        s.flush()
        for day, km in ((1, 1000), (2, 1100), (3, 50)):
            s.add(OdometerReading(owner_id=owner.id, vehicle_id=car.id,
                                  recorded_at=dt(2026, 11, day, 12), reading_km=km))
        s.commit()
        rebuild(s, owner.id, {car.id}, None, dt(2026, 12, 1, 9), "data_changed")
        s.commit()
    flag = client.get("/flags", params={"kind": "odometer_problem"}, headers=auth).json()[0]
    client.post(f"/flags/{flag['id']}/check", json={"note": "seen"}, headers=auth)
    client.post("/rebuild", headers=auth)
    row = client.get(f"/flags/{flag['id']}", headers=auth).json()["since_check"]
    assert row["value"] is None and row["unit"] is None and row["growth_threshold"] is None
    assert "No figure to follow for this kind" in row["text"]
    assert report(client, auth)["headline"]["checked_building"]["count"] == 0


def test_an5_growth_below_the_share_has_the_flag_line_but_not_the_headline_line(client, auth):
    owner_id, car_id = seed_small(client, "G" * 10)
    flag_id = checked_flag(client, auth)
    grow(client, owner_id, car_id, "G", 10)
    assert client.put("/settings", json={"checked_building_share": 0.2}, headers=auth).status_code == 200
    flag = client.get(f"/flags/{flag_id}", headers=auth).json()
    assert flag["since_check"]["value"] == 10.0
    data = report(client, auth)
    assert data["headline"]["checked_building"]["count"] == 0
    assert car_row(data, car_id)["flags"][0]["since_check"]["value"] == 10.0
    assert client.put("/settings", json={"checked_building_share": 0.1}, headers=auth).status_code == 200
    assert report(client, auth)["headline"]["checked_building"]["count"] == 1


def log_check(client, vehicle_id, flag_id, km, decided_at):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner).where(Owner.name == "A Cabs")).one()
        s.add(DecisionLog(owner_id=owner.id, vehicle_id=vehicle_id, kind="flag_checked", item_kind="flag",
                          item_id=flag_id, item_date=decided_at.date(), choice="checked", note="seen",
                          effect={"flag_kind": "distance_persistent", "unexplained_km": km,
                                  "unexplained_energy": None, "energy_unit": None,
                                  "checked_through": decided_at.date().isoformat()},
                          leaves_evidence_out=True, reverses_id=None, decided_at=decided_at))
        s.commit()


def test_an6_three_checks_in_twelve_weeks_give_a_repeat_count_with_distinct_flag_totals(client, auth):
    owner_id, car_id = seed_small(client, "GGGGGG")
    now = now_ist()
    log_check(client, car_id, 101, 30.0, now - timedelta(days=60))
    log_check(client, car_id, 102, 40.0, now - timedelta(days=30))
    log_check(client, car_id, 102, 45.0, now - timedelta(days=10))
    log_check(client, car_id, 103, 20.0, now - timedelta(days=5))
    log_check(client, car_id, 104, 99.0, now - timedelta(days=200))
    data = report(client, auth)
    times = car_row(data, car_id)["checked_times"]
    assert times["count"] == 4 and times["weeks"] == 12
    assert times["total_km"] == 30.0 + 45.0 + 20.0
    assert times["total_energy"] == []
    assert times["text"] == "Checked 4 times in 12 weeks; 95.0 km unexplained in all."
    car = car_row(summary(client, auth), car_id)
    assert car["checked_times"] == times
    assert times["text"] in car["caveat_lines"]


def test_an6_fewer_than_the_count_gives_nothing(client, auth):
    owner_id, car_id = seed_small(client, "GGGGGG")
    now = now_ist()
    log_check(client, car_id, 101, 30.0, now - timedelta(days=6))
    log_check(client, car_id, 101, 30.0, now - timedelta(days=5))
    assert car_row(report(client, auth), car_id)["checked_times"] is None


def test_an7_the_running_line_is_present_when_the_feed_is_stale(client, auth):
    owner_id, car_id = seed_small(client, "G" * 10)
    checked_flag(client, auth)
    grow(client, owner_id, car_id, "G", 10)
    data = report(client, auth)
    assert data["headline"]["freshness"]["stale"] is True
    assert data["headline"]["checked_building"]["count"] == 1


def test_an8_reading_writes_nothing_and_the_number_is_the_stored_episode_figure(client, auth):
    owner_id, car_id = seed_small(client, "G" * 10)
    flag_id = checked_flag(client, auth)
    grow(client, owner_id, car_id, "GG", 10)

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    first = report(client, auth)
    client.get("/flags", headers=auth)
    summary(client, auth)
    assert counts() == before
    assert report(client, auth) == first
    flag = client.get(f"/flags/{flag_id}", headers=auth).json()
    assert flag["unexplained_km"] == 120.0 and flag["since_check"]["value"] == 20.0
    with client.session_factory() as s:
        stored = s.get(Flag, flag_id)
        assert stored.since_check_value == 20.0 and stored.checked_unexplained_km == 100.0


def test_an9_two_owners_see_only_their_own_lines(client, auth):
    owner_id, car_id = seed_small(client, "G" * 10)
    checked_flag(client, auth)
    grow(client, owner_id, car_id, "G", 10)
    other = make_owner(client, "B Cabs", "token-b")
    assert no_period(report(client, other)["headline"]["checked_building"]) == {"count": 0, "cars": []}
    assert report(client, auth)["headline"]["checked_building"]["count"] == 1
    assert client.get("/flags", headers=other).json() == []


def test_an10_no_driver_in_any_key_and_the_caveat_lines_carry_the_running_line(client, auth):
    owner_id, car_id = seed_small(client, "G" * 10)
    checked_flag(client, auth)
    grow(client, owner_id, car_id, "GG", 10)
    data = report(client, auth)
    assert "driver" not in json.dumps(data).lower()
    car = car_row(summary(client, auth), car_id)
    flag = persistent(client, auth)[0]
    assert flag["since_check"]["text"] in car["caveat_lines"]
    assert "driver" not in json.dumps(car).lower()


def test_an_settings_have_ranges_and_defaults(client, auth):
    items = {i["key"]: i for i in client.get("/settings", headers=auth).json()}
    assert items["checked_building_share"]["default"] == 0.1
    assert items["checked_many_count"]["default"] == 3 and items["checked_many_weeks"]["default"] == 12
    assert client.put("/settings", json={"checked_many_count": 1}, headers=auth).status_code == 422
    assert client.put("/settings", json={"checked_many_weeks": 53}, headers=auth).status_code == 422
    assert client.put("/settings", json={"checked_building_share": 1.1}, headers=auth).status_code == 422
