from datetime import date, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import func, select

from app.config import Settings
from app.engine.fleet import build_source_units
from app.models import (
    DailyReconciliation,
    EnergyPrice,
    FleetNotice,
    GpsTrip,
    OdometerReading,
    Owner,
    SteadyRatio,
    SteadyRatioConfirmation,
    TripSource,
    Vehicle,
)
from app.notes import NOTE_REGISTER
from app.services.rebuild import rebuild
from test_report import report
from test_summary import summary
from test_upload import add_vehicles, auth, make_owner, post

NOW = datetime(2026, 12, 1, 9)
START = date(2026, 11, 1)
TRIPS = "registration,started_at,ended_at,distance_km,source\n"


def owner_of(session, name="A Cabs"):
    return session.scalars(select(Owner).where(Owner.name == name)).one()


def make(session, owner, registration, gps, days=30, source="platform", coverage="all_movement", start=START):
    if session.scalars(
        select(TripSource).where(TripSource.owner_id == owner.id, TripSource.name == source)
    ).first() is None:
        session.add(TripSource(owner_id=owner.id, name=source, coverage=coverage))
    car = Vehicle(
        owner_id=owner.id,
        registration=registration,
        model="Dzire",
        energy_type="petrol",
        baseline_efficiency=18,
        efficiency_unit="km/l",
    )
    session.add(car)
    session.flush()
    first = datetime.combine(start - timedelta(days=1), datetime.min.time()) + timedelta(hours=12)
    session.add(OdometerReading(owner_id=owner.id, vehicle_id=car.id, recorded_at=first, reading_km=1000.0))
    for i in range(days):
        noon = datetime.combine(start + timedelta(days=i), datetime.min.time()) + timedelta(hours=12)
        session.add(
            OdometerReading(
                owner_id=owner.id, vehicle_id=car.id, recorded_at=noon, reading_km=1000.0 + 100.0 * (i + 1)
            )
        )
        session.add(
            GpsTrip(
                owner_id=owner.id,
                vehicle_id=car.id,
                started_at=noon - timedelta(hours=4),
                ended_at=noon - timedelta(hours=3),
                distance_km=gps,
                source=source,
            )
        )
    session.flush()
    return car


def plates(count, offset=0):
    letters = "ABCDEFGHJKLMNPRSTUVWXYZ"
    return [f"{letters[(i + offset) % 23]}{letters[(i * 3 + offset) % 23]}0{i + 1}ZQ{i + 5}{i + 3}00" for i in range(count)]


def fleet(client, gps_list, source="platform", price=False, other=None):
    with client.session_factory() as s:
        owner = owner_of(s)
        cars = [make(s, owner, p, g, source=source) for p, g in zip(plates(len(gps_list)), gps_list)]
        extra = []
        if other:
            extra = [make(s, owner, f"ZZ99YY{i}00{i}", g, source="other") for i, g in enumerate(other)]
        if price:
            s.add(
                EnergyPrice(
                    owner_id=owner.id,
                    energy_type="petrol",
                    unit="litre",
                    price_per_unit=100.0,
                    currency="INR",
                    effective_from=date(2026, 10, 1),
                    created_at=datetime(2026, 12, 1),
                )
            )
        s.commit()
        rebuild(s, owner.id, {c.id for c in cars + extra}, None, NOW, "data_changed")
        s.commit()
        return [c.id for c in cars], [c.id for c in extra]


def flags_of(client, ids, kinds=("distance_persistent", "distance_cumulative")):
    headers = {"Authorization": "Bearer token-a"}
    rows = []
    for vid in ids:
        for f in client.get("/flags", params={"vehicle_id": vid}, headers=headers).json():
            if f["kind"] in kinds:
                rows.append(client.get(f"/flags/{f['id']}", headers=headers).json())
    return rows


def units_of(client, auth):
    return report(client, auth)["checks"]["source_unit"]


def stored_notes(client):
    with client.session_factory() as s:
        return list(s.scalars(select(FleetNotice).where(FleetNotice.problem == "source_unit").order_by(FleetNotice.id)))


def steady_status(client, ids):
    with client.session_factory() as s:
        return {r.vehicle_id: r.status for r in s.scalars(select(SteadyRatio).where(SteadyRatio.vehicle_id.in_(ids)))}


