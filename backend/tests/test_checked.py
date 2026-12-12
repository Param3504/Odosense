from datetime import date, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.config import Settings
from app.engine.flagging import build_energy_flags, figure_after, growth_threshold, restrict
from app.models import EnergyWindow, Flag, GpsTrip, OdometerReading, Owner, TripSource, Vehicle
from app.services.flags import run_flag_pass
from app.services.rebuild import rebuild
from test_flagging import START, add_pattern
from test_fleet import gw
from test_upload import auth, make_owner


def seed_car_api(client, letters):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner).where(Owner.name == "A Cabs")).one()
        s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        car = Vehicle(owner_id=owner.id, registration="KA01AA0001", model="Dzire", energy_type="petrol",
                      baseline_efficiency=18, efficiency_unit="km/l")
        s.add(car)
        s.flush()
        add_pattern(s, owner, car, letters)
        s.commit()
        rebuild(s, owner.id, {car.id}, None, datetime(2026, 12, 1, 9), "data_changed")
        s.commit()
        return owner.id, car.id


def extend(client, owner_id, car_id, letters, after_days, first):
    with client.session_factory() as s:
        car = s.get(Vehicle, car_id)
        owner = s.get(Owner, owner_id)
        add_pattern(s, owner, car, letters, start=START + timedelta(days=after_days), first=first, baseline=False)
        s.commit()
    client.post("/rebuild", headers={"Authorization": "Bearer token-a"})


def persistent(client, auth):
    return client.get("/flags", params={"kind": "distance_persistent"}, headers=auth).json()


def test_check_sets_fields_without_changing_evidence(client, auth):
    seed_car_api(client, "GGGGGG")
    flag = persistent(client, auth)[0]
    before = client.get(f"/flags/{flag['id']}", headers=auth).json()
    checked = client.post(f"/flags/{flag['id']}/check", json={"note": "asked the manager"}, headers=auth)
    assert checked.status_code == 200
    data = checked.json()
    assert data["checked_note"] == "asked the manager" and data["checked_at"] is not None
    assert data["checked_through"] == data["last_as_of"] and data["status"] == "open"
    assert data["evidence_days"] == before["evidence_days"] and data["facts"] == before["facts"]
    with client.session_factory() as s:
        row = s.get(Flag, flag["id"])
        assert row.checked_unexplained_km == 72.0 and row.checked_unexplained_energy is None
    assert client.post(f"/flags/{flag['id']}/check", json={"note": ""}, headers=auth).status_code == 422
    assert client.post(f"/flags/{flag['id']}/check", json={"note": "x" * 501}, headers=auth).status_code == 422
    other = make_owner(client, "B Cabs", "token-b")
    assert client.post(f"/flags/{flag['id']}/check", json={"note": "x"}, headers=other).status_code == 404


def test_small_growth_keeps_the_same_checked_flag(client, auth):
    owner_id, car_id = seed_car_api(client, "GGGGGG")
    flag = persistent(client, auth)[0]
    client.post(f"/flags/{flag['id']}/check", json={"note": "seen"}, headers=auth)
    extend(client, owner_id, car_id, "G", 6, 1600)
    flags = persistent(client, auth)
    assert len(flags) == 1 and flags[0]["id"] == flag["id"] and flags[0]["checked_note"] == "seen"
    assert flags[0]["unexplained_km"] == 84.0


def test_growth_freezes_the_checked_flag_and_starts_a_new_one(client, auth):
    owner_id, car_id = seed_car_api(client, "GGGGGG")
    flag = persistent(client, auth)[0]
    client.post(f"/flags/{flag['id']}/check", json={"note": "seen"}, headers=auth)
    extend(client, owner_id, car_id, "GGGG", 6, 1600)
    flags = persistent(client, auth)
    assert len(flags) == 2
    frozen = client.get(f"/flags/{flag['id']}", headers=auth).json()
    assert frozen["status"] == "ended" and len(frozen["evidence_days"]) == 6
    assert frozen["unexplained_km"] == 72.0 and "frozen" in frozen["explanation"]
    follower = next(f for f in flags if f["id"] != flag["id"])
    detail = client.get(f"/flags/{follower['id']}", headers=auth).json()
    assert detail["follows_flag_id"] == flag["id"] and detail["checked_at"] is None
    assert detail["evidence_days"] == [(date(2026, 11, 7) + timedelta(days=i)).isoformat() for i in range(4)]
    assert detail["unexplained_km"] == 48.0
    snapshot = client.get("/flags", headers=auth).json()
    client.post("/rebuild", headers=auth)
    assert client.get("/flags", headers=auth).json() == snapshot


def test_frozen_flag_survives_changes_and_the_new_flag_is_withdrawn_normally(client, auth):
    owner_id, car_id = seed_car_api(client, "GGGGGG")
    flag = persistent(client, auth)[0]
    client.post(f"/flags/{flag['id']}/check", json={"note": "seen"}, headers=auth)
    extend(client, owner_id, car_id, "GGGG", 6, 1600)
    with client.session_factory() as s:
        for trip in s.scalars(select(GpsTrip)):
            if trip.started_at.date() <= date(2026, 11, 6):
                trip.distance_km = 100
        s.commit()
    client.post("/rebuild", headers=auth)
    frozen = client.get(f"/flags/{flag['id']}", headers=auth).json()
    assert frozen["status"] == "ended" and len(frozen["evidence_days"]) == 6
    assert frozen["withdrawn_at"] is None
    with client.session_factory() as s:
        for trip in s.scalars(select(GpsTrip)):
            if trip.started_at.date() > date(2026, 11, 6):
                trip.distance_km = 100
        s.commit()
    client.post("/rebuild", headers=auth)
    flags = client.get("/flags", params={"kind": "distance_persistent"}, headers=auth).json()
    by_id = {f["id"]: f for f in flags}
    assert by_id[flag["id"]]["status"] == "ended" and by_id[flag["id"]]["withdrawn_at"] is None
    follower = next(f for f in flags if f["id"] != flag["id"])
    assert follower["status"] == "withdrawn" and follower["withdrawn_reason"] == "data_changed"


