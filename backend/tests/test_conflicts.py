from datetime import timedelta

from sqlalchemy import func, select

from app.models import (
    DecisionLog,
    EnergyEvent,
    EnergyEventFullReview,
    EnergyEventReview,
    GpsTrip,
    HoldMark,
    OdometerReading,
    OdometerReadingReview,
    RowConflict,
    TripFigureReview,
    Upload,
)
from app.notes import NOTE_REGISTER
from app.services import conflicts as conflicts_service
from app.services import decisions as decisions_service
from app.timeutil import now_ist
from test_notes import report
from test_summary import summary
from test_upload import add_source, add_vehicles, auth, make_owner, post

PLATE = "KA01AA0001"
ODO = "registration,recorded_at,reading_km\n"
TRIPS = "registration,started_at,ended_at,distance_km,source\n"
ENERGY = "registration,occurred_at,event_type,quantity,unit,is_full,odometer_km\n"


def readings(change=None):
    rows = []
    for d in range(1, 21):
        km = 1000 + 100 * d
        if change and d == change[0]:
            km = change[1]
        rows.append(f"{PLATE},2026-11-{d:02d}T20:00:00,{km}\n")
    return ODO + "".join(rows)


def car_with_readings(client, auth):
    add_vehicles(client, auth)
    assert post(client, auth, "odometer", readings()).status_code == 200
    return client.get("/vehicles", headers=auth).json()[0]["id"]


def days(client, auth, vid):
    keep = ("odo_km", "gps_km", "state", "problem", "unexplained_km")
    return {
        r["day"]: {k: r[k] for k in keep}
        for r in client.get(f"/vehicles/{vid}/days", headers=auth).json()["days"]
    }


def conflicts_of(client):
    with client.session_factory() as s:
        return list(s.scalars(select(RowConflict).order_by(RowConflict.id)))


def log(client, kind="row_conflict_decided"):
    with client.session_factory() as s:
        return list(s.scalars(select(DecisionLog).where(DecisionLog.kind == kind).order_by(DecisionLog.id)))


def listed(client, auth):
    return report(client, auth)["checks"]["row_conflicts"]


def waiting(client, auth):
    items = report(client, auth)["headline"]["waiting_for_you"]["items"]
    return {i["kind"]: i["count"] for i in items}


def test_bh1_a_changed_reading_is_listed_with_both_figures_and_the_stored_one_stays(client, auth):
    vid = car_with_readings(client, auth)
    before = days(client, auth, vid)
    response = post(client, auth, "odometer", readings((10, 2090)))
    body = response.json()
    assert response.status_code == 200 and body["conflicts"] == 1 and body["loaded"] == 0
    assert body["conflict_rows"] == [
        {
            "line": 11,
            "kind": "reading",
            "registration": PLATE,
            "stored": {"reading_km": 2000.0},
            "uploaded": {"reading_km": 2090.0},
            "already": None,
            "state": "open",
        }
    ]
    assert body["conflict_message"] == (
        "1 rows differ from stored figures; the stored figures were kept. "
        "They are listed under Checks for your decision. First lines: 11."
    )
    rows = conflicts_of(client)
    assert len(rows) == 1 and rows[0].state == "open" and rows[0].actionable is True
    assert rows[0].upload_id == body["upload_id"] and rows[0].row_number == 11
    block = listed(client, auth)
    assert len(block["items"]) == 1
    item = block["items"][0]
    assert item["registration"] == PLATE and item["kind"] == "reading" and item["unit"] == "km"
    assert item["stored"] == {"reading_km": 2000.0} and item["uploaded"] == {"reading_km": 2090.0}
    assert item["text"].startswith(f"{PLATE}: the file of ")
    assert "has reading 2090 km for 2026-11-10T20:00:00; the stored figure is 2000 km." in item["text"]
    assert item["text"].endswith("The stored figure is still used.")
    assert waiting(client, auth)["row_conflicts"] == 1
    with client.session_factory() as s:
        assert s.scalars(select(OdometerReading).where(OdometerReading.reading_km == 2000)).one()
        assert s.scalar(select(Upload.rows_conflict).where(Upload.id == body["upload_id"])) == 1
    assert days(client, auth, vid) == before