def test_bd1_ten_cars_at_62_percent_give_one_source_note_and_ten_flags_without_money(client, auth):
    ids, _ = fleet(client, [62.0] * 10, price=True)
    with client.session_factory() as s:
        rows = list(s.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id.in_(ids))))
    states = {(r.state, r.problem) for r in rows if r.state != "no_data"}
    assert ("gap", "gps_shortfall") in states
    block = units_of(client, auth)
    assert len(block["items"]) == 1
    item = block["items"][0]
    assert item["source"] == "platform" and item["label"] == "miles" and item["factor"] == 0.6214
    assert len(item["vehicle_ids"]) == 10 and item["per_car"] is False
    assert round(item["ratio"] * 100) == 62 and item["days"] == 28
    assert item["text"] == (
        f"All 10 cars on platform read about 62.0 percent of the odometer over 28 days "
        f"({item['gps_km']:.1f} km of GPS against {item['odo_km']:.1f} km). That is close to a miles "
        "conversion, so the source may report miles. Nothing was converted; check the unit of the source."
    )
    assert block["text"] == item["text"]
    flags = flags_of(client, ids)
    assert len(flags) >= 20 and {f["kind"] for f in flags} == {"distance_persistent", "distance_cumulative"}
    for flag in flags:
        assert flag["explanation"].startswith(item["text"])
        assert flag["explanation"].endswith("Not estimated: the source may report another unit.")
        assert flag["facts"]["source_unit"]["source"] == "platform"
        assert flag["facts"]["value_withheld"] == "source_unit"
        assert flag.get("estimated_value") is None
    body = report(client, auth)
    assert all(c["estimated_value"] is None and c["value_withheld"] is True for c in body["cars"])
    assert body["headline"]["estimated_value_total"] is None
    listed = body["headline"]["value_not_estimated"]
    assert len(listed["cars"]) == 10
    assert listed["text"] == "10 cars are not in this total: the source may report another unit"
    assert set(steady_status(client, ids).values()) == {"withheld_unit"}


def test_bd1b_a_car_on_another_source_is_the_only_one_in_the_total(client, auth):
    ids, other = fleet(client, [62.0] * 10, price=True, other=[86.0])
    body = report(client, auth)
    car = next(c for c in body["cars"] if c["vehicle_id"] == other[0])
    assert car["flagged"] and car["estimated_value"] is not None and car["value_withheld"] is False
    assert body["headline"]["estimated_value_total"] == car["estimated_value"]
    assert len(body["headline"]["value_not_estimated"]["cars"]) == 10
    assert [i["source"] for i in units_of(client, auth)["items"]] == ["platform"]
    assert all("source_unit" not in f["facts"] for f in flags_of(client, other))


def test_bd1c_the_note_is_in_the_headline_and_checks_not_in_the_fleet_notices(client, auth):
    fleet(client, [62.0] * 10)
    body = report(client, auth)
    assert body["headline"]["source_unit"] == {**body["checks"]["source_unit"], "period_text": body["headline"]["source_unit"]["period_text"]}
    assert body["headline"]["source_unit"]["items"]
    assert body["notices"] == []
    assert client.get("/fleet/notices", headers=auth).json() == []
    assert "source_unit" in {e["kind"] for e in NOTE_REGISTER}


def test_bd2_two_cars_get_a_note_each_and_nothing_is_held_or_withheld(client, auth):
    ids, _ = fleet(client, [62.0, 62.0], price=True)
    block = units_of(client, auth)
    assert len(block["items"]) == 2 and all(i["per_car"] for i in block["items"])
    assert all(i["text"].endswith("A single car can also have a real gap.") for i in block["items"])
    assert set(steady_status(client, ids).values()) != {"withheld_unit"}
    assert "withheld_unit" not in steady_status(client, ids).values()
    flags = flags_of(client, ids)
    assert flags
    for flag in flags:
        assert flag["explanation"].startswith("This car alone reads about 62.0 percent of the odometer; a single car can also have a real gap. ")
        assert "value_withheld" not in flag["facts"]
        assert flag.get("estimated_value") is not None
    body = report(client, auth)
    assert body["headline"]["value_not_estimated"]["cars"] == []
    assert body["headline"]["estimated_value_total"] is not None


def test_bd3_one_car_off_the_ratio_means_no_source_note(client, auth):
    ids, _ = fleet(client, [62.0] * 9 + [95.0])
    assert units_of(client, auth)["items"] == []
    assert stored_notes(client) == []
    assert "withheld_unit" not in steady_status(client, ids).values()
    flags = flags_of(client, ids[:9])
    assert flags and all(not f["explanation"].startswith("All") for f in flags)


