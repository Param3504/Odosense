from sqlalchemy import func, select

from app.models import DecisionLog, DeviceOverlapNote, GpsTrip, TripOverlap, TripPrimaryDevice, Upload
from app.notes import NOTE_REGISTER
from app.services import decisions as decisions_service
from app.services import devices as devices_service
from test_notes import report
from test_summary import summary
from test_upload import add_source, add_vehicles, auth, make_owner, post

PLATE = "KA01AA0001"
ODO = "registration,recorded_at,reading_km\n"
TRIPS = "registration,started_at,ended_at,distance_km,source,device_serial\n"
PLAIN = "registration,started_at,ended_at,distance_km,source\n"


def readings(days=5):
    return ODO + "".join(
        f"{PLATE},2026-11-{d:02d}T22:00:00,{1000 + 80 * d}\n" for d in range(1, days + 1)
    )


def device_trips(serial, days=5, km=80, start="08:00:00", end="10:00:00", source="gps"):
    return TRIPS + "".join(
        f"{PLATE},2026-11-{d:02d}T{start},2026-11-{d:02d}T{end},{km},{source},{serial}\n" for d in range(1, days + 1)
    )


def scene(client, auth, days=5):
    add_vehicles(client, auth)
    add_source(client, auth, "gps", "all_movement")
    assert post(client, auth, "odometer", readings(days)).status_code == 200
    return client.get("/vehicles", headers=auth).json()[0]["id"]


def days_of(client, auth, vid):
    return {r["day"]: r for r in client.get(f"/vehicles/{vid}/days", headers=auth).json()["days"]}


def overlaps(client):
    with client.session_factory() as s:
        return list(s.scalars(select(TripOverlap).order_by(TripOverlap.id)))


def notes(client):
    with client.session_factory() as s:
        return list(s.scalars(select(DeviceOverlapNote)))


def block(client, auth):
    return report(client, auth)["checks"]["device_overlap"]


def two_devices(client, auth, km_b=80, days=5):
    vid = scene(client, auth, days)
    assert post(client, auth, "trips", device_trips("DEV-A", days)).status_code == 200
    body = post(client, auth, "trips", device_trips("DEV-B", days, km_b, "08:00:30", "10:00:30")).json()
    assert body["loaded"] == 0 and body["overlaps"] == days
    return vid


def test_bj1_a_second_devices_overlapping_trips_are_recorded_and_noted(client, auth):
    vid = scene(client, auth)
    post(client, auth, "trips", device_trips("DEV-A"))
    before = days_of(client, auth, vid)
    body = post(client, auth, "trips", device_trips("DEV-B", 5, 80, "08:00:30", "10:00:30")).json()
    assert body["loaded"] == 0 and body["overlaps"] == 5
    rows = overlaps(client)
    assert len(rows) == 5 and all(r.upload_id == body["upload_id"] for r in rows)
    assert all(r.overlap_share > 0.99 and r.distance_km == 80 for r in rows)
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(GpsTrip)) == 5
    after = days_of(client, auth, vid)
    assert [d["gps_km"] for d in after.values()] == [d["gps_km"] for d in before.values()]
    assert all(d["problem"] != "gps_exceeds_odometer" for d in after.values())
    stored = notes(client)
    assert len(stored) == 1
    note = stored[0]
    assert (note.trips, note.km_once, note.km_twice) == (5, 400, 800)
    item = block(client, auth)["cars"][0]
    assert item["device_a"] == "DEV-A" and item["device_b"] == "DEV-B" and item["primary_device"] is None
    assert item["text"] == (
        f"{PLATE}, source gps: devices DEV-A and DEV-B report overlapping trips: 5 trips, 400.0 km counted once, "
        "800.0 km if both were counted. The figure used is device DEV-A's (the first loaded)."
    )


def test_bj2_the_same_file_again_adds_nothing(client, auth):
    two_devices(client, auth)
    again = post(client, auth, "trips", device_trips("DEV-B", 5, 80, "08:00:30", "10:00:30")).json()
    assert again["overlaps"] == 5
    assert len(overlaps(client)) == 5 and len(notes(client)) == 1


def test_bj3_when_b_is_loaded_first_a_is_the_recorded_one(client, auth):
    scene(client, auth)
    post(client, auth, "trips", device_trips("DEV-B", 5, 80, "08:00:30", "10:00:30"))
    post(client, auth, "trips", device_trips("DEV-A"))
    item = block(client, auth)["cars"][0]
    assert item["device_a"] == "DEV-B" and item["device_b"] == "DEV-A"
    assert "The figure used is device DEV-B's (the first loaded)." in item["text"]


def test_bj4_two_trips_only_make_no_note(client, auth):
    scene(client, auth)
    post(client, auth, "trips", device_trips("DEV-A", 2))
    post(client, auth, "trips", device_trips("DEV-B", 2, 80, "08:00:30", "10:00:30"))
    assert len(overlaps(client)) == 2 and notes(client) == []
    assert block(client, auth) == {"cars": [], "text": ""}


def test_bj5_an_overlap_below_the_share_is_not_recorded(client, auth):
    scene(client, auth)
    post(client, auth, "trips", device_trips("DEV-A"))
    body = post(client, auth, "trips", device_trips("DEV-B", 5, 80, "09:30:00", "11:30:00")).json()
    assert body["overlaps"] == 5 and overlaps(client) == []


