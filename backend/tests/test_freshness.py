from datetime import date, datetime, timedelta

from shownless import no_period
from sqlalchemy import func, select

from app.db import Base
from app.models import Device, DeviceSeen, EnergyEvent, EnergyWindow, Flag, DailyReconciliation, GpsTrip, OdometerReading, Owner, TripSource, Upload
from app.timeutil import now_ist
from test_report import report
from test_ratio import make_car
from test_upload import VEHICLE_HEADER, add_source, add_vehicles, auth, make_owner, post

AS_OF = date(2026, 12, 10)


def owner_of(session, name="A Cabs"):
    return session.scalars(select(Owner).where(Owner.name == name)).one()


def seed(client, name="A Cabs", trips=(), odometer=(), energy=(), seen=()):
    with client.session_factory() as s:
        owner = owner_of(s, name)
        car = make_car(s, owner, f"KA{owner.id:02d}AA0001")
        for source, day in trips:
            at = datetime.combine(day, datetime.min.time()) + timedelta(hours=8)
            s.add(GpsTrip(owner_id=owner.id, vehicle_id=car.id, started_at=at, ended_at=at + timedelta(hours=1), distance_km=10, source=source))
        for source, day in odometer:
            s.add(OdometerReading(owner_id=owner.id, vehicle_id=car.id, recorded_at=datetime.combine(day, datetime.min.time()), reading_km=100, source=source))
        for source, day in energy:
            s.add(
                EnergyEvent(
                    owner_id=owner.id,
                    vehicle_id=car.id,
                    occurred_at=datetime.combine(day, datetime.min.time()) + timedelta(hours=9),
                    event_type="refuel",
                    energy_type="petrol",
                    is_full=True,
                    quantity=20,
                    unit="litre",
                    source=source,
                )
            )
        if seen:
            device = Device(owner_id=owner.id, vehicle_id=car.id, kind="tracker", serial=f"D{owner.id}")
            s.add(device)
            s.flush()
        for day in seen:
            s.add(DeviceSeen(owner_id=owner.id, vehicle_id=car.id, device_id=device.id, seen_on=day))
        s.commit()


def fresh(client, auth, as_of=AS_OF):
    return report(client, auth, as_of=as_of.isoformat())["headline"]["freshness"]


def numbers_in(text):
    import re

    return [float(x) for x in re.findall(r"\d+(?:\.\d+)?", text)]


def test_t1_fresh_data_is_not_stale(client, auth):
    seed(client, trips=[("platform", AS_OF - timedelta(days=1))])
    f = fresh(client, auth)
    assert f["stale"] is False and f["message"] is None
    assert f["days_since_data"] == 1 and f["latest_data_day"] == "2026-12-09" and f["as_of"] == "2026-12-10"
    assert f["stale_days"] == 3


def test_t2_stale_data_gives_a_message_ahead_of_any_count_and_the_report_still_returns(client, auth):
    seed(client, trips=[("platform", AS_OF - timedelta(days=10))])
    body = report(client, auth, as_of=AS_OF.isoformat())
    f = body["headline"]["freshness"]
    assert f["stale"] is True and f["days_since_data"] == 10
    assert f["message"].startswith("Nothing has been checked since 2026-11-30. The latest data is 10 days old.")
    allowed = {2026.0, 11.0, 30.0, 10.0, 0.0}
    assert set(numbers_in(f["message"])) <= allowed
    assert 2026 == int(f["latest_data_day"][:4]) and 10 == f["days_since_data"]
    assert body["headline"]["cars_flagged"]["count"] == 0
    assert list(body["headline"])[:3] == ["week_start", "week_end", "rebuilt_at"]


def test_t3_the_boundary_is_more_than_stale_days(client, auth):
    seed(client, trips=[("platform", AS_OF - timedelta(days=3))])
    assert fresh(client, auth)["stale"] is False
    assert fresh(client, auth, AS_OF + timedelta(days=1))["stale"] is True


def test_t4_no_data_is_not_stale(client, auth):
    f = fresh(client, auth)
    assert f["latest_data_day"] is None and f["days_since_data"] is None
    assert f["stale"] is False and f["message"] is None and f["sources"] == []
    assert f["last_upload_at"] is None and f["days_since_upload"] is None


