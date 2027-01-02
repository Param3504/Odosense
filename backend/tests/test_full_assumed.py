import pytest
from sqlalchemy import func, select

from app.models import DecisionLog, EnergyEvent, EnergyEventFullReview, EnergyWindow
from app.notes import NOTE_REGISTER
from app.routers import energy as energy_router
from test_report import report
from test_summary import summary
from test_upload import add_vehicles, auth, make_owner, post

PLATE = "KA01AA0001"
ODO = "registration,recorded_at,reading_km\n"
WITH_FULL = "registration,occurred_at,event_type,quantity,unit,is_full\n"
WITHOUT_FULL = "registration,occurred_at,event_type,quantity,unit\n"
REASON = "full fill assumed, not stated"


def scene(client, auth, days, flags=None, header=None):
    add_vehicles(client, auth)
    readings = ODO + "".join(f"{PLATE},2026-11-{d:02d}T20:00:00,{1000 + 100 * d}\n" for d in range(1, 21))
    assert post(client, auth, "odometer", readings).status_code == 200
    if header is None:
        header = WITHOUT_FULL if flags is None else WITH_FULL
    rows = []
    for i, day in enumerate(days):
        line = f"{PLATE},2026-11-{day:02d}T13:00:00,refuel,30,litre"
        if flags is not None:
            line += f",{flags[i]}"
        rows.append(line)
    response = post(client, auth, "energy", header + "\n".join(rows) + "\n")
    assert response.status_code == 200
    return client.get("/vehicles", headers=auth).json()[0]["id"]


def windows(client, auth, vid):
    return client.get(f"/vehicles/{vid}/days", headers=auth).json()["energy_windows"]


def closed(client, auth, vid):
    return [w for w in windows(client, auth, vid) if w["closed_at"] is not None]


def gap_flags(client, auth):
    out = []
    for f in client.get("/flags", params={"kind": "energy_gap"}, headers=auth).json():
        out.append(client.get(f"/flags/{f['id']}", headers=auth).json())
    return out


def event_ids(client):
    with client.session_factory() as s:
        return [e.id for e in s.scalars(select(EnergyEvent).order_by(EnergyEvent.occurred_at))]


def test_bf0_the_loader_stores_whether_the_flag_was_stated(client, auth):
    vid = scene(client, auth, [3, 6, 9])
    with client.session_factory() as s:
        events = list(s.scalars(select(EnergyEvent)))
    assert all(e.is_full is True for e in events)
    assert all(e.full_stated is False for e in events)


def test_bf1_two_assumed_windows_carry_the_label_and_need_a_third_for_a_flag(client, auth):
    vid = scene(client, auth, [3, 6, 9])
    ids = event_ids(client)
    shut = closed(client, auth, vid)
    assert [w["state"] for w in shut] == ["gap", "gap"]
    assert shut[0]["full_assumed_event_ids"] == [ids[0], ids[1]]
    assert shut[1]["full_assumed_event_ids"] == [ids[1], ids[2]]
    assert all(w["less_certain_reason"] == REASON for w in shut)
    assert shut[0]["full_assumed_fills"][0]["quantity"] == 30 and shut[0]["full_assumed_fills"][0]["unit"] == "litre"
    assert gap_flags(client, auth) == []
    assert post(
        client, auth, "energy", WITHOUT_FULL + f"{PLATE},2026-11-12T13:00:00,refuel,30,litre\n"
    ).status_code == 200
    flags = gap_flags(client, auth)
    assert len(flags) == 1
    assert flags[0]["facts"]["windows"] == 3 and flags[0]["facts"]["assumed_windows"] == 3
    assert "3 of these 3 windows rest on a full fill that the file did not state." in flags[0]["explanation"]


