import json
import re
from shownless import no_period
from datetime import datetime, timedelta

from sqlalchemy import func, select

from app.db import Base
from app.models import (
    DailyReconciliation,
    Flag,
    GpsTrip,
    OdometerReading,
    OdometerReadingResult,
    OdometerReadingReview,
    Owner,
    TripSource,
)
from app.services.rebuild import rebuild
from test_report import report
from test_ratio import make_car
from test_upload import auth, make_owner

NOW = datetime(2026, 12, 1, 9)


def at(day, hour=12):
    return datetime(2026, 11, 1) + timedelta(days=day - 1, hours=hour)


def scene(client, figures, per_day, name="A Cabs", registration=None, source="manual", coverage="all_movement"):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner).where(Owner.name == name)).one()
        if s.scalars(select(TripSource).where(TripSource.owner_id == owner.id)).first() is None:
            s.add(TripSource(owner_id=owner.id, name="platform", coverage=coverage))
        car = make_car(s, owner, registration or f"KA{owner.id:02d}AA0001")
        ids = []
        for i, km in enumerate(figures):
            row = OdometerReading(
                owner_id=owner.id, vehicle_id=car.id, recorded_at=at(1 + i), reading_km=km, source=source
            )
            s.add(row)
            s.flush()
            ids.append(row.id)
        for i, km in enumerate(per_day):
            s.add(
                GpsTrip(
                    owner_id=owner.id,
                    vehicle_id=car.id,
                    started_at=at(2 + i, 8),
                    ended_at=at(2 + i, 9),
                    distance_km=km,
                    source="platform",
                )
            )
        s.commit()
        rebuild(s, owner.id, {car.id}, None, NOW, "data_changed")
        s.commit()
        return car.id, ids


def days_of(client, car_id):
    with client.session_factory() as s:
        return {
            r.day.day: r
            for r in s.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id == car_id))
        }


def results_of(client, car_id):
    with client.session_factory() as s:
        return list(
            s.scalars(
                select(OdometerReadingResult)
                .where(OdometerReadingResult.vehicle_id == car_id)
                .order_by(OdometerReadingResult.id)
            )
        )


def review(client, auth, reading_id, **body):
    return client.post(f"/odometer-readings/{reading_id}/review", json=body, headers=auth)


def numbers_in(text):
    return {float(x) for x in re.findall(r"\d+(?:\.\d+)?", text)}


def test_w1_swapped_digits_hold_the_reading_and_the_report_names_it(client, auth):
    car_id, ids = scene(client, [1000, 1020, 1200], [100, 100])
    days = days_of(client, car_id)
    assert {r.problem for r in days.values()} == {"none"}
    assert days[2].reason == "reading_held" and days[3].reason == "reading_held"
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Flag)) == 0
    stored = results_of(client, car_id)
    assert len(stored) == 1 and stored[0].state == "held" and stored[0].used_km is None
    body = report(client, auth)
    held = body["checks"]["odometer_readings_held"]
    assert len(held) == 1
    row = held[0]
    assert row["reading_id"] == ids[1] and row["previous_km"] == 1000 and row["next_km"] == 1200
    assert row["reading_km"] == 1020 and row["vehicle_id"] == car_id
    assert body["headline"]["readings_held"]["count"] == 1
    assert body["headline"]["readings_held"]["cars"][0]["vehicle_id"] == car_id
    assert body["headline"]["cars_flagged"]["count"] == 0
    assert [c["readings_held"] for c in body["cars"]] == [1]
    allowed = (
        numbers_in(row["recorded_at"])
        | {row["reading_km"], row["previous_km"], row["next_km"], row["previous_gps_km"], row["next_gps_km"]}
    )
    assert numbers_in(row["text"]) <= allowed
    assert row["text"].startswith("This odometer reading (1020.0 km on 2026-11-02T12:00:00) looks wrong.")
    assert "agree with the GPS trips (100.0 km and 100.0 km between them and this reading)" in row["text"]
    assert row["text"].endswith("Confirm it or enter the right figure.")


def test_w4_a_real_shortfall_is_not_held_and_is_flagged_as_before(client, auth):
    figures = [1000 + 20 * i for i in range(8)]
    car_id, _ = scene(client, figures, [100] * 7)
    assert results_of(client, car_id) == []
    with client.session_factory() as s:
        kinds = {f.kind for f in s.scalars(select(Flag))}
    assert "gps_exceeds_odometer" in kinds
    assert {r.problem for r in days_of(client, car_id).values()} >= {"gps_exceeds_odometer"}
    body = report(client, auth)
    assert body["checks"]["odometer_readings_held"] == []
    assert no_period(body["headline"]["readings_held"]) == {"count": 0, "cars": []}


