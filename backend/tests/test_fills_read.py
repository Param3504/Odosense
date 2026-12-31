from datetime import timedelta

from sqlalchemy import func, select

from app.models import EnergyEvent, Upload
from app.timeutil import now_ist
from test_registration_record import PLATES
from test_report import report
from test_upload import add_vehicles, auth, make_owner, post

ODO = "registration,recorded_at,reading_km\n"
WITH_FULL = "registration,occurred_at,event_type,quantity,unit,is_full\n"
WITHOUT_FULL = "registration,occurred_at,event_type,quantity,unit\n"
NO_COLUMN = (
    "This file has no is_full values. Every fill was read as a full fill, which is how a missing "
    "value is read. If some of these fills were partial, add an is_full column (true or false); "
    "energy gaps are judged between full fills."
)


def cars(client, auth, count=3, ev=False):
    rows = [f"{p},Dzire,petrol,18,km/l" for p in PLATES[:count]]
    if ev:
        rows.append(f"{PLATES[count]},Nexon,ev,6,km/kWh")
    add_vehicles(client, auth, tuple(rows))
    plates = list(PLATES[: count + (1 if ev else 0)])
    text = ODO + "".join(
        f"{p},2026-11-{d:02d}T20:00:00,{1000 + 100 * d}\n" for p in plates for d in range(1, 11)
    )
    assert post(client, auth, "odometer", text).status_code == 200
    return plates


def fills(client, auth, rows, header=WITH_FULL):
    return post(client, auth, "energy", header + "\n".join(rows) + "\n")


def petrol(plate, day, quantity=30, full=None):
    suffix = "" if full is None else f",{full}"
    return f"{plate},2026-11-{day:02d}T13:00:00,refuel,{quantity},litre{suffix}"


def test_bc1_a_file_with_no_is_full_column_says_so_and_reads_every_fill_as_full(client, auth):
    plates = cars(client, auth)
    rows = [petrol(p, d) for p in plates for d in (3, 5, 8)] + [petrol(plates[0], 9)]
    body = fills(client, auth, rows, WITHOUT_FULL).json()
    read = body["fills_read"]
    assert read["column_present"] is False and read["full"] == 0 and read["partial"] == 0
    assert read["not_stated"] == 10 and read["message"] == NO_COLUMN
    assert sum(c["not_stated"] for c in read["by_car"]) == 10
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(EnergyEvent).where(EnergyEvent.is_full.is_(True))) == 10
    assert report(client, auth)["checks"]["fills_no_full"]["cars"] == []


def test_bc1_a_blank_column_reads_the_same_way(client, auth):
    plates = cars(client, auth)
    body = fills(client, auth, [petrol(plates[0], 3, full=""), petrol(plates[1], 3, full="")]).json()
    assert body["fills_read"]["column_present"] is True and body["fills_read"]["not_stated"] == 2
    assert body["fills_read"]["message"] == NO_COLUMN


def test_bc2_every_row_false_says_none_is_full_and_lists_every_car(client, auth):
    plates = cars(client, auth)
    rows = [petrol(p, d, full="false") for p in plates for d in (4, 6, 8)]
    body = fills(client, auth, rows).json()
    read = body["fills_read"]
    assert read["full"] == 0 and read["partial"] == 9 and read["not_stated"] == 0
    assert read["message"] == (
        "No row in this file is marked as a full fill; energy cannot be judged from it until at least one is."
    )
    assert [c["partial"] for c in read["by_car"]] == [3, 3, 3]
    listed = report(client, auth)["checks"]["fills_no_full"]
    assert {c["registration"] for c in listed["cars"]} == set(plates)
    first = next(c for c in listed["cars"] if c["registration"] == plates[0])
    assert first["fills"] == 3 and first["quantity"] == 90 and first["unit"] == "litre"
    assert first["text"] == (
        f"{plates[0]}: 3 fills in the last {first['days']} days (90.00 litre) and none is marked full, "
        "so energy cannot be judged until one is."
    )