def test_bj6_naming_the_other_device_swaps_which_figure_is_used(client, auth):
    vid = two_devices(client, auth, km_b=78)
    before = days_of(client, auth, vid)
    assert [d["gps_km"] for d in before.values()][:5] == [80.0] * 5
    path = f"/vehicles/{vid}/primary-device"
    body = {"source": "gps", "device_serial": "DEV-B", "note": "B is the one with the good antenna"}
    assert client.post(path, json={**body, "note": " "}, headers=auth).status_code == 422
    assert client.post(path, json={**body, "device_serial": "DEV-Z"}, headers=auth).status_code == 422
    assert client.post(path, json={**body, "extra": 1}, headers=auth).status_code == 422
    done = client.post(path, json=body, headers=auth)
    assert done.status_code == 200
    after = days_of(client, auth, vid)
    assert [d["gps_km"] for d in after.values()][:5] == [78.0] * 5
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(GpsTrip)) == 5
        assert s.scalar(select(func.count()).select_from(TripOverlap)) == 5
        assert s.scalars(select(TripPrimaryDevice)).one().note == body["note"]
        entry = s.scalars(select(DecisionLog).where(DecisionLog.kind == "primary_device")).one()
    assert entry.leaves_evidence_out is True and entry.effect["gps_km_before"] == 400 and entry.effect["gps_km_after"] == 390
    item = block(client, auth)["cars"][0]
    assert item["primary_device"] == "DEV-B" and "The figure used is device DEV-B's, named on " in item["text"]
    back = client.post(path, json={**body, "device_serial": "DEV-A", "note": "A after all"}, headers=auth)
    assert back.status_code == 200
    assert [d["gps_km"] for d in days_of(client, auth, vid).values()][:5] == [80.0] * 5


def test_bj6_a_primary_trip_over_the_speed_limit_is_not_added(client, auth):
    vid = scene(client, auth)
    post(client, auth, "trips", device_trips("DEV-A", 5, 80))
    post(client, auth, "trips", device_trips("DEV-B", 5, 800, "08:00:30", "10:00:30"))
    done = client.post(
        f"/vehicles/{vid}/primary-device",
        json={"source": "gps", "device_serial": "DEV-B", "note": "use B"},
        headers=auth,
    )
    assert done.status_code == 200
    item = block(client, auth)["cars"][0]
    assert "5 overlapping trips were over the speed limit and not added." in item["text"]


def test_bj7_trips_with_no_serial_are_not_recorded(client, auth):
    scene(client, auth)
    plain = PLAIN + "".join(
        f"{PLATE},2026-11-{d:02d}T08:00:00,2026-11-{d:02d}T10:00:00,80,gps\n" for d in range(1, 6)
    )
    post(client, auth, "trips", plain)
    shifted = PLAIN + "".join(
        f"{PLATE},2026-11-{d:02d}T08:00:30,2026-11-{d:02d}T10:00:30,80,gps\n" for d in range(1, 6)
    )
    body = post(client, auth, "trips", shifted).json()
    assert body["overlaps"] == 5 and overlaps(client) == []


def test_bj8_different_sources_are_not_an_overlap_of_this_kind(client, auth):
    scene(client, auth)
    add_source(client, auth, "second", "all_movement")
    post(client, auth, "trips", device_trips("DEV-A"))
    body = post(client, auth, "trips", device_trips("DEV-B", 5, 80, "08:00:30", "10:00:30", "second")).json()
    assert body["overlaps"] == 0 and body["loaded"] == 5 and overlaps(client) == []


def test_bj9_a_failed_rebuild_another_owner_reads_and_the_register(client, auth, monkeypatch):
    vid = two_devices(client, auth, km_b=78)

    def broken(*args, **kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(devices_service, "rebuild", broken)
    path = f"/vehicles/{vid}/primary-device"
    body = {"source": "gps", "device_serial": "DEV-B", "note": "use B"}
    assert client.post(path, json=body, headers=auth).status_code == 500
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(TripPrimaryDevice)) == 0
        assert s.scalar(select(func.count()).select_from(DecisionLog).where(DecisionLog.kind == "primary_device")) == 0
    monkeypatch.undo()
    other = make_owner(client, "B Cabs", "token-b")
    assert client.post(path, json=body, headers=other).status_code == 404
    assert report(client, other)["checks"]["device_overlap"] == {"cars": [], "text": ""}
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (TripOverlap, DeviceOverlapNote, DecisionLog, Upload)]
    report(client, auth)
    summary(client, auth)
    with client.session_factory() as s:
        after = [s.scalar(select(func.count()).select_from(t)) for t in (TripOverlap, DeviceOverlapNote, DecisionLog, Upload)]
    assert before == after
    assert "device_overlap" in {e["kind"] for e in NOTE_REGISTER}
    assert decisions_service.DECISION_ENDPOINTS[("POST", "/vehicles/{vehicle_id}/primary-device")] == ("primary_device",)


def test_bj_the_summary_carries_one_line_per_car(client, auth):
    two_devices(client, auth)
    data = summary(client, auth, start="2026-11-01", end="2026-11-05")
    lines = [line for line in data["cars"][0]["caveat_lines"] if "report overlapping trips" in line]
    assert len(lines) == 1 and "800.0 km if both were counted" in lines[0]


def test_bj_the_settings_have_ranges_and_raising_them_needs_a_note(client, auth):
    add_vehicles(client, auth)
    assert client.put("/settings", json={"device_overlap_share": 0.05}, headers=auth).status_code == 422
    assert client.put("/settings", json={"device_overlap_min_trips": 0}, headers=auth).status_code == 422
    assert client.put("/settings", json={"device_overlap_min_trips": 5}, headers=auth).status_code == 422
    ok = client.put("/settings", json={"device_overlap_min_trips": 5, "note": "fewer notes"}, headers=auth)
    assert ok.status_code == 200
    assert client.put("/settings", json={"device_overlap_min_trips": 2}, headers=auth).status_code == 200