def test_new_episode_after_a_clean_stretch_is_a_new_flag(client, auth):
    owner_id, car_id = seed_car_api(client, "GGGGGG")
    flag = persistent(client, auth)[0]
    client.post(f"/flags/{flag['id']}/check", json={"note": "seen"}, headers=auth)
    extend(client, owner_id, car_id, "OOOOOOOGGG", 6, 1600)
    flags = persistent(client, auth)
    assert len(flags) == 2
    old = next(f for f in flags if f["id"] == flag["id"])
    assert old["checked_note"] == "seen" and old["unexplained_km"] == 72.0 and old["status"] == "ended"
    new = next(f for f in flags if f["id"] != flag["id"])
    assert new["checked_note"] is None and new["first_as_of"] == "2026-11-16"
    assert client.get(f"/flags/{new['id']}", headers=auth).json()["follows_flag_id"] is None


def test_kinds_without_a_figure_never_grow(client, auth):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        car = Vehicle(owner_id=owner.id, registration="KA01AA0001", model="Dzire", energy_type="petrol",
                      baseline_efficiency=18, efficiency_unit="km/l")
        s.add(car)
        s.flush()
        for day, km in ((1, 1000), (2, 1100), (3, 50)):
            s.add(OdometerReading(owner_id=owner.id, vehicle_id=car.id,
                                  recorded_at=datetime(2026, 11, day, 12), reading_km=km))
        s.commit()
        rebuild(s, owner.id, {car.id}, None, datetime(2026, 12, 1, 9), "data_changed")
        s.commit()
        car_id, owner_id = car.id, owner.id
    flags = client.get("/flags", params={"kind": "odometer_problem"}, headers=auth).json()
    assert len(flags) == 1
    client.post(f"/flags/{flags[0]['id']}/check", json={"note": "seen"}, headers=auth)
    with client.session_factory() as s:
        for day, km in ((4, 40), (5, 30), (6, 20)):
            s.add(OdometerReading(owner_id=owner_id, vehicle_id=car_id,
                                  recorded_at=datetime(2026, 11, day, 12), reading_km=km))
        s.commit()
    client.post("/rebuild", headers=auth)
    after = client.get("/flags", params={"kind": "odometer_problem"}, headers=auth).json()
    assert len(after) == 1 and after[0]["id"] == flags[0]["id"] and after[0]["checked_note"] == "seen"
    assert after[0]["status"] in ("open", "ended")


def test_energy_figures_grow_in_the_cars_unit():
    windows = [gw(1, 3), gw(2, 5), gw(3, 7, gap=6.0)]
    episode = next(e for e in build_energy_flags(windows, [], Settings(), date(2026, 11, 30)) if e["kind"] == "energy_gap")
    assert episode["unexplained_energy"] == 18.0
    floor = date(2026, 11, 5)
    assert figure_after(episode, floor) == 6.0
    assert growth_threshold("energy_gap", 12.0, Settings(), "litre") == 6.0
    assert growth_threshold("energy_gap", 1.0, Settings(), "kWh") == 5
    restricted = restrict(episode, floor)
    assert restricted["unexplained_energy"] == 6.0 and restricted["evidence_windows"] == [3]
    assert restrict(episode, date(2026, 11, 7)) is None


def window_row(owner_id, vehicle_id, close, gap):
    return EnergyWindow(
        owner_id=owner_id, vehicle_id=vehicle_id, energy_type="petrol", unit="litre",
        opened_at=datetime(2026, 11, close - 1, 12), closed_at=datetime(2026, 11, close, 12),
        open_basis="full_fill", open_day=date(2026, 11, close - 1), close_day=date(2026, 11, close),
        used_qty=20.0 + gap, expected_qty=20.0, efficiency_unit="km/l", state="gap", gap_qty=gap,
    )


def test_checked_energy_flag_grows_through_the_matching(session):
    owner = Owner(name="E")
    session.add(owner)
    session.flush()
    car = Vehicle(owner_id=owner.id, registration="KA01AA0009", model="Dzire", energy_type="petrol",
                  baseline_efficiency=18, efficiency_unit="km/l")
    session.add(car)
    session.flush()
    session.add_all([window_row(owner.id, car.id, 3, 6.0), window_row(owner.id, car.id, 5, 6.0)])
    session.flush()
    latest = date(2026, 11, 30)

    def run(day):
        run_flag_pass(session, owner.id, Settings(), latest, datetime(2026, 12, day), "data_changed", None, False)
        session.flush()

    run(1)
    flag = session.scalars(select(Flag)).one()
    assert flag.kind == "energy_gap" and flag.unexplained_energy == 12.0 and flag.energy_unit == "litre"
    flag.checked_at = datetime(2026, 12, 1)
    flag.checked_through = flag.last_as_of
    flag.checked_unexplained_energy = flag.unexplained_energy
    session.add(window_row(owner.id, car.id, 7, 5.0))
    session.flush()
    run(2)
    assert len(session.scalars(select(Flag)).all()) == 1
    session.add(window_row(owner.id, car.id, 9, 6.0))
    session.flush()
    run(3)
    flags = session.scalars(select(Flag).order_by(Flag.id)).all()
    assert len(flags) == 2 and flags[0].status == "ended" and flags[1].follows_flag_id == flags[0].id
    assert flags[1].unexplained_energy == 11.0 and flags[1].energy_unit == "litre"