def test_bc3_one_full_fill_per_car_gives_no_message_and_lists_nobody(client, auth):
    plates = cars(client, auth)
    rows = []
    for p in plates:
        rows += [petrol(p, 3, full="true"), petrol(p, 5, full="false"), petrol(p, 8, full="false")]
    body = fills(client, auth, rows).json()
    assert body["fills_read"]["message"] == "" and body["fills_read"]["full"] == 3
    assert body["fills_read"]["partial"] == 6
    assert report(client, auth)["checks"]["fills_no_full"]["cars"] == []


def test_bc4_mixed_stated_and_blank_rows_say_how_many_were_read_as_full(client, auth):
    plates = cars(client, auth)
    rows = [petrol(plates[0], 3, full="true"), petrol(plates[0], 5, full=""), petrol(plates[1], 5, full="false"), petrol(plates[1], 7, full="")]
    read = fills(client, auth, rows).json()["fills_read"]
    assert read["message"] == "2 of 4 rows have no is_full value and were read as full."
    assert (read["full"], read["partial"], read["not_stated"]) == (1, 1, 2)


def test_bc5_rejected_rows_are_not_counted_and_a_repeated_file_shows_the_same_counts(client, auth):
    plates = cars(client, auth)
    rows = [petrol(plates[0], 3, full="true"), petrol(plates[0], 5, full="maybe"), petrol(plates[0], 6, quantity=-4, full="false"), petrol("ZZ99ZZ9999", 5, full="true")]
    first = fills(client, auth, rows).json()
    assert first["rejected"] == 3 and first["loaded"] == 1
    assert (first["fills_read"]["full"], first["fills_read"]["partial"], first["fills_read"]["not_stated"]) == (1, 0, 0)
    again = fills(client, auth, rows).json()
    assert again["duplicates"] == 1 and again["fills_read"]["full"] == 1
    assert again["fills_read"]["by_car"] == first["fills_read"]["by_car"]


def test_bc6_a_litre_car_and_a_kwh_car_are_listed_with_their_own_units(client, auth):
    plates = cars(client, auth, count=1, ev=True)
    rows = [
        petrol(plates[0], 4, full="false"),
        petrol(plates[0], 6, quantity=20, full="false"),
        f"{plates[1]},2026-11-05T13:00:00,charge,40,kWh,false",
    ]
    fills(client, auth, rows)
    listed = report(client, auth)["checks"]["fills_no_full"]["cars"]
    by_plate = {c["registration"]: c for c in listed}
    assert (by_plate[plates[0]]["quantity"], by_plate[plates[0]]["unit"]) == (50, "litre")
    assert (by_plate[plates[1]]["quantity"], by_plate[plates[1]]["unit"]) == (40, "kWh")
    assert "90" not in "".join(c["text"] for c in listed)


def test_bc7_a_car_with_no_fills_in_the_period_is_not_listed(client, auth):
    plates = cars(client, auth)
    old = f"{plates[1]},2026-10-20T13:00:00,refuel,30,litre,false"
    fills(client, auth, [petrol(plates[0], 4, full="false"), old])
    listed = report(client, auth)["checks"]["fills_no_full"]["cars"]
    assert [c["registration"] for c in listed] == [plates[0]]
    assert listed[0]["fills"] == 1


def test_bc8_recent_uploads_carry_the_text_and_another_owner_sees_nothing(client, auth):
    plates = cars(client, auth)
    fills(client, auth, [petrol(plates[0], 3, full="true"), petrol(plates[0], 5, full="false"), petrol(plates[0], 6, full="")])
    recent = report(client, auth)["checks"]["recent_uploads"]
    assert recent[0]["fills_text"] == "1 full, 1 partial, 1 not stated"
    assert all(u["fills_text"] is None for u in recent[1:])
    make_owner(client, "B Cabs", "token-b")
    other = {"Authorization": "Bearer token-b"}
    assert report(client, other)["checks"]["fills_no_full"] == {"cars": [], "text": ""}
    assert report(client, other)["checks"]["recent_uploads"] == []
    with client.session_factory() as s:
        before = s.scalar(select(func.count()).select_from(Upload))
    report(client, auth)
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Upload)) == before