def test_bh2_the_same_file_again_adds_nothing_new(client, auth):
    car_with_readings(client, auth)
    post(client, auth, "odometer", readings((10, 2090)))
    again = post(client, auth, "odometer", readings((10, 2090))).json()
    assert again["conflicts"] == 1 and again["conflict_rows"][0]["already"] == "already listed"
    assert len(conflicts_of(client)) == 1
    assert waiting(client, auth)["row_conflicts"] == 1


def test_bh3_use_needs_a_note_and_applies_a_review_not_an_overwrite(client, auth):
    vid = car_with_readings(client, auth)
    post(client, auth, "odometer", readings((10, 2090)))
    cid = conflicts_of(client)[0].id
    assert client.post(f"/row-conflicts/{cid}/use", json={"note": "  "}, headers=auth).status_code == 422
    assert client.post(f"/row-conflicts/{cid}/use", json={}, headers=auth).status_code == 422
    before = days(client, auth, vid)
    done = client.post(f"/row-conflicts/{cid}/use", json={"note": "the file was right"}, headers=auth)
    assert done.status_code == 200 and done.json()["state"] == "used"
    with client.session_factory() as s:
        review = s.scalars(select(OdometerReadingReview)).one()
        assert review.status == "corrected" and review.corrected_km == 2090
        assert s.scalar(select(func.count()).select_from(OdometerReading).where(OdometerReading.reading_km == 2000)) == 1
    assert days(client, auth, vid) != before
    entry = log(client)[0]
    assert entry.choice == "used" and entry.note == "the file was right"
    assert entry.effect["stored"] == {"reading_km": 2000.0} and entry.effect["uploaded_figure"] == {"reading_km": 2090.0}
    assert "2000 km" in entry.effect["text"] and "2090 km" in entry.effect["text"]
    assert conflicts_of(client)[0].decision_id == entry.id
    assert waiting(client, auth).get("row_conflicts") is None
    assert listed(client, auth)["items"][0]["state"] == "used"
    assert client.post(f"/row-conflicts/{cid}/use", json={"note": "again"}, headers=auth).status_code == 409


def test_bh4_keep_changes_nothing_and_a_repeat_does_not_reopen(client, auth):
    vid = car_with_readings(client, auth)
    post(client, auth, "odometer", readings((10, 2090)))
    cid = conflicts_of(client)[0].id
    before = days(client, auth, vid)
    done = client.post(f"/row-conflicts/{cid}/keep", headers=auth)
    assert done.status_code == 200 and done.json()["state"] == "kept"
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(OdometerReadingReview)) == 0
    assert days(client, auth, vid) == before
    entry = log(client)[0]
    assert entry.choice == "kept" and entry.leaves_evidence_out is False and entry.effect["change"] == "no change"
    assert waiting(client, auth).get("row_conflicts") is None
    again = post(client, auth, "odometer", readings((10, 2090))).json()
    assert again["conflict_rows"][0]["already"].startswith("already decided on ")
    assert conflicts_of(client)[0].state == "kept" and len(conflicts_of(client)) == 1
    assert client.post(f"/row-conflicts/{cid}/keep", json={"note": "x"}, headers=auth).status_code == 409
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(HoldMark).where(HoldMark.kind == "conflict")) == 0


