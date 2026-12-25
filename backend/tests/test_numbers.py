import json

import pytest
from sqlalchemy import func, select

from app.models import EnergyEvent, GpsTrip, OdometerReading, Upload, Vehicle, VehicleEvent
from test_notes import report
from test_upload import add_source, add_vehicles, auth, make_owner, post

ODO = "registration,recorded_at,reading_km\n"
TRIPS = "registration,started_at,ended_at,distance_km,source\n"
ENERGY = "registration,occurred_at,event_type,energy_type,quantity,unit\n"
EVENTS = "registration,kind,effective_at,new_energy_type,new_baseline_efficiency,new_efficiency_unit\n"


def counts(client):
    tables = (OdometerReading, GpsTrip, Upload, EnergyEvent, Vehicle, VehicleEvent)
    with client.session_factory() as s:
        return [s.scalar(select(func.count()).select_from(t)) for t in tables]


def setup(client, auth):
    add_vehicles(client, auth)
    add_source(client, auth)
    return counts(client)


def test_av1_a_thousands_separator_refuses_the_whole_file(client, auth):
    before = setup(client, auth)
    text = ODO + (
        "KA01AA0001,2026-12-01T08:00,1000\n"
        "KA01AA0001,2026-12-02T08:00,1100\n"
        "KA01AA0001,2026-12-03T08:00,1200\n"
        'KA01AA0001,2026-12-04T08:00,"1,50,000"\n'
        "KA01AA0001,2026-12-05T08:00,1300\n"
    )
    response = post(client, auth, "odometer", text)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "number_format"
    assert detail["line"] == 5 and detail["column"] == "reading_km" and detail["value"] == "1,50,000"
    assert "no commas" in detail["accepted"]
    assert "Line 5, column reading_km: '1,50,000' is not a plain number" in detail["message"]
    assert "Nothing was loaded." in detail["message"]
    assert counts(client) == before


def test_av2_a_decimal_comma_is_refused_not_stored_as_405(client, auth):
    before = setup(client, auth)
    response = post(client, auth, "energy", ENERGY + 'KA01AA0001,2026-12-01T08:00,refuel,petrol,"40,5",litre\n')
    assert response.status_code == 422
    assert response.json()["detail"]["value"] == "40,5"
    assert counts(client) == before


@pytest.mark.parametrize(
    "value",
    ["1.5E+05", "40 L", "NaN", "inf", "1 500", "1'500", "1_000", "+5", ".5", "5.", "١٢٣", "1e3", "-", "--5", "5-", "4 0"],
)
def test_av3_other_shapes_are_refused(client, auth, value):
    before = setup(client, auth)
    response = post(client, auth, "odometer", ODO + f"KA01AA0001,2026-12-01T08:00,{value}\n")
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "number_format" and detail["value"] == value
    assert counts(client) == before


@pytest.mark.parametrize("value", ["150000", "40.5", " 100 ", "0", "0.25"])
def test_av3_plain_shapes_load(client, auth, value):
    setup(client, auth)
    response = post(client, auth, "odometer", ODO + f'KA01AA0001,2026-12-01T08:00,"{value}"\n')
    assert response.status_code == 200
    assert response.json()["loaded"] == 1


def test_av3_a_negative_stays_a_row_rejection(client, auth):
    setup(client, auth)
    text = ODO + "KA01AA0001,2026-12-01T08:00,-5\nKA01AA0001,2026-12-02T08:00,1000\n"
    body = post(client, auth, "odometer", text).json()
    assert body["loaded"] == 1 and body["rejected"] == 1
    assert "must be at least 0" in body["issues"][0]["reason"]


def test_av4_a_mixed_file_is_refused_at_its_bad_line(client, auth):
    before = setup(client, auth)
    rows = "".join(f"KA01AA0001,2026-11-{(i % 28) + 1:02d}T08:{i // 28:02d},{1000 + i}\n" for i in range(39))
    rows += "KA01AA0001,2026-12-10T08:00,12 000\n"
    response = post(client, auth, "odometer", ODO + rows)
    assert response.status_code == 422
    assert response.json()["detail"]["line"] == 41
    assert counts(client) == before


def test_av5_each_kind_names_its_own_column(client, auth):
    before = setup(client, auth)
    trips = post(client, auth, "trips", TRIPS + "KA01AA0001,2026-12-01T08:00,2026-12-01T09:00,2O,platform\n")
    assert trips.status_code == 422 and trips.json()["detail"]["column"] == "distance_km"
    vehicles = post(client, auth, "vehicles", "registration,model,energy_type,baseline_efficiency,efficiency_unit,capacity\nKA09ZZ9999,X,petrol,18,km/l,4 5\n")
    assert vehicles.status_code == 422 and vehicles.json()["detail"]["column"] == "capacity"
    events = post(
        client,
        auth,
        "vehicle_events",
        EVENTS + "KA01AA0001,energy_type_change,2026-12-01T08:00,cng,1.2E1,km/kg\n",
    )
    assert events.status_code == 422 and events.json()["detail"]["column"] == "new_baseline_efficiency"
    seen = post(
        client,
        auth,
        "device_seen",
        "registration,device_serial,seen_on\nKA01AA0001,D1,2026-12-01\n",
    )
    assert seen.status_code == 200 and seen.json()["numbers_read"] is None
    assert counts(client)[:2] == before[:2] and counts(client)[3:] == before[3:]
    assert counts(client)[2] == before[2] + 1