def test_w9_partial_coverage_holds_nothing(client, auth):
    car_id, _ = scene(client, [1000, 1020, 1200], [100, 100], coverage="paid_only")
    assert results_of(client, car_id) == []


def test_w10_confirmed_reading_is_used_as_typed_and_never_held_again(client, auth):
    car_id, ids = scene(client, [1000, 1020, 1200], [100, 100])
    response = review(client, auth, ids[1], status="confirmed", note="checked the dashboard")
    assert response.status_code == 200 and response.json()["state"] == "confirmed"
    days = days_of(client, car_id)
    assert days[2].reason != "reading_held" and days[2].problem == "gps_exceeds_odometer"
    assert [r.state for r in results_of(client, car_id)] == ["confirmed"]
    client.post("/rebuild", headers=auth)
    assert [r.state for r in results_of(client, car_id)] == ["confirmed"]
    assert report(client, auth)["checks"]["odometer_readings_held"] == []


def test_w10_a_corrected_figure_is_used_and_the_stored_reading_is_unchanged(client, auth):
    car_id, ids = scene(client, [1000, 1020, 1200], [100, 100])
    response = review(client, auth, ids[1], status="corrected", corrected_km=1100, note="checked")
    assert response.status_code == 200 and response.json()["corrected_km"] == 1100
    days = days_of(client, car_id)
    assert days[2].odo_km == 100 and days[3].odo_km == 100 and days[2].state == "ok"
    with client.session_factory() as s:
        assert s.get(OdometerReading, ids[1]).reading_km == 1020
    stored = results_of(client, car_id)[0]
    assert stored.state == "corrected" and stored.used_km == 1100 and stored.reading_km == 1020
    again = review(client, auth, ids[1], status="confirmed")
    assert again.status_code == 200
    with client.session_factory() as s:
        assert s.scalars(select(OdometerReadingReview)).one().status == "confirmed"


def test_w11_review_errors(client, auth):
    car_id, ids = scene(client, [1000, 1020, 1200, 1300], [100, 100, 100])
    other = make_owner(client, "B Cabs", "token-b")
    assert review(client, other, ids[1], status="confirmed").status_code == 404
    assert review(client, auth, 99999, status="confirmed").status_code == 404
    assert review(client, auth, ids[2], status="confirmed").status_code == 409
    assert review(client, auth, ids[1], status="maybe").status_code == 422
    assert review(client, auth, ids[1], status="corrected").status_code == 422
    assert review(client, auth, ids[1], status="corrected", corrected_km=-5).status_code == 422
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(OdometerReadingReview)) == 0


def test_w13_the_chosen_series_does_not_change_with_a_hold(client, auth):
    car_id, _ = scene(client, [1000, 1020, 1200], [100, 100], source="chip")
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        for i, km in enumerate([1000, 1100, 1200]):
            s.add(OdometerReading(owner_id=owner.id, vehicle_id=car_id, recorded_at=at(1 + i, 13), reading_km=km, source="manual"))
        s.commit()
        rebuild(s, owner.id, {car_id}, None, NOW, "data_changed")
        s.commit()
    assert {r.odometer_source for r in days_of(client, car_id).values()} == {"chip"}
    assert [r.state for r in results_of(client, car_id)] == ["held"]


def test_w14_a_second_rebuild_changes_nothing_and_a_later_reading_can_hold_the_last_one(client, auth):
    car_id, ids = scene(client, [1000, 1100, 1020], [100, 100])
    assert results_of(client, car_id) == []
    first = [(r.day, r.state, r.problem, r.reason, r.odo_km) for r in days_of(client, car_id).values()]
    client.post("/rebuild", headers=auth)
    again = [(r.day, r.state, r.problem, r.reason, r.odo_km) for r in days_of(client, car_id).values()]
    assert first == again
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.add(OdometerReading(owner_id=owner.id, vehicle_id=car_id, recorded_at=at(4), reading_km=1300, source="manual"))
        s.add(GpsTrip(owner_id=owner.id, vehicle_id=car_id, started_at=at(4, 8), ended_at=at(4, 9), distance_km=100, source="platform"))
        s.commit()
    client.post("/rebuild", headers=auth)
    held = results_of(client, car_id)
    assert [r.state for r in held] == ["held"] and held[0].odometer_reading_id == ids[2]
    client.post("/rebuild", headers=auth)
    assert [r.state for r in results_of(client, car_id)] == ["held"]


