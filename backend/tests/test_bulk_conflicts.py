from sqlalchemy import func, select

from app.models import DecisionLog, GpsTrip, RowConflict, TripFigureReview
from app.notes import NOTE_REGISTER
from app.services import conflicts as conflicts_service
from app.services import decisions as decisions_service
from test_conflicts import PLATE, TRIPS, car_with_readings, conflicts_of, days, listed, log, waiting
from test_notes import report
from test_summary import summary
from test_upload import add_source, add_vehicles, auth, make_owner, post

DAYS = range(1, 21)


def trip_rows(km, days=DAYS):
    return "".join(
        f"{PLATE},2026-11-{d:02d}T09:00:00,2026-11-{d:02d}T10:00:00,{km},gps\n" for d in days
    )


def scene(client, auth, count=20, uploaded=80):
    vid = car_with_readings(client, auth)
    add_source(client, auth, "gps", "all_movement")
    assert post(client, auth, "trips", TRIPS + trip_rows(60, range(1, count + 1))).status_code == 200
    body = post(client, auth, "trips", TRIPS + trip_rows(uploaded, range(1, count + 1))).json()
    assert body["conflicts"] == count
    return vid, body["upload_id"]


def group_body(upload_id, count=20, **extra):
    return {"kind": "trip", "fields": ["distance_km"], "upload_id": upload_id, "expected": count, **extra}


def counter(monkeypatch):
    calls = []
    original = conflicts_service.rebuild

    def counted(*args, **kwargs):
        calls.append(args[1])
        return original(*args, **kwargs)

    monkeypatch.setattr(conflicts_service, "rebuild", counted)
    return calls


def states(client):
    return [c.state for c in conflicts_of(client)]


def test_bu0_today_twenty_conflicts_cost_twenty_decisions_notes_and_rebuilds(client, auth, monkeypatch):
    scene(client, auth)
    calls = counter(monkeypatch)
    for row in conflicts_of(client):
        done = client.post(f"/row-conflicts/{row.id}/use", json={"note": "log says so"}, headers=auth)
        assert done.status_code == 200
    assert len(calls) == 20 and len(log(client)) == 20


def test_bu1_twenty_trip_conflicts_are_one_group_and_one_note_decides_them(client, auth, monkeypatch):
    vid, upload = scene(client, auth)
    groups = listed(client, auth)["groups"]
    assert len(groups) == 1
    group = groups[0]
    assert group["kind"] == "trip" and group["fields"] == ["distance_km"] and group["count"] == 20
    assert group["upload_id"] == upload and group["vehicle_id"] == vid and group["actionable"] is True
    assert group["registrations"] == [PLATE] and group["first_day"] == "2026-11-01" and group["last_day"] == "2026-11-20"
    on = report(client, auth)["checks"]["recent_uploads"][0]["uploaded_at"][:10]
    assert group["text"] == (
        f"20 trips from the file of {on} differ from stored figures in distance_km; 2026-11-01 to 2026-11-20."
    )
    before = days(client, auth, vid)
    blank = client.post("/row-conflicts/bulk/use", json={**group_body(upload), "note": " "}, headers=auth)
    assert blank.status_code == 422 and "a note is required: say why" in blank.text
    assert states(client) == ["open"] * 20 and days(client, auth, vid) == before
    calls = counter(monkeypatch)
    done = client.post("/row-conflicts/bulk/use", json={**group_body(upload), "note": "the platform log says 80"}, headers=auth)
    assert done.status_code == 200 and done.json()["decided"] == 20
    assert len(calls) == 1
    assert listed(client, auth)["batches"] == [{"batch_id": done.json()["batch_id"], "count": 20}]
    assert states(client) == ["used"] * 20
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(TripFigureReview)) == 20
        assert all(t.distance_km == 60 for t in s.scalars(select(GpsTrip)))
    entries = log(client)
    assert len(entries) == 20 and {e.note for e in entries} == {"the platform log says 80"}
    batch = done.json()["batch_id"]
    assert batch == entries[0].id and {c.batch_id for c in conflicts_of(client)} == {batch}
    for entry in entries:
        assert entry.choice == "used" and entry.effect["batch"] == {"id": batch, "size": 20}
        assert entry.effect["stored"] == {"distance_km": 60.0} and entry.effect["uploaded_figure"] == {"distance_km": 80.0}
        assert "(decided together with 19 others)" in entry.effect["text"]
    after = days(client, auth, vid)
    assert after != before and after["2026-11-10"]["gps_km"] == before["2026-11-10"]["gps_km"] + 20
    assert "row_conflicts" not in waiting(client, auth)
    assert listed(client, auth)["groups"] == []