def test_t5_sources_are_listed_and_only_trips_and_energy_can_lag(client, auth):
    seed(
        client,
        trips=[("platform", AS_OF - timedelta(days=1)), ("fastag", AS_OF - timedelta(days=6))],
        odometer=[("manual", AS_OF - timedelta(days=20))],
        seen=[AS_OF],
    )
    f = fresh(client, auth)
    rows = {(r["kind"], r["source"]): r for r in f["sources"]}
    assert rows[("trips", "platform")]["days_since"] == 1 and rows[("trips", "platform")]["lagging"] is False
    assert rows[("trips", "fastag")]["days_since"] == 6 and rows[("trips", "fastag")]["lagging"] is True
    assert rows[("odometer", "manual")]["days_since"] == 20 and rows[("odometer", "manual")]["lagging"] is False
    assert f["stale"] is False and f["latest_data_day"] == "2026-12-09"
    assert not any(r["kind"] == "device_seen" for r in f["sources"])


def test_t5_energy_counts_toward_the_latest_data_day_and_device_seen_does_not(client, auth):
    seed(client, trips=[("platform", AS_OF - timedelta(days=9))], energy=[("manual", AS_OF - timedelta(days=2))], seen=[AS_OF])
    f = fresh(client, auth)
    assert f["latest_data_day"] == "2026-12-08" and f["stale"] is False
    assert ("energy", "manual") in {(r["kind"], r["source"]) for r in f["sources"]}
    assert [r["lagging"] for r in f["sources"] if r["kind"] == "trips"] == [True]


def test_t5_a_heartbeat_alone_is_no_data(client, auth):
    seed(client, seen=[AS_OF])
    f = fresh(client, auth)
    assert f["latest_data_day"] is None and f["stale"] is False


