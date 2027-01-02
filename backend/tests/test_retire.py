from datetime import date, datetime, timedelta

from sqlalchemy import select

from app.models import DailyReconciliation, Flag, FleetNotice, OdometerReading
from app.services.rebuild import rebuild
from test_fleet import five_cars, outage_cars
from test_report import build, report
from test_upload import VEHICLE_HEADER, add_source, add_vehicles, auth, make_owner, post


def retire(client, auth, car_id, day, **extra):
    return client.post(f"/vehicles/{car_id}/retire", json={"retired_on": day, **extra}, headers=auth)


def test_p1_retiring_a_flagged_car_ends_its_flags_and_keeps_them(client, auth):
    ids = build(client, ["OOOGGG"])
    before = client.get("/flags", headers=auth).json()
    assert before and all(f["status"] == "open" for f in before)
    response = retire(client, auth, ids[0], "2026-11-06", note="sold")
    assert response.status_code == 200 and response.json()["retired_on"] == "2026-11-06"
    flags = client.get("/flags", headers=auth).json()
    assert len(flags) == len(before) and all(f["status"] == "ended" for f in flags)
    assert all(f["explanation"].startswith("Car retired on 2026-11-06. ") for f in flags)
    with client.session_factory() as s:
        stored = list(s.scalars(select(Flag)))
        assert all(f.facts["car_retired"] == "2026-11-06" for f in stored)
    body = report(client, auth)
    car = body["cars"][0]
    assert car["retired_on"] == "2026-11-06" and car["flags"]
    assert client.get("/vehicles", headers=auth).json()[0]["retired_on"] == "2026-11-06"
    again = retire(client, auth, ids[0], "2026-11-06")
    assert again.status_code == 200
    assert [f["explanation"] for f in client.get("/flags", headers=auth).json()] == [
        f["explanation"] for f in flags
    ]


def test_p2_no_no_data_rows_after_the_retirement_date(client, auth):
    ids = build(client, ["O" * 12, "O" * 6])
    with client.session_factory() as s:
        late = [
            r.day
            for r in s.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id == ids[1]))
            if r.state == "no_data"
        ]
    assert late
    assert retire(client, auth, ids[1], "2026-11-04").status_code == 200
    with client.session_factory() as s:
        days = [
            r.day for r in s.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id == ids[1]))
        ]
        other = [
            r.day for r in s.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id == ids[0]))
        ]
    assert max(days) == date(2026, 11, 4)
    assert max(other) == date(2026, 11, 12)


def eleven(client, auth, count):
    rows = [f"KA{i:02d}ZZ{i * 111:04d},Dzire,petrol,18,km/l" for i in range(1, count + 1)]
    return [r.split(",")[0] for r in rows], rows


def test_p3_the_cap_counts_live_cars_only(client, auth):
    registrations, rows = eleven(client, auth, 10)
    assert post(client, auth, "vehicles", VEHICLE_HEADER + "\n".join(rows) + "\n").json()["loaded"] == 10
    new = "KA99XX9999,Dzire,petrol,18,km/l\n"
    refused = post(client, auth, "vehicles", VEHICLE_HEADER + new).json()
    assert refused["loaded"] == 0 and refused["rejected"] == 1
    assert refused["issues"][0]["reason"] == "fleet limit of 10 cars reached"
    first = client.get("/vehicles", headers=auth).json()[0]["id"]
    assert retire(client, auth, first, "2026-11-01").status_code == 200
    accepted = post(client, auth, "vehicles", VEHICLE_HEADER + new).json()
    assert accepted["loaded"] == 1
    again = post(client, auth, "vehicles", VEHICLE_HEADER + "KA98XX9998,Dzire,petrol,18,km/l\n").json()
    assert again["loaded"] == 0 and again["rejected"] == 1