def test_bf2_the_same_data_with_the_flag_stated_flags_after_two_windows_with_no_label(client, auth):
    vid = scene(client, auth, [3, 6, 9], flags=["true", "true", "true"])
    shut = closed(client, auth, vid)
    assert all(w["full_assumed_event_ids"] == [] and w["less_certain_reason"] is None for w in shut)
    flags = gap_flags(client, auth)
    assert len(flags) == 1 and flags[0]["facts"]["windows"] == 2 and flags[0]["facts"]["assumed_windows"] == 0
    assert "did not state" not in flags[0]["explanation"]


def test_bf3_a_run_with_one_stated_window_is_judged_as_today(client, auth):
    vid = scene(client, auth, [3, 6, 9], flags=["true", "true", ""])
    shut = closed(client, auth, vid)
    assert shut[0]["full_assumed_event_ids"] == [] and len(shut[1]["full_assumed_event_ids"]) == 1
    flags = gap_flags(client, auth)
    assert len(flags) == 1 and flags[0]["facts"]["windows"] == 2 and flags[0]["facts"]["assumed_windows"] == 1
    assert "1 of these 2 windows rest on a full fill that the file did not state." in flags[0]["explanation"]


def test_bf4_the_setting_at_zero_flags_after_two_windows(client, auth):
    assert client.put("/settings", json={"assumed_extra_windows": 0}, headers=auth).status_code == 200
    scene(client, auth, [3, 6, 9])
    assert len(gap_flags(client, auth)) == 1


def test_bf_the_setting_has_its_range_and_a_rise_needs_a_note(client, auth):
    assert client.put("/settings", json={"assumed_extra_windows": 4}, headers=auth).status_code == 422
    assert client.put("/settings", json={"assumed_extra_windows": 1.5}, headers=auth).status_code == 422
    assert client.put("/settings", json={"assumed_extra_windows": 2}, headers=auth).status_code == 422
    assert client.put("/settings", json={"assumed_extra_windows": 2, "note": "slow feed"}, headers=auth).status_code == 200


def test_bf5_stating_the_flag_true_needs_no_note_and_clears_the_label(client, auth):
    vid = scene(client, auth, [3, 6, 9])
    ids = event_ids(client)
    assert gap_flags(client, auth) == []
    for event_id in ids:
        done = client.post(f"/energy-events/{event_id}/full", json={"is_full": True}, headers=auth)
        assert done.status_code == 200 and done.json()["is_full"] is True
    shut = closed(client, auth, vid)
    assert all(w["full_assumed_event_ids"] == [] for w in shut)
    assert len(gap_flags(client, auth)) == 1
    with client.session_factory() as s:
        entries = list(s.scalars(select(DecisionLog).where(DecisionLog.kind == "fill_full_review")))
    assert len(entries) == 3 and all(e.choice == "confirmed" and e.note is None for e in entries)
    assert all(e.leaves_evidence_out is False for e in entries)
    assert "full fill" in entries[0].effect["text"]


def test_bf6_stating_the_flag_false_needs_a_note_merges_windows_and_leaves_the_row_alone(client, auth):
    vid = scene(client, auth, [3, 6, 9], flags=["true", "true", "true"])
    ids = event_ids(client)
    before = len(closed(client, auth, vid))
    refused = client.post(f"/energy-events/{ids[1]}/full", json={"is_full": False, "note": "  "}, headers=auth)
    assert refused.status_code == 422 and refused.json()["detail"]["sentence"] == "A note is required: say why. Nothing was changed."
    assert client.post(f"/energy-events/{ids[1]}/full", json={"is_full": False}, headers=auth).status_code == 422
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(EnergyEventFullReview)) == 0
    done = client.post(
        f"/energy-events/{ids[1]}/full", json={"is_full": False, "note": "it was a top up"}, headers=auth
    )
    assert done.status_code == 200
    assert before == 2 and len(closed(client, auth, vid)) == 1
    with client.session_factory() as s:
        event = s.get(EnergyEvent, ids[1])
        assert event.is_full is True and event.quantity == 30
        entry = s.scalars(select(DecisionLog).where(DecisionLog.kind == "fill_full_review")).one()
        assert entry.leaves_evidence_out is True and entry.choice == "corrected" and entry.note == "it was a top up"
        assert entry.effect["field"] == "is_full" and entry.effect["before_figures"]["window"] is not None
        assert "not a full fill" in entry.effect["text"]
    back = client.post(f"/energy-events/{ids[1]}/full", json={"is_full": True}, headers=auth)
    assert back.status_code == 200 and len(closed(client, auth, vid)) == 2
    with client.session_factory() as s:
        entries = list(s.scalars(select(DecisionLog).where(DecisionLog.kind == "fill_full_review").order_by(DecisionLog.id)))
        assert entries[1].reverses_id == entries[0].id