def test_t6_an_old_file_uploaded_today_is_still_stale_and_the_upload_is_this_owners_only(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA01AA0001,Dzire,petrol,18,km/l\n")
    client.post(
        "/sources", json={"name": "platform", "coverage": "paid_only", "note": "paid trips only"}, headers=auth
    )
    old = date(2026, 11, 1)
    text = "registration,started_at,ended_at,distance_km,source\nKA01AA0001,2026-11-01T08:00:00,2026-11-01T09:00:00,20,platform\n"
    assert post(client, auth, "trips", text).json()["loaded"] == 1
    with client.session_factory() as s:
        uploaded = s.scalar(select(func.max(Upload.uploaded_at)))
    as_of = uploaded.date()
    f = fresh(client, auth, as_of)
    assert f["days_since_upload"] == 0 and f["stale"] is True
    assert f["last_upload_at"] == uploaded.isoformat()
    assert f["latest_data_day"] == old.isoformat()
    g = fresh(client, other, as_of)
    assert g["last_upload_at"] is None and g["stale"] is False


def test_t7_as_of_defaults_to_the_ist_date_of_the_clock(client, auth):
    today = now_ist().date()
    seed(client, trips=[("platform", today - timedelta(days=2))])
    f = client.get("/fleet/report", headers=auth).json()["headline"]["freshness"]
    assert f["as_of"] == today.isoformat() and f["days_since_data"] == 2




def test_t8_stale_days_range_and_effect(client, auth):
    for bad in (0, 61):
        response = client.put("/settings", json={"stale_days": bad}, headers=auth)
        assert response.status_code == 422
        assert "from 1 to 60" in response.json()["errors"][0]["message"]
    seed(client, trips=[("platform", AS_OF - timedelta(days=5))])
    assert fresh(client, auth)["stale"] is True
    assert client.put("/settings", json={"stale_days": 60, "note": "checked"}, headers=auth).status_code == 200
    f = fresh(client, auth)
    assert f["stale"] is False and f["stale_days"] == 60
    assert client.put("/settings", json={"stale_days": 3}, headers=auth).status_code == 200


def test_t9_reading_the_report_writes_nothing(client, auth):
    seed(client, trips=[("platform", AS_OF - timedelta(days=10))], odometer=[("manual", AS_OF - timedelta(days=11))])

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    first = report(client, auth, as_of=AS_OF.isoformat())
    second = report(client, auth, as_of=AS_OF.isoformat())
    assert counts() == before and first == second


def test_t_freshness_is_present_with_a_built_report_too(client, auth):
    from test_report import build

    build(client, ["OOO"])
    body = report(client, auth, as_of="2026-11-04")
    assert body["week_end"] == "2026-11-03"
    assert body["headline"]["freshness"]["latest_data_day"] == "2026-11-03"
    assert body["headline"]["freshness"]["stale"] is False
    stale = report(client, auth, as_of="2026-12-20")["headline"]["freshness"]
    assert stale["stale"] is True and stale["days_since_data"] == 47


def test_u1_days_of_data_and_learning_ignore_no_data_days(client, auth):
    from test_report import build

    ids = build(client, ["O" * 10, "O" * 30, "OOO"])
    body = report(client, auth, as_of="2026-12-01")
    cars = {c["vehicle_id"]: c for c in body["cars"]}
    assert cars[ids[0]]["days_of_data"] == 10 and cars[ids[0]]["learning"] is True
    assert cars[ids[1]]["days_of_data"] == 30 and cars[ids[1]]["learning"] is False
    assert cars[ids[2]]["days_of_data"] == 3 and cars[ids[2]]["learning"] is True
    assert cars[ids[0]]["learning_text"] == (
        "10 of 28 used days; fewer than 28 means the car's own figures are still being learned."
    )
    assert cars[ids[1]]["learning_text"] is None
    head = body["headline"]["learning_cars"]
    assert head["count"] == 2 and {c["vehicle_id"] for c in head["cars"]} == {ids[0], ids[2]}
    with client.session_factory() as s:
        no_data = s.scalar(
            select(func.count()).select_from(DailyReconciliation).where(
                DailyReconciliation.vehicle_id == ids[2], DailyReconciliation.state == "no_data"
            )
        )
    assert no_data > 0


def test_u1_learning_days_setting_changes_the_label(client, auth):
    from test_report import build

    ids = build(client, ["O" * 10])
    assert client.put("/settings", json={"learning_days": 7}, headers=auth).status_code == 200
    body = report(client, auth, as_of="2026-12-01")
    assert body["cars"][0]["learning"] is False and body["headline"]["learning_cars"]["count"] == 0
    assert ids


def test_u2_a_learning_cars_flags_are_shown_and_counted(client, auth):
    from test_report import build

    ids = build(client, ["OOOGGG"])
    body = report(client, auth, as_of="2026-12-01")
    car = body["cars"][0]
    assert car["learning"] is True and car["flagged"] is True and len(car["flags"]) >= 1
    assert body["headline"]["cars_flagged"]["count"] == 1
    assert [c["vehicle_id"] for c in body["headline"]["learning_cars"]["cars"]] == ids


def test_u3_earlier_flags_point_to_older_flags_only(client, auth):
    from test_report import build

    ids = build(client, ["GGGG" + "O" * 14, "O" * 18])
    body = report(client, auth, as_of="2026-12-01")
    head = body["headline"]
    assert head["cars_flagged"]["count"] == 0
    assert head["earlier_flags"]["count"] >= 1 and head["earlier_flags"]["latest_last_as_of"] is not None
    assert head["earlier_flags"]["latest_last_as_of"] < head["week_start"]
    with client.session_factory() as s:
        flags = list(s.scalars(select(Flag).where(Flag.vehicle_id == ids[0], Flag.tier == "flag")))
        expected = {f.last_as_of.isoformat() for f in flags}
        count = len(flags)
        assert head["earlier_flags"]["count"] == count
        assert head["earlier_flags"]["latest_last_as_of"] == max(expected)
        for f in flags:
            f.status = "withdrawn"
        s.commit()
    assert no_period(report(client, auth, as_of="2026-12-01")["headline"]["earlier_flags"]) == {"count": 0, "latest_last_as_of": None}
    with client.session_factory() as s:
        for f in s.scalars(select(Flag).where(Flag.vehicle_id == ids[0])):
            f.status = "ended"
            f.tier = "watch"
        s.commit()
    assert report(client, auth, as_of="2026-12-01")["headline"]["earlier_flags"]["count"] == 0


def test_u3_a_flag_inside_the_week_is_not_an_earlier_flag(client, auth):
    from test_report import build

    build(client, ["O" * 14 + "GGGG"])
    head = report(client, auth, as_of="2026-12-01")["headline"]
    assert head["cars_flagged"]["count"] == 1
    assert no_period(head["earlier_flags"]) == {"count": 0, "latest_last_as_of": None}


def test_u3_stepping_back_with_end_counts_flags_before_that_week(client, auth):
    from test_report import build

    build(client, ["GGGG" + "O" * 14])
    latest = report(client, auth)["headline"]["earlier_flags"]["count"]
    back = report(client, auth, end="2026-11-04")["headline"]
    assert latest >= 1 and back["cars_flagged"]["count"] == 1 and back["earlier_flags"]["count"] == 0


def test_u3_no_flags_gives_zero_and_null(client, auth):
    from test_report import build

    build(client, ["O" * 18])
    assert no_period(report(client, auth)["headline"]["earlier_flags"]) == {"count": 0, "latest_last_as_of": None}


def test_u_empty_report_has_the_new_headline_keys(client, auth):
    head = report(client, auth)["headline"]
    assert no_period(head["learning_cars"]) == {"count": 0, "cars": []}
    assert no_period(head["earlier_flags"]) == {"count": 0, "latest_last_as_of": None}


def energy_text(*rows):
    return "registration,occurred_at,event_type,energy_type,quantity,unit\n" + "\n".join(rows) + "\n"


def stored_events(client):
    with client.session_factory() as s:
        return s.scalar(select(func.count()).select_from(EnergyEvent))


def test_u4_a_petrol_row_on_a_diesel_car_is_rejected_and_stores_nothing(client, auth):
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA01DD0001,Ertiga,diesel,16,km/l\n")
    report_ = post(client, auth, "energy", energy_text("KA01DD0001,2026-11-01T08:00:00,refuel,petrol,20,litre")).json()
    assert report_["loaded"] == 0 and report_["rejected"] == 1
    issue = report_["issues"][0]
    assert issue["row"] == 2 and issue["category"] == "rejected"
    assert issue["reason"] == (
        "energy type petrol does not fit vehicle energy type diesel; "
        "if the car was converted, record an energy type change"
    )
    assert stored_events(client) == 0
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(EnergyWindow)) == 0