def test_bh5_reverse_puts_the_stored_figure_back_and_links_the_entries(client, auth):
    vid = car_with_readings(client, auth)
    post(client, auth, "odometer", readings((10, 2090)))
    cid = conflicts_of(client)[0].id
    before = days(client, auth, vid)
    client.post(f"/row-conflicts/{cid}/use", json={"note": "file right"}, headers=auth)
    assert client.post(f"/row-conflicts/{cid}/reverse", json={}, headers=auth).status_code == 422
    done = client.post(f"/row-conflicts/{cid}/reverse", json={"note": "no it was not"}, headers=auth)
    assert done.status_code == 200 and done.json()["state"] == "reversed"
    assert days(client, auth, vid) == before
    first, second = log(client)
    assert second.choice == "reversed" and second.reverses_id == first.id
    with client.session_factory() as s:
        review = s.scalars(select(OdometerReadingReview)).one()
        assert review.status == "confirmed" and review.corrected_km is None
    assert client.post(f"/row-conflicts/{cid}/reverse", json={"note": "x"}, headers=auth).status_code == 409
    post(client, auth, "odometer", readings((11, 2250)))
    cid2 = conflicts_of(client)[1].id
    assert client.post(f"/row-conflicts/{cid2}/reverse", json={"note": "x"}, headers=auth).status_code == 409


def fill_scene(client, auth, quantity=40, odometer=1500):
    car_with_readings(client, auth)
    text = ENERGY + (
        f"{PLATE},2026-11-05T13:00:00,refuel,30,litre,true,1500\n"
        f"{PLATE},2026-11-09T13:00:00,refuel,{quantity},litre,true,{odometer}\n"
        f"{PLATE},2026-11-13T13:00:00,refuel,30,litre,true,2300\n"
    )
    assert post(client, auth, "energy", text).status_code == 200
    with client.session_factory() as s:
        return s.scalars(select(EnergyEvent).where(EnergyEvent.quantity == quantity)).one().id


def test_bh6_a_fill_quantity_conflict_is_applied_through_the_quantity_review(client, auth):
    event = fill_scene(client, auth, quantity=40, odometer=1900)
    changed = ENERGY + f"{PLATE},2026-11-09T13:00:00,refuel,45,litre,true,1900\n"
    body = post(client, auth, "energy", changed).json()
    assert body["conflicts"] == 1
    row = conflicts_of(client)[0]
    assert row.kind == "fill" and row.stored == {"quantity": 40.0} and row.uploaded == {"quantity": 45.0}
    assert row.unit == "litre" and row.actionable is True
    done = client.post(f"/row-conflicts/{row.id}/use", json={"note": "45 on the slip"}, headers=auth)
    assert done.status_code == 200
    with client.session_factory() as s:
        review = s.scalars(select(EnergyEventReview)).one()
        assert review.energy_event_id == event and review.status == "corrected" and review.corrected_quantity == 45
        assert s.get(EnergyEvent, event).quantity == 40
    entry = log(client)[0]
    assert entry.effect["stored"] == {"quantity": 40.0} and entry.effect["uploaded_figure"] == {"quantity": 45.0}


def test_bh6_a_fill_full_flag_and_odometer_conflict_use_their_own_reviews(client, auth):
    fill_scene(client, auth, quantity=40, odometer=1900)
    changed = ENERGY + f"{PLATE},2026-11-09T13:00:00,refuel,40,litre,false,1905\n"
    post(client, auth, "energy", changed)
    row = conflicts_of(client)[0]
    assert row.actionable is True and set(row.uploaded) == {"is_full", "odometer_km"}
    assert client.post(f"/row-conflicts/{row.id}/use", json={"note": "slip"}, headers=auth).status_code == 200
    with client.session_factory() as s:
        assert s.scalars(select(EnergyEventFullReview)).one().is_full is False