def test_bu2_bulk_keep_writes_entries_and_no_reviews_and_no_rebuild(client, auth, monkeypatch):
    vid, upload = scene(client, auth)
    before = days(client, auth, vid)
    calls = counter(monkeypatch)
    done = client.post("/row-conflicts/bulk/keep", json=group_body(upload), headers=auth)
    assert done.status_code == 200 and done.json()["decided"] == 20
    assert calls == [] and states(client) == ["kept"] * 20
    entries = log(client)
    assert len(entries) == 20 and {e.choice for e in entries} == {"kept"} and {e.note for e in entries} == {None}
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(TripFigureReview)) == 0
    assert days(client, auth, vid) == before
    assert "row_conflicts" not in waiting(client, auth)


def test_bu3_a_wrong_expected_count_is_refused_and_nothing_changes(client, auth):
    scene(client, auth)
    upload = conflicts_of(client)[0].upload_id
    for route in ("keep", "use"):
        response = client.post(f"/row-conflicts/bulk/{route}", json={**group_body(upload, 19), "note": "x"}, headers=auth)
        assert response.status_code == 409 and response.json()["detail"]["sentence"].startswith("20 conflicts now, you saw 19; reload the page.")
    assert states(client) == ["open"] * 20 and log(client) == []


def test_bu4_one_conflict_that_cannot_be_used_refuses_the_whole_batch_with_its_id(client, auth):
    vid, upload = scene(client, auth)
    target = conflicts_of(client)[3]
    with client.session_factory() as s:
        s.get(RowConflict, target.id).actionable = False
        s.commit()
    response = client.post("/row-conflicts/bulk/use", json={**group_body(upload), "note": "x"}, headers=auth)
    assert response.status_code == 409 and [i["id"] for i in response.json()["detail"]["items"]] == [target.id]
    assert states(client) == ["open"] * 20 and log(client) == []
    with client.session_factory() as s:
        s.get(RowConflict, target.id).actionable = True
        s.commit()
    from datetime import datetime

    from app.models import TripReview

    with client.session_factory() as s:
        s.add(
            TripReview(
                owner_id=conflicts_of(client)[5].owner_id,
                vehicle_id=vid,
                gps_trip_id=conflicts_of(client)[5].subject_id,
                status="excluded",
                note="double",
                decided_at=datetime(2026, 12, 1),
            )
        )
        s.commit()
    again = client.post("/row-conflicts/bulk/use", json={**group_body(upload), "note": "x"}, headers=auth)
    assert again.status_code == 409 and [i["id"] for i in again.json()["detail"]["items"]] == [conflicts_of(client)[5].id]
    assert states(client) == ["open"] * 20


def test_bu5_bulk_reverse_puts_the_stored_figures_back_and_names_one_already_reversed(client, auth, monkeypatch):
    vid, upload = scene(client, auth)
    before = days(client, auth, vid)
    batch = client.post("/row-conflicts/bulk/use", json={**group_body(upload), "note": "log"}, headers=auth).json()["batch_id"]
    single = conflicts_of(client)[0]
    assert client.post(f"/row-conflicts/{single.id}/reverse", json={"note": "this one was right"}, headers=auth).status_code == 200
    path = "/row-conflicts/bulk/reverse"
    assert client.post(path, json={"batch_id": batch, "expected": 19, "note": " "}, headers=auth).status_code == 422
    assert client.post(path, json={"batch_id": batch, "expected": 20, "note": "undo"}, headers=auth).status_code == 409
    calls = counter(monkeypatch)
    done = client.post(path, json={"batch_id": batch, "expected": 19, "note": "undo all"}, headers=auth)
    assert done.status_code == 200 and done.json()["reversed"] == 19
    assert done.json()["skipped"] == [{"id": single.id, "state": "reversed"}]
    assert len(calls) == 1 and states(client) == ["reversed"] * 20
    assert days(client, auth, vid) == before
    reversals = [e for e in log(client) if e.choice == "reversed"]
    assert len(reversals) == 20 and all(e.reverses_id is not None for e in reversals)
    used = {e.id for e in log(client) if e.choice == "used"}
    assert {e.reverses_id for e in reversals} == used