def test_u4_the_same_row_without_the_column_loads_as_diesel(client, auth):
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA01DD0001,Ertiga,diesel,16,km/l\n")
    text = "registration,occurred_at,event_type,quantity,unit\nKA01DD0001,2026-11-01T08:00:00,refuel,20,litre\n"
    assert post(client, auth, "energy", text).json()["loaded"] == 1
    with client.session_factory() as s:
        assert s.scalars(select(EnergyEvent)).one().energy_type == "diesel"
    empty = energy_text("KA01DD0001,2026-11-02T08:00:00,refuel,,20,litre")
    assert post(client, auth, "energy", empty).json()["loaded"] == 1


def test_u4_a_rejected_fuel_row_does_not_change_the_windows_of_a_loaded_car(client, auth):
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA01DD0001,Ertiga,diesel,16,km/l\n")
    first = energy_text("KA01DD0001,2026-11-01T08:00:00,refuel,diesel,20,litre")
    post(client, auth, "energy", first)
    car_id = client.get("/vehicles", headers=auth).json()[0]["id"]
    before = client.get(f"/vehicles/{car_id}/days", headers=auth).json()
    post(client, auth, "energy", energy_text("KA01DD0001,2026-11-03T08:00:00,refuel,petrol,20,litre"))
    assert client.get(f"/vehicles/{car_id}/days", headers=auth).json() == before
    assert stored_events(client) == 1