def test_w15_no_driver_key_and_a_read_writes_nothing(client, auth):
    scene(client, [1000, 1020, 1200], [100, 100])
    body = report(client, auth)
    assert "driver" not in json.dumps(body).lower()

    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    report(client, auth)
    assert counts() == before


def test_w_two_owners_see_only_their_own_held_readings(client, auth):
    scene(client, [1000, 1020, 1200], [100, 100])
    other = make_owner(client, "B Cabs", "token-b")
    assert report(client, other)["checks"]["odometer_readings_held"] == []
    assert len(report(client, auth)["checks"]["odometer_readings_held"]) == 1


def test_y1_the_held_row_carries_the_neighbours_times(client, auth):
    car_id, ids = scene(client, [1000, 1020, 1200], [100, 100])
    row = report(client, auth)["checks"]["odometer_readings_held"][0]
    assert row["previous_recorded_at"] == at(1).isoformat()
    assert row["next_recorded_at"] == at(3).isoformat()
    assert row["previous_km"] == 1000 and row["next_km"] == 1200
    stored = results_of(client, car_id)[0]
    assert stored.previous_recorded_at == at(1) and stored.next_recorded_at == at(3)


def test_y2_the_count_names_the_car_and_a_confirmed_review_clears_it(client, auth):
    car_id, ids = scene(client, [1000, 1020, 1200], [100, 100], registration="KA01AA0001")
    body = report(client, auth)
    assert body["headline"]["readings_held"]["count"] == 1
    assert body["headline"]["readings_held"]["cars"][0]["registration"] == "KA01AA0001"
    assert review(client, auth, ids[1], status="confirmed").status_code == 200
    body = report(client, auth)
    assert body["checks"]["odometer_readings_held"] == []
    assert no_period(body["headline"]["readings_held"]) == {"count": 0, "cars": []}
    assert days_of(client, car_id)[2].problem == "gps_exceeds_odometer"


def test_y3_a_corrected_figure_clears_the_row_and_the_series_uses_it(client, auth):
    car_id, ids = scene(client, [1000, 1020, 1200], [100, 100])
    assert review(client, auth, ids[1], status="corrected", corrected_km=1100, note="checked").status_code == 200
    body = report(client, auth)
    assert body["checks"]["odometer_readings_held"] == []
    days = days_of(client, car_id)
    assert days[2].odo_km == 100 and days[3].odo_km == 100


def test_y4_text_numbers_are_fields_of_the_row_with_the_new_fields_present(client, auth):
    scene(client, [1000, 1020, 1200], [100, 100])
    row = report(client, auth)["checks"]["odometer_readings_held"][0]
    assert row["previous_recorded_at"] and row["next_recorded_at"]
    allowed = (
        numbers_in(row["recorded_at"])
        | numbers_in(row["previous_recorded_at"])
        | numbers_in(row["next_recorded_at"])
        | {row["reading_km"], row["previous_km"], row["next_km"], row["previous_gps_km"], row["next_gps_km"]}
    )
    assert numbers_in(row["text"]) <= allowed
    assert "driver" not in json.dumps(row).lower()


def test_y5_a_reviewed_last_reading_has_no_neighbour_times_and_is_not_listed(client, auth):
    car_id, ids = scene(client, [1000, 1020, 1200], [100, 100])
    assert review(client, auth, ids[1], status="confirmed").status_code == 200
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        s.delete(s.get(OdometerReading, ids[2]))
        s.commit()
        rebuild(s, owner.id, {car_id}, None, NOW, "data_changed")
        s.commit()
    stored = results_of(client, car_id)[0]
    assert stored.state == "confirmed"
    assert stored.previous_recorded_at is None and stored.next_recorded_at is None
    assert report(client, auth)["checks"]["odometer_readings_held"] == []


def test_y6_two_owners_keep_their_held_readings_apart(client, auth):
    scene(client, [1000, 1020, 1200], [100, 100])
    other = make_owner(client, "B Cabs", "token-b")
    scene(client, [2000, 2020, 2200], [100, 100], name="B Cabs")
    mine = report(client, auth)["checks"]["odometer_readings_held"]
    theirs = report(client, other)["checks"]["odometer_readings_held"]
    assert len(mine) == 1 and len(theirs) == 1
    assert mine[0]["reading_id"] != theirs[0]["reading_id"]
    assert mine[0]["reading_km"] == 1020 and theirs[0]["reading_km"] == 2020