def test_bh6_a_fill_differing_in_amount_is_listed_and_can_only_be_kept(client, auth):
    fill_scene(client, auth, quantity=40, odometer=1900)
    changed = "registration,occurred_at,event_type,quantity,unit,is_full,odometer_km,amount\n" + (
        f"{PLATE},2026-11-09T13:00:00,refuel,40,litre,true,1900,100\n"
    )
    body = post(client, auth, "energy", changed).json()
    assert body["conflicts"] == 1
    row = conflicts_of(client)[0]
    assert row.actionable is False and set(row.uploaded) == {"amount"}
    refused = client.post(f"/row-conflicts/{row.id}/use", json={"note": "slip"}, headers=auth)
    assert refused.status_code == 409
    item = listed(client, auth)["items"][0]
    assert item["actionable"] is False and "cannot be changed from the page" in item["text"]
    assert waiting(client, auth)["row_conflicts"] == 1
    assert client.post(f"/row-conflicts/{row.id}/keep", headers=auth).json()["state"] == "kept"


def test_bh6_a_fill_odometer_that_was_not_stored_cannot_be_applied(client, auth):
    car_with_readings(client, auth)
    plain = "registration,occurred_at,event_type,quantity,unit\n" + f"{PLATE},2026-11-09T13:00:00,refuel,40,litre\n"
    post(client, auth, "energy", plain)
    post(client, auth, "energy", ENERGY + f"{PLATE},2026-11-09T13:00:00,refuel,40,litre,true,1900\n")
    row = conflicts_of(client)[0]
    assert row.actionable is False and row.stored == {"odometer_km": None}


def test_bh7_a_trip_distance_conflict_writes_a_trip_figure_review(client, auth):
    vid = car_with_readings(client, auth)
    add_source(client, auth, "gps", "all_movement")
    first = TRIPS + f"{PLATE},2026-11-10T09:00:00,2026-11-10T10:00:00,60,gps\n"
    assert post(client, auth, "trips", first).status_code == 200
    gps = days(client, auth, vid)["2026-11-10"]["gps_km"]
    second = TRIPS + f"{PLATE},2026-11-10T09:00:00,2026-11-10T10:00:00,80,gps\n"
    body = post(client, auth, "trips", second).json()
    assert body["conflicts"] == 1 and body["conflict_rows"][0]["kind"] == "trip"
    row = conflicts_of(client)[0]
    assert row.stored == {"distance_km": 60.0} and row.uploaded == {"distance_km": 80.0}
    done = client.post(f"/row-conflicts/{row.id}/use", json={"note": "log says 80"}, headers=auth)
    assert done.status_code == 200
    with client.session_factory() as s:
        review = s.scalars(select(TripFigureReview)).one()
        assert review.status == "corrected" and review.corrected_km == 80
        assert s.scalars(select(GpsTrip)).one().distance_km == 60
    assert days(client, auth, vid)["2026-11-10"]["gps_km"] == gps + 20
    assert client.post(f"/row-conflicts/{row.id}/reverse", json={"note": "no"}, headers=auth).status_code == 200
    assert days(client, auth, vid)["2026-11-10"]["gps_km"] == gps


def test_bh7_a_corrected_trip_figure_that_is_implausible_is_held(client, auth):
    vid = car_with_readings(client, auth)
    add_source(client, auth, "gps", "all_movement")
    post(client, auth, "trips", TRIPS + f"{PLATE},2026-11-10T09:00:00,2026-11-10T10:00:00,60,gps\n")
    post(client, auth, "trips", TRIPS + f"{PLATE},2026-11-10T09:00:00,2026-11-10T10:00:00,900,gps\n")
    row = conflicts_of(client)[0]
    client.post(f"/row-conflicts/{row.id}/use", json={"note": "log says 900"}, headers=auth)
    held = report(client, auth)["checks"]["implausible_trips"]
    assert len(held) == 1 and held[0]["distance_km"] == 900


def test_bh8_a_different_uploaded_figure_supersedes_the_open_one(client, auth):
    car_with_readings(client, auth)
    post(client, auth, "odometer", readings((10, 2090)))
    post(client, auth, "odometer", readings((10, 2095)))
    rows = conflicts_of(client)
    assert [r.state for r in rows] == ["superseded", "open"]
    assert [r.uploaded for r in rows] == [{"reading_km": 2090.0}, {"reading_km": 2095.0}]
    items = listed(client, auth)["items"]
    assert len(items) == 1 and items[0]["uploaded"] == {"reading_km": 2095.0}
    assert waiting(client, auth)["row_conflicts"] == 1
    post(client, auth, "odometer", readings((10, 2090)))
    assert [r.state for r in conflicts_of(client)] == ["open", "superseded"]