def test_u4_a_hybrid_accepts_petrol_and_cng_and_rejects_diesel(client, auth):
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA03HY0003,Hybrid,hybrid,20,km/l\n")
    text = energy_text(
        "KA03HY0003,2026-11-01T08:00:00,refuel,petrol,10,litre",
        "KA03HY0003,2026-11-01T09:00:00,refuel,cng,5,kg",
        "KA03HY0003,2026-11-01T10:00:00,refuel,diesel,5,litre",
    )
    result = post(client, auth, "energy", text).json()
    assert result["loaded"] == 2 and result["rejected"] == 1
    assert result["issues"][0]["reason"] == "energy type diesel does not fit a hybrid vehicle"


def test_u4_a_litre_row_for_an_ev_is_rejected_on_the_unit(client, auth):
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA02EV0002,Tigor EV,ev,6.5,km/kWh\n")
    text = "registration,occurred_at,event_type,quantity,unit\nKA02EV0002,2026-11-01T08:00:00,charge,30,litre\n"
    result = post(client, auth, "energy", text).json()
    assert result["rejected"] == 1 and "does not fit energy type ev" in result["issues"][0]["reason"]
    assert stored_events(client) == 0


def test_u5_learning_days_range(client, auth):
    for bad in (6, 181):
        response = client.put("/settings", json={"learning_days": bad}, headers=auth)
        assert response.status_code == 422
        assert "from 7 to 180" in response.json()["errors"][0]["message"]
    for good in (7, 180):
        assert client.put("/settings", json={"learning_days": good}, headers=auth).status_code == 200


NO_TYPE_HEADER = "registration,occurred_at,event_type,quantity,unit\n"


def unchecked(client, auth):
    return report(client, auth)["checks"]["fuel_type_unchecked"]


def test_x1_a_file_without_the_type_column_lists_the_car_with_equal_counts(client, auth):
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA01DD0001,Ertiga,diesel,16,km/l\n")
    text = NO_TYPE_HEADER + (
        "KA01DD0001,2026-11-01T08:00:00,refuel,20,litre\n"
        "KA01DD0001,2026-11-02T08:00:00,refuel,22,litre\n"
        "KA01DD0001,2026-11-03T08:00:00,refuel,18,litre\n"
    )
    post(client, auth, "energy", text)
    rows = unchecked(client, auth)
    assert len(rows) == 1
    row = rows[0]
    assert row["events_total"] == 3 and row["events_unchecked"] == 3 and row["registration"] == "KA01DD0001"
    assert row["text"] == (
        "3 of 3 fills for this car had no fuel type in the file, so the fuel type was not checked. "
        "A fill of a different fuel would count as this car's diesel."
    )


def test_x2_a_file_with_the_type_on_every_row_is_not_listed(client, auth):
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA01DD0001,Ertiga,diesel,16,km/l\n")
    post(client, auth, "energy", energy_text("KA01DD0001,2026-11-01T08:00:00,refuel,diesel,20,litre"))
    assert unchecked(client, auth) == []


def test_x3_a_mix_gives_exact_counts(client, auth):
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA01DD0001,Ertiga,diesel,16,km/l\n")
    post(client, auth, "energy", energy_text("KA01DD0001,2026-11-01T08:00:00,refuel,diesel,20,litre"))
    text = NO_TYPE_HEADER + (
        "KA01DD0001,2026-11-02T08:00:00,refuel,20,litre\nKA01DD0001,2026-11-03T08:00:00,refuel,20,litre\n"
    )
    post(client, auth, "energy", text)
    row = unchecked(client, auth)[0]
    assert row["events_total"] == 3 and row["events_unchecked"] == 2
    assert row["text"].startswith("2 of 3 fills for this car had no fuel type in the file")


def test_x4_a_hybrid_car_is_never_listed(client, auth):
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA03HY0003,Hybrid,hybrid,20,km/l\n")
    post(client, auth, "energy", energy_text("KA03HY0003,2026-11-01T08:00:00,refuel,petrol,10,litre"))
    missing = NO_TYPE_HEADER + "KA03HY0003,2026-11-02T08:00:00,refuel,10,litre\n"
    assert post(client, auth, "energy", missing).json()["rejected"] == 1
    assert unchecked(client, auth) == []
    with client.session_factory() as s:
        assert s.scalars(select(EnergyEvent)).one().type_stated is True