def test_bd4_ratios_off_the_band_give_no_note(client, auth):
    fleet(client, [55.0, 55.0, 70.0, 70.0, 55.0])
    assert units_of(client, auth)["items"] == []


def test_bd5_a_car_with_too_few_compared_days_is_not_counted(client, auth):
    with client.session_factory() as s:
        owner = owner_of(s)
        cars = [make(s, owner, p, 62.0) for p in plates(2)]
        short = make(s, owner, "ZZ99YY0099", 62.0, days=5, start=START + timedelta(days=24))
        s.commit()
        rebuild(s, owner.id, {c.id for c in cars + [short]}, None, NOW, "data_changed")
        s.commit()
        short_id = short.id
    items = units_of(client, auth)["items"]
    assert len(items) == 2 and all(i["per_car"] for i in items)
    assert short_id not in {v for i in items for v in i["vehicle_ids"]}


def test_bd6_a_confirmed_ratio_stays_confirmed_in_a_noted_source(client, auth):
    ids, _ = fleet(client, [62.0] * 4)
    with client.session_factory() as s:
        owner = owner_of(s)
        s.add(
            SteadyRatioConfirmation(
                owner_id=owner.id, vehicle_id=ids[0], ratio=0.38, confirmed_at=NOW, note="checked"
            )
        )
        s.commit()
        rebuild(s, owner.id, set(ids), None, NOW, "data_changed")
        s.commit()
    status = steady_status(client, ids)
    assert status[ids[0]] != "withheld_unit"
    assert all(status[i] == "withheld_unit" for i in ids[1:])
    assert len(units_of(client, auth)["items"]) == 1


def test_bd7_a_corrected_feed_clears_the_note_and_brings_back_value_and_proposals(client, auth):
    ids, _ = fleet(client, [62.0] * 10, price=True)
    assert set(steady_status(client, ids).values()) == {"withheld_unit"}
    with client.session_factory() as s:
        for trip in s.scalars(select(GpsTrip).where(GpsTrip.vehicle_id.in_(ids))):
            trip.distance_km = 85.0
        s.commit()
        rebuild(s, owner_of(s).id, set(ids[:1]), None, NOW, "data_changed")
        s.commit()
    assert units_of(client, auth)["items"] == []
    assert "withheld_unit" not in steady_status(client, ids).values()
    flags = flags_of(client, ids)
    assert flags
    for flag in flags:
        assert "source_unit" not in flag["facts"] and "Not estimated" not in flag["explanation"]
        assert not flag["explanation"].startswith("All 10 cars")
    persistent = [f for f in flags if f["kind"] == "distance_persistent"]
    assert persistent and all(f.get("estimated_value") is not None for f in persistent)
    body = report(client, auth)
    assert body["headline"]["value_not_estimated"]["cars"] == []


def test_bd8_other_sources_and_other_problem_days_are_not_read():
    settings = Settings()
    latest = date(2026, 11, 30)

    def row(vehicle, day, source="platform", state="gap", problem="gps_shortfall", gps=62.0, odo=100.0):
        return SimpleNamespace(
            vehicle_id=vehicle, day=day, trip_source=source, state=state, problem=problem,
            gps_km=gps, odo_km=odo, counts_for_persistence=True, settling=False,
        )

    days = [latest - timedelta(days=i) for i in range(10)]
    rows = [row(v, d) for v in (1, 2, 3) for d in days]
    assert len(build_source_units(rows, {1, 2, 3}, settings, latest)) == 1
    elsewhere = [row(v, d, source="other") for v in (1, 2, 3) for d in days]
    assert [n["car_checks"][0]["source"] for n in build_source_units(elsewhere, {1, 2, 3}, settings, latest)] == ["other"]
    exceeds = [row(v, d, state="problem", problem="gps_exceeds_odometer") for v in (1, 2, 3) for d in days]
    assert build_source_units(exceeds, {1, 2, 3}, settings, latest) == []
    lost = [row(v, d, gps=10.0) for v in (1, 2, 3) for d in days]
    assert build_source_units(lost, {1, 2, 3}, settings, latest) == []
    ok_days = [row(v, d, state="ok", problem="none", gps=62.0) for v in (1, 2, 3) for d in days]
    assert len(build_source_units(ok_days, {1, 2, 3}, settings, latest)) == 1
    assert [n["vehicle_ids"] for n in build_source_units(rows, {1, 2}, settings, latest)] == [[1], [2]]
    assert build_source_units(rows, {1, 2, 3}, settings, None) == []


