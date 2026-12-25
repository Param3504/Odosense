from datetime import timedelta

from sqlalchemy import func, select

from app.models import DailyReconciliation, DecisionLog, OdometerReading, Vehicle, VehicleAlias
from app.timeutil import now_ist
from test_checked import persistent, seed_car_api
from test_report import report
from test_upload import VEHICLE_HEADER, add_vehicles, auth, make_owner, post

ODO = "registration,recorded_at,reading_km\n"
PLATES = (
    "KA01AA0001",
    "MH12BB0202",
    "DL09CC4343",
    "TN22DD5656",
    "GJ05EE7878",
    "UP32FF9090",
    "RJ14GG1212",
    "WB02HH3434",
    "AP39JJ5656",
    "KL07KK7878",
)


def fleet(client, auth, count=10):
    return add_vehicles(client, auth, tuple(f"{p},Dzire,petrol,18,km/l" for p in PLATES[:count]))


def readings(client, auth, plate, days=10):
    text = ODO + "".join(f"{plate},2026-11-{d:02d}T20:00:00,{1000 + 100 * d}\n" for d in range(1, days + 1))
    return post(client, auth, "odometer", text)


def car_id(client, auth, plate):
    return next(c["id"] for c in client.get("/vehicles", headers=auth).json() if c["registration"] == plate)


def record(client, auth, vid, plate="DL01ZZ9999", on="2026-11-05", note="re-registered in another state"):
    body = {"registration": plate, "effective_on": on}
    if note is not None:
        body["note"] = note
    return client.post(f"/vehicles/{vid}/registration", json=body, headers=auth)


def remove(client, auth, vid, alias_id, note="entered by mistake"):
    return client.request(
        "DELETE", f"/vehicles/{vid}/registration/{alias_id}", json={"note": note}, headers=auth
    )


def live(client):
    with client.session_factory() as s:
        return s.scalar(select(func.count()).select_from(Vehicle))


def log(client, kind):
    with client.session_factory() as s:
        return list(s.scalars(select(DecisionLog).where(DecisionLog.kind == kind).order_by(DecisionLog.id)))


def alias_row(client, vid):
    with client.session_factory() as s:
        return s.scalars(select(VehicleAlias).where(VehicleAlias.vehicle_id == vid)).first().id


def test_ax1_a_new_plate_keeps_the_car_its_history_and_the_slot_count(client, auth):
    fleet(client, auth)
    vid = car_id(client, auth, PLATES[0])
    assert readings(client, auth, PLATES[0]).json()["loaded"] == 10
    days_before = len(client.get(f"/vehicles/{vid}/days", params={"from": "2026-11-01", "to": "2026-11-30"}, headers=auth).json()["days"])
    response = record(client, auth, vid)
    assert response.status_code == 200
    body = response.json()
    assert body["registration"] == "DL01ZZ9999"
    assert [(f["registration"], f["until"]) for f in body["formerly"]] == [(PLATES[0], "2026-11-05")]
    assert body["formerly"][0]["alias_id"] == alias_row(client, vid)
    assert live(client) == 10
    cars = client.get("/vehicles", headers=auth).json()
    assert len(cars) == 10 and sum(1 for c in cars if c["registration"] == "DL01ZZ9999") == 1
    new = post(client, auth, "odometer", ODO + "DL01ZZ9999,2026-11-11T20:00:00,2100\n").json()
    assert new["loaded"] == 1 and new["vehicles_affected"] == [vid]
    old = post(client, auth, "odometer", ODO + f"{PLATES[0]},2026-11-12T20:00:00,2200\n").json()
    assert old["loaded"] == 1 and old["vehicles_affected"] == [vid]
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(OdometerReading).where(OdometerReading.vehicle_id == vid)) == 12
        assert s.scalar(select(func.count()).select_from(Vehicle)) == 10
    days = client.get(f"/vehicles/{vid}/days", params={"from": "2026-11-01", "to": "2026-11-30"}, headers=auth).json()["days"]
    assert len(days) > days_before
    car_rows = {c["vehicle_id"]: c for c in report(client, auth)["cars"]}
    assert car_rows[vid]["registration"] == "DL01ZZ9999"
    assert car_rows[vid]["formerly"][0]["registration"] == PLATES[0]
    eleventh = post(client, auth, "vehicles", VEHICLE_HEADER + "TS08XX1212,Dzire,petrol,18,km/l\n").json()
    assert eleventh["loaded"] == 0 and eleventh["rejected"] == 1