def test_x5_two_owners_see_only_their_own_cars(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA01DD0001,Ertiga,diesel,16,km/l\n")
    post(client, auth, "energy", NO_TYPE_HEADER + "KA01DD0001,2026-11-01T08:00:00,refuel,20,litre\n")
    post(client, other, "vehicles", VEHICLE_HEADER + "KB02DD0002,Ertiga,diesel,16,km/l\n")
    post(client, other, "energy", energy_text("KB02DD0002,2026-11-01T08:00:00,refuel,diesel,20,litre"))
    assert [r["registration"] for r in unchecked(client, auth)] == ["KA01DD0001"]
    assert unchecked(client, other) == []


def test_x6_a_backlog_flag_that_ended_long_before_the_latest_day_is_an_earlier_flag(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth, "platform", "all_movement")
    first = date(2026, 10, 1)
    days = [first + timedelta(days=i) for i in range(60)]
    gap = range(4, 20)
    odo = "registration,recorded_at,reading_km\nKA01AA0001,2026-09-30T12:00:00,1000\n"
    trips = "registration,started_at,ended_at,distance_km,source\n"
    for i, day in enumerate(days):
        odo += f"KA01AA0001,{day}T12:00:00,{1000 + 100 * (i + 1)}\n"
        trips += f"KA01AA0001,{day}T08:00:00,{day}T09:00:00,{88 if i in gap else 100},platform\n"
    assert post(client, auth, "trips", trips).status_code == 200
    assert post(client, auth, "odometer", odo).status_code == 200
    body = report(client, auth, as_of="2026-11-30")
    head = body["headline"]
    assert head["week_end"] == "2026-11-29"
    with client.session_factory() as s:
        flags = list(s.scalars(select(Flag).where(Flag.tier == "flag")))
    assert flags and all(f.last_as_of.isoformat() < head["week_start"] for f in flags)
    assert head["cars_flagged"]["count"] == 0
    assert head["earlier_flags"]["count"] == len([f for f in flags if f.status != "withdrawn"]) >= 1
    assert head["earlier_flags"]["latest_last_as_of"] == max(
        f.last_as_of.isoformat() for f in flags if f.status != "withdrawn"
    )


def test_x7_reading_the_check_writes_nothing(client, auth):
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA01DD0001,Ertiga,diesel,16,km/l\n")
    post(client, auth, "energy", NO_TYPE_HEADER + "KA01DD0001,2026-11-01T08:00:00,refuel,20,litre\n")

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    report(client, auth)
    assert counts() == before


def rebuild_owner(client, name="A Cabs", now=None):
    from app.models import Vehicle
    from app.services.rebuild import rebuild

    with client.session_factory() as s:
        owner = owner_of(s, name)
        ids = {v.id for v in s.scalars(select(Vehicle).where(Vehicle.owner_id == owner.id))}
        rebuild(s, owner.id, ids, None, now or now_ist(), "data_changed")
        s.commit()


def ignored_of(client, auth, **params):
    return report(client, auth, **params)["headline"]["freshness"]


def test_z1_a_future_row_does_not_hide_a_dead_feed(client, auth):
    today = now_ist().date()
    for kind in ("trip", "reading", "energy"):
        name = f"{kind} Cabs"
        make_owner(client, name, f"token-{kind}")
        headers = {"Authorization": f"Bearer token-{kind}"}
        old = today - timedelta(days=20)
        far = today + timedelta(days=30)
        seed(
            client,
            name=name,
            trips=[("platform", old)] + ([("platform", far)] if kind == "trip" else []),
            odometer=[("manual", old)] + ([("manual", far)] if kind == "reading" else []),
            energy=[("platform", old)] + ([("platform", far)] if kind == "energy" else []),
        )
        f = ignored_of(client, headers)
        assert f["stale"] is True
        assert f["latest_data_day"] == old.isoformat() and f["days_since_data"] == 20
        assert old.isoformat() in f["message"]
        assert f["ignored"]["future_rows"] == 1 and f["ignored"]["after_retirement_rows"] == 0
        text = f["ignored"]["text"]
        assert numbers_in(text)[:1] == [1.0]
        assert today.isoformat() in text
        assert set(numbers_in(text)) <= {1.0, 0.0} | set(numbers_in(today.isoformat()))


def test_z2_nothing_is_judged_after_today(client, auth):
    today = now_ist().date()
    seed(
        client,
        trips=[("platform", today - timedelta(days=21)), ("platform", today - timedelta(days=20)), ("platform", today + timedelta(days=30))],
        odometer=[("manual", today - timedelta(days=21)), ("manual", today - timedelta(days=20)), ("manual", today + timedelta(days=30))],
    )
    rebuild_owner(client)
    with client.session_factory() as s:
        days = [r.day for r in s.scalars(select(DailyReconciliation))]
        assert days and max(days) <= today
        assert s.scalar(select(func.count()).select_from(Flag).where(Flag.last_as_of > today)) == 0
    body = report(client, auth)
    assert body["week_end"] == (today - timedelta(days=20)).isoformat()


def test_z3_today_counts_and_tomorrow_does_not(client, auth):
    today = now_ist().date()
    seed(client, trips=[("platform", today)])
    f = ignored_of(client, auth)
    assert f["latest_data_day"] == today.isoformat() and f["ignored"]["future_rows"] == 0
    make_owner(client, "B Cabs", "token-b")
    seed(client, name="B Cabs", trips=[("platform", today + timedelta(days=1))])
    other = ignored_of(client, {"Authorization": "Bearer token-b"})
    assert other["latest_data_day"] is None and other["ignored"]["future_rows"] == 1


def test_z4_rows_after_a_retirement_do_not_move_the_freshness_date(client, auth):
    from app.models import Vehicle

    today = now_ist().date()
    retired = today - timedelta(days=30)
    with client.session_factory() as s:
        owner = owner_of(s)
        a = make_car(s, owner, "KA01AA0001")
        b = make_car(s, owner, "KA01AA0002")
        a.retired_on = retired
        for car, day in ((a, retired + timedelta(days=5)), (a, retired - timedelta(days=1)), (b, today - timedelta(days=20))):
            at = datetime.combine(day, datetime.min.time()) + timedelta(hours=8)
            s.add(GpsTrip(owner_id=owner.id, vehicle_id=car.id, started_at=at, ended_at=at + timedelta(hours=1), distance_km=10, source="platform"))
        s.commit()
    f = ignored_of(client, auth)
    assert f["stale"] is True and f["latest_data_day"] == (today - timedelta(days=20)).isoformat()
    assert f["ignored"]["after_retirement_rows"] == 1 and f["ignored"]["future_rows"] == 0
    assert "1 rows dated after a car's retirement" in f["ignored"]["text"]


def test_z4_a_retired_car_with_all_rows_after_its_date_gives_no_latest_day(client, auth):
    today = now_ist().date()
    retired = today - timedelta(days=30)
    with client.session_factory() as s:
        owner = owner_of(s)
        car = make_car(s, owner, "KA01AA0001")
        car.retired_on = retired
        at = datetime.combine(retired + timedelta(days=5), datetime.min.time()) + timedelta(hours=8)
        s.add(GpsTrip(owner_id=owner.id, vehicle_id=car.id, started_at=at, ended_at=at + timedelta(hours=1), distance_km=10, source="platform"))
        s.commit()
    f = ignored_of(client, auth)
    assert f["latest_data_day"] is None and f["stale"] is False and f["ignored"]["after_retirement_rows"] == 1


def future_files(today):
    day = (today + timedelta(days=3)).isoformat()
    return {
        "trips": f"registration,started_at,ended_at,distance_km,source\nKA01AA0001,{day}T08:00:00,{day}T09:00:00,10,platform\n",
        "odometer": f"registration,recorded_at,reading_km\nKA01AA0001,{day}T12:00:00,5000\n",
        "energy": f"registration,occurred_at,event_type,energy_type,quantity,unit\nKA01AA0001,{day}T08:00:00,refuel,petrol,5,litre\n",
        "device_seen": f"registration,device_serial,seen_on\nKA01AA0001,CHIP-1,{day}\n",
    }


def test_z5_an_upload_with_a_future_row_loads_it_and_adds_an_info_issue(client, auth):
    today = now_ist().date()
    add_vehicles(client, auth)
    add_source(client, auth, "platform", "all_movement")
    for kind, text in future_files(today).items():
        result = post(client, auth, kind, text).json()
        assert result["loaded"] == 1 and result["rejected"] == 0, kind
        assert {"row": 2, "category": "info", "reason": "dated in the future"} in result["issues"], kind
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(GpsTrip)) == 1
        assert s.scalars(select(OdometerReading)).one().reading_km == 5000
        assert s.scalar(select(func.count()).select_from(EnergyEvent)) == 1
        assert s.scalar(select(func.count()).select_from(DeviceSeen)) == 1