def test_bd9_another_owner_is_never_read_and_a_get_writes_nothing(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    with client.session_factory() as s:
        b = owner_of(s, "B Cabs")
        cars = [make(s, b, f"MH12AA000{i}", 62.0) for i in range(3)]
        s.commit()
        rebuild(s, b.id, {c.id for c in cars}, None, NOW, "data_changed")
        s.commit()
    ids, _ = fleet(client, [62.0, 95.0])
    assert [len(i["vehicle_ids"]) for i in units_of(client, other)["items"]] == [3]
    mine = units_of(client, auth)["items"]
    assert all(set(i["vehicle_ids"]) <= set(ids) for i in mine)
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (FleetNotice, SteadyRatio)]
    report(client, auth)
    summary(client, auth)
    client.get("/fleet/summary.csv", headers=auth)
    with client.session_factory() as s:
        assert [s.scalar(select(func.count()).select_from(t)) for t in (FleetNotice, SteadyRatio)] == before


def test_bd10_the_trip_upload_states_its_distance_unit(client, auth):
    add_vehicles(client, auth)
    client.post("/sources", json={"name": "platform", "coverage": "all_movement"}, headers=auth)
    body = post(
        client, auth, "trips", TRIPS + "KA01AA0001,2026-12-01T08:00:00,2026-12-01T09:00:00,20,platform\n"
    ).json()
    assert body["distance_unit"] == "km"
    other = post(client, auth, "odometer", "registration,recorded_at,reading_km\nKA01AA0001,2026-12-01T08:00,1000\n").json()
    assert "distance_unit" not in other


def test_bd11_a_lost_gps_car_is_not_compared_and_the_other_nine_reach_the_note(client, auth):
    ids, _ = fleet(client, [62.0] * 9 + [10.0])
    items = units_of(client, auth)["items"]
    assert len(items) == 1 and len(items[0]["vehicle_ids"]) == 9
    assert ids[9] not in items[0]["vehicle_ids"]
    assert items[0]["text"].startswith("All 9 cars on platform")


def test_bd13_a_checked_flag_keeps_its_state_when_the_note_is_in_place(client, auth):
    ids, _ = fleet(client, [62.0] * 4)
    flag = next(f for f in flags_of(client, ids[:1], ("distance_persistent",)))
    done = client.post(f"/flags/{flag['id']}/check", json={"note": "asked the manager"}, headers=auth)
    assert done.status_code == 200
    assert client.post("/rebuild", headers=auth).status_code == 200
    again = client.get(f"/flags/{flag['id']}", headers=auth).json()
    assert again["checked_at"] is not None and again["checked_note"] == "asked the manager"
    assert again["status"] == "open" and again["explanation"].startswith("All 4 cars")
    assert report(client, auth)["headline"]["checked_building"] is not None


def test_bd_the_summary_and_the_csv_carry_the_note_and_the_not_estimated_line(client, auth):
    ids, _ = fleet(client, [62.0] * 4, price=True)
    body = summary(client, auth)
    assert body["value_not_estimated"]["text"] == "4 cars are not in this total: the source may report another unit"
    note = units_of(client, auth)["items"][0]["text"]
    assert all(note in c["caveat_lines"] for c in body["cars"])
    csv_text = client.get("/fleet/summary.csv", headers=auth).text
    assert "value_not_estimated" in csv_text.splitlines()[0]
    assert "4 cars are not in this total" in csv_text and note in csv_text


def test_bd_settings_have_their_ranges_and_need_no_note(client, auth):
    for key, low, high in (("unit_days", 7, 90), ("unit_min_days", 3, 28), ("unit_min_cars", 2, 10), ("unit_band", 0.02, 0.25)):
        assert client.put("/settings", json={key: high * 2}, headers=auth).status_code == 422
        assert client.put("/settings", json={key: low / 10}, headers=auth).status_code == 422
        assert client.put("/settings", json={key: high}, headers=auth).status_code == 200
    assert client.put("/settings", json={"unit_min_cars": 4, "unit_band": 0.1}, headers=auth).status_code == 200