def test_p4_unretiring_at_the_cap_is_refused(client, auth):
    registrations, rows = eleven(client, auth, 10)
    post(client, auth, "vehicles", VEHICLE_HEADER + "\n".join(rows) + "\n")
    first = client.get("/vehicles", headers=auth).json()[0]["id"]
    retire(client, auth, first, "2026-11-01")
    post(client, auth, "vehicles", VEHICLE_HEADER + "KA99XX9999,Dzire,petrol,18,km/l\n")
    response = client.delete(f"/vehicles/{first}/retire", headers=auth)
    assert response.status_code == 409 and response.json()["detail"]["sentence"] == "Fleet limit of 10 cars reached. Nothing was changed."
    last = [v for v in client.get("/vehicles", headers=auth).json() if v["registration"] == "KA99XX9999"][0]
    retire(client, auth, last["id"], "2026-11-02")
    freed = client.delete(f"/vehicles/{first}/retire", headers=auth)
    assert freed.status_code == 200 and freed.json()["retired_on"] is None
    assert client.delete(f"/vehicles/{first}/retire", headers=auth).status_code == 409


def test_p5_rows_after_the_date_are_stored_and_not_judged(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth, "platform", "all_movement")
    car = client.get("/vehicles", headers=auth).json()[0]["id"]
    odo = "registration,recorded_at,reading_km\n" + "".join(
        f"KA01AA0001,2026-11-0{d}T12:00:00,{1000 + 100 * d}\n" for d in range(1, 5)
    )
    trips = "registration,started_at,ended_at,distance_km,source\n" + "".join(
        f"KA01AA0001,2026-11-0{d}T08:00:00,2026-11-0{d}T09:00:00,100,platform\n" for d in range(2, 5)
    )
    post(client, auth, "trips", trips)
    post(client, auth, "odometer", odo)
    assert retire(client, auth, car, "2026-11-03").status_code == 200
    with client.session_factory() as s:
        before = {
            r.day: (r.state, r.problem, r.odo_km, r.gps_km)
            for r in s.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id == car))
        }
    late = "registration,recorded_at,reading_km\nKA01AA0001,2026-11-08T12:00:00,5000\n"
    result = post(client, auth, "odometer", late).json()
    assert result["loaded"] == 1 and result["rejected"] == 0
    assert result["issues"] == [{"row": 2, "category": "info", "reason": "after retirement date"}]
    with client.session_factory() as s:
        assert s.scalars(select(OdometerReading).where(OdometerReading.reading_km == 5000)).one()
        after = {
            r.day: (r.state, r.problem, r.odo_km, r.gps_km)
            for r in s.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id == car))
        }
    assert after == before and max(after) == date(2026, 11, 3)
    assert client.get("/flags", headers=auth).json() == []


def test_p6_the_fleet_notice_counts_a_retired_car_only_up_to_its_date(session):
    owner, cars = outage_cars(session, five_cars())
    assessed = {n.day: n.cars_assessed for n in session.scalars(select(FleetNotice)) if n.kind == "notice"}
    assert set(assessed.values()) == {5}
    cars[4].retired_on = date(2026, 11, 10)
    session.commit()
    rebuild(session, owner.id, {c.id for c in cars}, None, datetime(2026, 12, 20, 9), "data_changed")
    session.commit()
    notices = {n.day: n for n in session.scalars(select(FleetNotice)) if n.kind == "notice"}
    assert notices and {n.cars_assessed for n in notices.values()} == {4}
    assert all(cars[4].id not in n.vehicle_ids for n in notices.values())


def test_p7_a_future_date_is_422_and_another_owners_car_is_404(client, auth):
    ids = build(client, ["OOO"])
    tomorrow = (datetime.now() + timedelta(days=3)).date().isoformat()
    assert retire(client, auth, ids[0], tomorrow).status_code == 422
    other = make_owner(client, "B Cabs", "token-b")
    assert retire(client, other, ids[0], "2026-11-02").status_code == 404
    assert client.delete(f"/vehicles/{ids[0]}/retire", headers=other).status_code == 404
    assert client.get("/vehicles", headers=auth).json()[0]["retired_on"] is None


def test_p_a_retired_car_leaves_a_later_week_unless_it_has_a_flag_in_it(client, auth):
    ids = build(client, ["OOO" + "GGG" + "O" * 6, "O" * 12, "O" * 12])
    assert retire(client, auth, ids[1], "2026-11-03").status_code == 200
    assert retire(client, auth, ids[0], "2026-11-07").status_code == 200
    body = report(client, auth)
    assert body["week_end"] == "2026-11-12"
    listed = {c["vehicle_id"] for c in body["cars"]}
    assert listed == {ids[0], ids[2]}
    earlier = report(client, auth, end="2026-11-03")
    assert {c["vehicle_id"] for c in earlier["cars"]} == set(ids)