def test_bh9_an_old_open_conflict_names_the_car_not_fully_checked(client, auth):
    car_with_readings(client, auth)
    post(client, auth, "odometer", readings((10, 2090)))
    with client.session_factory() as s:
        mark = s.scalars(select(HoldMark).where(HoldMark.kind == "conflict")).one()
        mark.first_seen_on = now_ist().date() - timedelta(days=20)
        s.commit()
    body = report(client, auth)
    entry = body["headline"]["not_fully_checked"]["cars"][0]
    assert entry["registration"] == PLATE
    assert entry["items"] == [{"kind": "row_conflict", "count": 1, "oldest_waiting_days": 20}]
    assert entry["text"] == "not fully checked: 1 row differing from stored figures held for 20 days"
    assert body["checks"]["row_conflicts"]["items"][0]["waiting_days"] == 20
    lines = summary(client, auth)["cars"][0]["caveat_lines"]
    assert "1 uploaded figure differs from the stored figure and is not used (oldest 20 days)" in lines


def test_bh10_a_failed_rebuild_stores_nothing(client, auth, monkeypatch):
    car_with_readings(client, auth)
    post(client, auth, "odometer", readings((10, 2090)))
    cid = conflicts_of(client)[0].id

    def broken(*args, **kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(conflicts_service, "rebuild", broken)
    done = client.post(f"/row-conflicts/{cid}/use", json={"note": "x"}, headers=auth)
    assert done.status_code == 500
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(OdometerReadingReview)) == 0
        assert s.scalar(select(func.count()).select_from(DecisionLog).where(DecisionLog.kind == "row_conflict_decided")) == 0
        assert s.get(RowConflict, cid).state == "open"


def test_bh11_another_owner_a_read_and_the_register(client, auth):
    car_with_readings(client, auth)
    post(client, auth, "odometer", readings((10, 2090)))
    cid = conflicts_of(client)[0].id
    other = make_owner(client, "B Cabs", "token-b")
    for action in ("keep", "use", "reverse"):
        assert client.post(f"/row-conflicts/{cid}/{action}", json={"note": "x"}, headers=other).status_code == 404
    assert report(client, other)["checks"]["row_conflicts"] == {"items": [], "text": ""}
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (RowConflict, DecisionLog, HoldMark, Upload)]
    report(client, auth)
    summary(client, auth)
    with client.session_factory() as s:
        after = [s.scalar(select(func.count()).select_from(t)) for t in (RowConflict, DecisionLog, HoldMark, Upload)]
    assert before == after
    assert "row_conflict" in {e["kind"] for e in NOTE_REGISTER}
    for action in ("keep", "use", "reverse"):
        assert decisions_service.DECISION_ENDPOINTS[("POST", f"/row-conflicts/{{conflict_id}}/{action}")] == (
            "row_conflict_decided",
        )


def test_bh11_an_identical_reupload_is_still_a_duplicate(client, auth):
    car_with_readings(client, auth)
    again = post(client, auth, "odometer", readings()).json()
    assert again["duplicates"] == 20 and again["conflicts"] == 0 and again["conflict_message"] is None
    assert conflicts_of(client) == []


def test_bh_recent_uploads_carry_the_conflict_line(client, auth):
    car_with_readings(client, auth)
    post(client, auth, "odometer", readings((10, 2090)))
    first = report(client, auth)["checks"]["recent_uploads"][0]
    assert first["rows_conflict"] == 1
    assert first["conflicts_text"] == (
        "1 row differed from stored figures; the stored figures were kept. See Rows that differ from stored figures."
    )