def test_z6_a_later_rebuild_judges_the_stored_future_row(client, auth):
    today = now_ist().date()
    add_vehicles(client, auth)
    add_source(client, auth, "platform", "all_movement")
    first = (today + timedelta(days=3)).isoformat()
    before = (today + timedelta(days=2)).isoformat()
    post(client, auth, "odometer", f"registration,recorded_at,reading_km\nKA01AA0001,{before}T12:00:00,1000\nKA01AA0001,{first}T12:00:00,1100\n")
    post(client, auth, "trips", f"registration,started_at,ended_at,distance_km,source\nKA01AA0001,{first}T08:00:00,{first}T09:00:00,100,platform\n")
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(DailyReconciliation).where(DailyReconciliation.day >= today + timedelta(days=2))) == 0
    rebuild_owner(client, now=datetime.combine(today + timedelta(days=4), datetime.min.time()))
    with client.session_factory() as s:
        row = s.scalars(select(DailyReconciliation).where(DailyReconciliation.day == today + timedelta(days=3))).one()
        assert row.state != "no_data" and row.odo_km == 100


def test_z7_only_future_rows_give_no_latest_day_and_the_report_returns(client, auth):
    today = now_ist().date()
    seed(client, trips=[("platform", today + timedelta(days=5))], odometer=[("manual", today + timedelta(days=5))])
    rebuild_owner(client)
    body = report(client, auth)
    f = body["headline"]["freshness"]
    assert f["latest_data_day"] is None and f["stale"] is False and f["ignored"]["future_rows"] == 2
    assert body["week_start"] is None