def test_bu6_more_than_the_batch_limit_is_refused(client, auth):
    vid, upload = scene(client, auth)
    with client.session_factory() as s:
        template = s.scalars(select(RowConflict)).first()
        for i in range(181):
            s.add(
                RowConflict(
                    owner_id=template.owner_id,
                    vehicle_id=template.vehicle_id,
                    kind="trip",
                    subject_id=100000 + i,
                    upload_id=template.upload_id,
                    row_number=100 + i,
                    stored=template.stored,
                    uploaded=template.uploaded,
                    unit=template.unit,
                    uploaded_key=f"k{i}",
                    actionable=True,
                    state="open",
                    created_at=template.created_at,
                )
            )
        s.commit()
    response = client.post("/row-conflicts/bulk/keep", json=group_body(upload, 201), headers=auth)
    assert response.status_code == 422 and "decide the rest in a second group" in response.json()["detail"]["sentence"]
    assert states(client).count("open") == 201 and log(client) == []


def test_bu7_fills_of_two_units_make_two_groups_and_are_never_summed(client, auth):
    add_vehicles(client, auth, rows=("KA01AA0001,Dzire,petrol,18,km/l", "MH12BB0202,Eeco,cng,20,km/kg"))
    header = "registration,occurred_at,event_type,quantity,unit,amount\n"

    def fills(amount):
        rows = ""
        for plate, unit in (("KA01AA0001", "litre"), ("MH12BB0202", "kg")):
            for d in (1, 5, 9):
                rows += f"{plate},2026-11-{d:02d}T10:00:00,refuel,30,{unit},{amount}\n"
        return header + rows

    assert post(client, auth, "energy", fills(100)).status_code == 200
    body = post(client, auth, "energy", fills(200)).json()
    assert body["conflicts"] == 6
    groups = listed(client, auth)["groups"]
    assert sorted((g["unit"], g["count"]) for g in groups) == [("kg", 3), ("litre", 3)]
    assert all(g["kind"] == "fill" and g["fields"] == ["amount"] and g["vehicle_id"] is not None for g in groups)
    litre = next(g for g in groups if g["unit"] == "litre")
    done = client.post(
        "/row-conflicts/bulk/keep",
        json={"kind": "fill", "fields": ["amount"], "upload_id": litre["upload_id"], "unit": "litre", "expected": 3},
        headers=auth,
    )
    assert done.status_code == 200 and done.json()["decided"] == 3
    assert [g["unit"] for g in listed(client, auth)["groups"]] == ["kg"]
    needs = client.post(
        "/row-conflicts/bulk/keep",
        json={"kind": "fill", "fields": ["amount"], "upload_id": litre["upload_id"], "expected": 3},
        headers=auth,
    )
    assert needs.status_code == 422 and "A unit is required for fills" in needs.text


def test_bu8_a_group_of_two_is_not_offered(client, auth):
    scene(client, auth, count=2)
    assert listed(client, auth)["groups"] == []
    assert len(listed(client, auth)["items"]) == 2


def test_bu9_a_failed_rebuild_stores_nothing(client, auth, monkeypatch):
    vid, upload = scene(client, auth)

    def boom(*args, **kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr(conflicts_service, "rebuild", boom)
    response = client.post("/row-conflicts/bulk/use", json={**group_body(upload), "note": "x"}, headers=auth)
    assert response.status_code == 500
    assert states(client) == ["open"] * 20 and log(client) == []
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(TripFigureReview)) == 0


def test_bu10_another_owner_sees_none_and_reads_write_nothing(client, auth):
    vid, upload = scene(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    assert report(client, other)["checks"]["row_conflicts"]["groups"] == []
    refused = client.post("/row-conflicts/bulk/keep", json=group_body(upload), headers=other)
    assert refused.status_code == 409
    assert client.post("/row-conflicts/bulk/reverse", json={"batch_id": 1, "expected": 1, "note": "x"}, headers=other).status_code == 404
    with client.session_factory() as s:
        before = (s.scalar(select(func.count()).select_from(DecisionLog)), s.scalar(select(func.count()).select_from(RowConflict)))
    report(client, auth)
    summary(client, auth)
    with client.session_factory() as s:
        after = (s.scalar(select(func.count()).select_from(DecisionLog)), s.scalar(select(func.count()).select_from(RowConflict)))
    assert before == after
    for route in ("keep", "use", "reverse"):
        assert ("POST", f"/row-conflicts/bulk/{route}") in decisions_service.DECISION_ENDPOINTS
    assert any(e["kind"] == "row_conflict" for e in NOTE_REGISTER)