def test_ax2_the_plate_of_another_car_or_an_alias_is_refused(client, auth):
    fleet(client, auth)
    first, second = car_id(client, auth, PLATES[0]), car_id(client, auth, PLATES[1])
    assert client.post(
        f"/vehicles/{second}/retire", json={"retired_on": "2026-11-01"}, headers=auth
    ).status_code == 200
    before = len(log(client, "registration_recorded"))
    assert record(client, auth, first, plate=PLATES[2]).status_code == 409
    assert record(client, auth, first, plate=PLATES[1].lower()).status_code == 409
    assert record(client, auth, first, plate=" ".join([PLATES[2][:4], PLATES[2][4:]])).status_code == 409
    assert record(client, auth, first).status_code == 200
    third = car_id(client, auth, PLATES[3])
    assert record(client, auth, third, plate=PLATES[0]).status_code == 409
    assert len(log(client, "registration_recorded")) == before + 1
    assert client.get("/vehicles", headers=auth).json()[3]["registration"] == PLATES[3]


def test_ax3_the_cars_own_plate_is_refused(client, auth):
    fleet(client, auth)
    vid = car_id(client, auth, PLATES[0])
    assert record(client, auth, vid, plate="ka 01 aa 0001").status_code == 409
    assert log(client, "registration_recorded") == []


def test_ax4_a_note_and_a_sensible_date_are_required(client, auth):
    fleet(client, auth)
    vid = car_id(client, auth, PLATES[0])
    readings(client, auth, PLATES[0])
    assert record(client, auth, vid, note=None).status_code == 422
    assert record(client, auth, vid, note="  ").status_code == 422
    assert record(client, auth, vid, note="x" * 501).status_code == 422
    tomorrow = (now_ist().date() + timedelta(days=1)).isoformat()
    assert record(client, auth, vid, on=tomorrow).status_code == 422
    assert record(client, auth, vid, on="2026-10-01").status_code == 422
    assert log(client, "registration_recorded") == []
    assert client.get("/vehicles", headers=auth).json()[0]["registration"] == PLATES[0]
    assert client.post(
        f"/vehicles/{vid}/registration",
        json={"registration": "DL01ZZ9999", "effective_on": "2026-11-05", "note": "x", "extra": 1},
        headers=auth,
    ).status_code == 422


def test_ax5_an_open_flag_is_the_same_flag_after_the_record(client, auth):
    owner_id, vid = seed_car_api(client, "GGGGGG")
    flag = persistent(client, auth)[0]
    with client.session_factory() as s:
        first_day = s.scalar(select(func.min(DailyReconciliation.day)).where(DailyReconciliation.vehicle_id == vid))
    assert record(client, auth, vid, on=first_day.isoformat()).status_code == 200
    after = persistent(client, auth)
    assert [f["id"] for f in after] == [flag["id"]] and after[0]["status"] == "open"
    assert report(client, auth)["cars"][0]["registration"] == "DL01ZZ9999"


def test_ax6_removing_puts_the_old_plate_back_and_keeps_the_rows(client, auth):
    fleet(client, auth)
    vid = car_id(client, auth, PLATES[0])
    readings(client, auth, PLATES[0])
    record(client, auth, vid)
    post(client, auth, "odometer", ODO + "DL01ZZ9999,2026-11-11T20:00:00,2100\n")
    alias_id = alias_row(client, vid)
    assert remove(client, auth, vid, alias_id, note=" ").status_code == 422
    response = remove(client, auth, vid, alias_id)
    assert response.status_code == 200
    assert response.json()["registration"] == PLATES[0] and response.json()["formerly"] == []
    entries = log(client, "registration_removed")
    assert len(entries) == 1 and entries[0].reverses_id == log(client, "registration_recorded")[0].id
    assert entries[0].note == "entered by mistake"
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(OdometerReading).where(OdometerReading.vehicle_id == vid)) == 11
    again = post(client, auth, "odometer", ODO + "DL01ZZ9999,2026-11-12T20:00:00,2200\n").json()
    assert again["loaded"] == 0 and again["rejected"] == 1
    assert "unknown registration" in again["issues"][0]["reason"]
    assert remove(client, auth, vid, alias_id).status_code == 409
    assert record(client, auth, vid).status_code == 200
    assert client.get("/vehicles", headers=auth).json()[0]["formerly"][0]["registration"] == PLATES[0]