def test_av6_the_smallest_and_largest_values_are_reported_stored_and_listed(client, auth):
    setup(client, auth)
    text = ODO + (
        "KA01AA0001,2026-12-01T08:00,100200\n"
        "KA01AA0001,2026-12-02T08:00,100950\n"
        "KA01AA0001,2026-12-03T08:00,100400.5\n"
    )
    body = post(client, auth, "odometer", text, name="odo.csv").json()
    assert body["numbers_read"] == [{"column": "reading_km", "unit": "km", "min": 100200.0, "max": 100950.0, "rows": 3}]
    with client.session_factory() as s:
        upload = s.scalars(select(Upload).where(Upload.kind == "odometer")).one()
        assert json.loads(upload.numbers_read) == body["numbers_read"]
    row = [r for r in report(client, auth)["checks"]["recent_uploads"] if r["kind"] == "odometer"][0]
    assert row["numbers_read"] == body["numbers_read"]
    assert row["numbers_text"] == "reading_km 100200 to 100950 km (3 values)"


def test_av6_a_single_value_and_decimals_in_the_text(client, auth):
    setup(client, auth)
    post(client, auth, "odometer", ODO + "KA01AA0001,2026-12-01T08:00,1000.5\n")
    row = report(client, auth)["checks"]["recent_uploads"][0]
    assert row["numbers_text"] == "reading_km 1000.5 to 1000.5 km (1 value)"


def test_av7_units_are_never_mixed_in_one_range(client, auth):
    add_vehicles(client, auth, ("KA01AA0001,Dzire,petrol,18,km/l", "KA02EV0002,Tigor EV,ev,6.5,km/kWh"))
    text = ENERGY + (
        "KA01AA0001,2026-12-01T08:00,refuel,petrol,30,litre\n"
        "KA01AA0001,2026-12-02T08:00,refuel,petrol,10,litre\n"
        "KA02EV0002,2026-12-01T08:00,charge,ev,45,kWh\n"
    )
    body = post(client, auth, "energy", text).json()
    entries = [e for e in body["numbers_read"] if e["column"] == "quantity"]
    assert entries == [
        {"column": "quantity", "unit": "litre", "min": 10.0, "max": 30.0, "rows": 2},
        {"column": "quantity", "unit": "kWh", "min": 45.0, "max": 45.0, "rows": 1},
    ]
    row = report(client, auth)["checks"]["recent_uploads"][0]
    assert "quantity 10 to 30 litre (2 values); quantity 45 to 45 kWh (1 value)" == row["numbers_text"]


def test_av7_the_vehicles_file_reads_capacity_in_its_energy_unit_and_unstated_units(client, auth):
    header = "registration,model,energy_type,baseline_efficiency,efficiency_unit,capacity\n"
    body = post(
        client,
        auth,
        "vehicles",
        header + "KA01AA0001,A,petrol,18,km/l,40\nKA02CC0002,B,cng,25,km/kg,12\nKA03XX0003,C,petrol,18,km/mile,35\n",
    ).json()
    capacity = [e for e in body["numbers_read"] if e["column"] == "capacity"]
    assert {e["unit"] for e in capacity} == {"litre", "kg", None}
    baseline = [e for e in body["numbers_read"] if e["column"] == "baseline_efficiency"]
    assert {e["unit"] for e in baseline} == {"km/l", "km/kg", "km/mile"}
    row = report(client, auth)["checks"]["recent_uploads"][0]
    assert "unit not stated" in row["numbers_text"]
    assert "None" not in row["numbers_text"] and " 0 " not in row["numbers_text"]


def test_av8_a_bad_date_is_refused_before_a_bad_number(client, auth):
    before = setup(client, auth)
    response = post(client, auth, "odometer", ODO + "KA01AA0001,04/05/2026,1,000\n")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "date_format"
    assert counts(client) == before


def test_av9_a_column_that_is_not_in_the_header_is_not_scanned(client, auth):
    setup(client, auth)
    body = post(client, auth, "energy", ENERGY + "KA01AA0001,2026-12-01T08:00,refuel,petrol,20,litre\n").json()
    assert {e["column"] for e in body["numbers_read"]} == {"quantity"}
    other = post(client, auth, "energy", ENERGY.strip() + ",notes\nKA01AA0001,2026-12-02T08:00,refuel,petrol,20,litre,\"1,500 or so\"\n")
    assert other.status_code == 200


def test_av10_two_owners_see_their_own_and_a_read_writes_nothing(client, auth):
    setup(client, auth)
    post(client, auth, "odometer", ODO + "KA01AA0001,2026-12-01T08:00,1000\n")
    other = make_owner(client, "B Cabs", "token-b")
    assert report(client, other)["checks"]["recent_uploads"] == []
    before = counts(client)
    with client.session_factory() as s:
        stored = s.scalars(select(Upload.numbers_read).order_by(Upload.id)).all()
    report(client, auth)
    report(client, other)
    assert counts(client) == before
    with client.session_factory() as s:
        assert s.scalars(select(Upload.numbers_read).order_by(Upload.id)).all() == stored