def test_z8_another_owners_future_rows_are_not_counted(client, auth):
    today = now_ist().date()
    make_owner(client, "B Cabs", "token-b")
    seed(client, trips=[("platform", today - timedelta(days=1))])
    seed(client, name="B Cabs", trips=[("platform", today + timedelta(days=9))])
    assert ignored_of(client, auth)["ignored"] == {"future_rows": 0, "after_retirement_rows": 0, "text": None}
    assert ignored_of(client, {"Authorization": "Bearer token-b"})["ignored"]["future_rows"] == 1


def test_z9_no_such_rows_gives_zero_counts_and_a_read_writes_nothing(client, auth):
    today = now_ist().date()
    seed(client, trips=[("platform", today - timedelta(days=1))], odometer=[("manual", today - timedelta(days=1))])
    rebuild_owner(client)
    f = ignored_of(client, auth)
    assert f["ignored"] == {"future_rows": 0, "after_retirement_rows": 0, "text": None}

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    ignored_of(client, auth)
    assert counts() == before


def test_z_an_earlier_as_of_changes_the_ignored_count_and_not_the_stored_judgement(client, auth):
    seed(client, trips=[("platform", AS_OF - timedelta(days=1)), ("platform", AS_OF + timedelta(days=2))])
    f = fresh(client, auth)
    assert f["latest_data_day"] == "2026-12-09" and f["days_since_data"] == 1
    assert f["ignored"]["future_rows"] == 1
    assert f["ignored"]["text"].startswith("1 rows dated after 2026-12-10 and 0 rows")