def test_ax7_a_plate_one_edit_from_another_car_is_recorded_and_later_rows_are_held(client, auth):
    fleet(client, auth)
    vid = car_id(client, auth, PLATES[0])
    near = PLATES[1][:-1] + ("9" if PLATES[1][-1] != "9" else "8")
    assert record(client, auth, vid, plate=near).status_code == 200
    held = post(client, auth, "odometer", ODO + f"{near[:-1]}7,2026-11-05T20:00:00,1000\n").json()
    assert held["held"] == 1 and held["loaded"] == 0


def test_ax8_only_the_newest_record_can_be_removed(client, auth):
    fleet(client, auth)
    vid = car_id(client, auth, PLATES[0])
    assert record(client, auth, vid, plate="DL01ZZ9999", on="2026-11-02").status_code == 200
    first_alias = alias_row(client, vid)
    assert record(client, auth, vid, plate="HR26YY1111", on="2026-11-03").status_code == 200
    assert remove(client, auth, vid, first_alias).status_code == 409
    with client.session_factory() as s:
        newest = s.scalars(select(VehicleAlias).order_by(VehicleAlias.id.desc())).first().id
    assert remove(client, auth, vid, newest).status_code == 200
    assert client.get("/vehicles", headers=auth).json()[0]["registration"] == "DL01ZZ9999"
    assert remove(client, auth, vid, first_alias).status_code == 200
    assert client.get("/vehicles", headers=auth).json()[0]["registration"] == PLATES[0]


def test_ax8_a_removal_is_refused_when_the_old_plate_became_another_cars(client, auth):
    fleet(client, auth, 2)
    first, second = car_id(client, auth, PLATES[0]), car_id(client, auth, PLATES[1])
    record(client, auth, first)
    alias_id = alias_row(client, first)
    assert record(client, auth, second, plate="PB10TT4545").status_code == 200
    with client.session_factory() as s:
        taker = s.get(Vehicle, second)
        taker.registration = PLATES[0]
        taker.registration_key = PLATES[0]
        s.query(VehicleAlias).filter(VehicleAlias.vehicle_id == first).update({"removed_at": None})
        s.commit()
    assert remove(client, auth, first, alias_id).status_code == 409


def test_ax9_another_owner_cannot_use_the_car_or_the_alias(client, auth):
    fleet(client, auth, 2)
    vid = car_id(client, auth, PLATES[0])
    record(client, auth, vid)
    alias_id = alias_row(client, vid)
    other = make_owner(client, "B Cabs", "token-b")
    assert record(client, other, vid, plate="KA55XX1234").status_code == 404
    assert remove(client, other, vid, alias_id).status_code == 404
    add_vehicles(client, other, ("TS08XX1212,Dzire,petrol,18,km/l",))
    other_car = client.get("/vehicles", headers=other).json()[0]["id"]
    assert remove(client, other, other_car, alias_id).status_code == 404
    assert record(client, other, other_car, plate=PLATES[0]).status_code == 200
    assert client.get("/vehicles", headers=other).json()[0]["registration"] == PLATES[0]


def test_ax10_raw_rows_are_unchanged_and_the_entry_does_not_leave_evidence_out(client, auth):
    fleet(client, auth, 2)
    vid = car_id(client, auth, PLATES[0])
    readings(client, auth, PLATES[0])
    with client.session_factory() as s:
        before = [(r.id, r.reading_km, r.recorded_at, r.vehicle_id) for r in s.scalars(select(OdometerReading).order_by(OdometerReading.id))]
    record(client, auth, vid)
    with client.session_factory() as s:
        after = [(r.id, r.reading_km, r.recorded_at, r.vehicle_id) for r in s.scalars(select(OdometerReading).order_by(OdometerReading.id))]
    assert before == after
    entry = log(client, "registration_recorded")[0]
    assert entry.leaves_evidence_out is False and entry.item_kind == "registration"
    assert entry.effect["old"] == PLATES[0] and entry.effect["new"] == "DL01ZZ9999"
    assert entry.effect["text"] == f"new registration DL01ZZ9999 for the car formerly {PLATES[0]}, from 2026-11-05"
    assert entry.item_id == alias_row(client, vid)


def test_ax11_a_vehicles_file_with_the_old_plate_resolves_to_the_car(client, auth):
    fleet(client, auth, 2)
    vid = car_id(client, auth, PLATES[0])
    record(client, auth, vid)
    body = post(client, auth, "vehicles", VEHICLE_HEADER + f"{PLATES[0]},Dzire,petrol,18,km/l\n").json()
    assert body["loaded"] == 0 and body["duplicates"] == 1
    assert live(client) == 2