def test_bf7_rows_loaded_before_the_slice_carry_no_label(client, auth):
    vid = scene(client, auth, [3, 6, 9])
    with client.session_factory() as s:
        for event in s.scalars(select(EnergyEvent)):
            event.full_stated = None
        s.commit()
    assert client.post("/rebuild", headers=auth).status_code == 200
    assert all(w["full_assumed_event_ids"] == [] and w["less_certain_reason"] is None for w in closed(client, auth, vid))


def test_bf8_a_review_that_fails_in_the_rebuild_stores_nothing(client, auth, monkeypatch):
    vid = scene(client, auth, [3, 6, 9])
    ids = event_ids(client)

    def boom(*args, **kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(energy_router, "rebuild", boom)
    response = client.post(f"/energy-events/{ids[1]}/full", json={"is_full": True}, headers=auth)
    assert response.status_code == 500
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(EnergyEventFullReview)) == 0
        assert s.scalar(select(func.count()).select_from(DecisionLog)) == 0


def test_bf9_owners_are_separate_and_reads_write_nothing(client, auth):
    vid = scene(client, auth, [3, 6, 9])
    ids = event_ids(client)
    other = make_owner(client, "B Cabs", "token-b")
    assert client.post(f"/energy-events/{ids[0]}/full", json={"is_full": True}, headers=other).status_code == 404
    assert client.post(f"/energy-events/{ids[0]}/full", json={"is_full": True, "extra": 1}, headers=auth).status_code == 422
    assert report(client, other)["checks"]["full_assumed"] == {"cars": [], "text": ""}
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (EnergyWindow, EnergyEventFullReview, DecisionLog)]
    report(client, auth)
    summary(client, auth)
    client.get(f"/vehicles/{vid}/days", headers=auth)
    with client.session_factory() as s:
        assert [s.scalar(select(func.count()).select_from(t)) for t in (EnergyWindow, EnergyEventFullReview, DecisionLog)] == before
    assert "full_assumed" in {e["kind"] for e in NOTE_REGISTER}


def test_bf_the_check_and_the_summary_name_the_car(client, auth):
    vid = scene(client, auth, [3, 6, 9])
    block = report(client, auth)["checks"]["full_assumed"]
    assert len(block["cars"]) == 1
    row = block["cars"][0]
    assert row["registration"] == PLATE and row["windows"] == 3 and row["fills"] == 3
    assert row["text"] == (
        f"{PLATE}: 3 windows rest on 3 fills whose full flag was not stated; they are less certain."
    )
    assert block["text"] == row["text"]
    assert [e["quantity"] for e in row["events"]] == [30, 30, 30]
    body = summary(client, auth)
    assert row["text"] in body["cars"][0]["caveat_lines"]
    assert row["text"] in client.get("/fleet/summary.csv", headers=auth).text
    client.post(f"/energy-events/{row['events'][0]['event_id']}/full", json={"is_full": True}, headers=auth)
    for item in row["events"][1:]:
        client.post(f"/energy-events/{item['event_id']}/full", json={"is_full": True}, headers=auth)
    assert report(client, auth)["checks"]["full_assumed"]["cars"] == []
