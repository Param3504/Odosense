from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.models import DecisionLog, Flag, Owner, OwnerSetting, TripSource, Vehicle
from app.routers import settings as settings_router
from app.services.rebuild import rebuild
from app.timeutil import now_ist
from test_flagging import add_pattern
from test_freshness import seed as freshness_seed
from test_report import report
from test_summary import summary
from test_upload import auth, make_owner


def two_cars(client, letters="GGGGG", owner_name="A Cabs"):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner).where(Owner.name == owner_name)).one()
        s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        cars = []
        for plate in ("KA01AA0001", "KA01AA0002"):
            car = Vehicle(
                owner_id=owner.id,
                registration=plate,
                model="Dzire",
                energy_type="petrol",
                baseline_efficiency=18,
                efficiency_unit="km/l",
            )
            s.add(car)
            s.flush()
            add_pattern(s, owner, car, letters)
            cars.append(car)
        s.commit()
        rebuild(s, owner.id, {c.id for c in cars}, None, datetime(2026, 12, 1, 9), "data_changed")
        s.commit()
        return owner.id


def entries(client, kind="setting_changed"):
    with client.session_factory() as s:
        return list(s.scalars(select(DecisionLog).where(DecisionLog.kind == kind).order_by(DecisionLog.id)))


def stored(client):
    with client.session_factory() as s:
        return {r.key: r.value for r in s.scalars(select(OwnerSetting))}


def put(client, auth, **body):
    return client.put("/settings", json=body, headers=auth)


def decisions(client, auth):
    today = now_ist().date()
    return client.get(
        "/fleet/decisions",
        params={"start": (today - timedelta(days=30)).isoformat(), "end": today.isoformat()},
        headers=auth,
    ).json()


def test_ba1_a_raised_tolerance_with_a_note_logs_one_entry_with_the_figures(client, auth):
    two_cars(client)
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Flag).where(Flag.status == "open")) == 2
    response = put(client, auth, tol_pct=0.2, note="the GPS is poor on these cars")
    assert response.status_code == 200
    rows = entries(client)
    assert len(rows) == 1
    entry = rows[0]
    effect = entry.effect
    assert entry.vehicle_id is None and entry.item_kind == "setting" and entry.choice == "raised"
    assert entry.note == "the GPS is poor on these cars" and entry.leaves_evidence_out is True
    assert effect["key"] == "tol_pct" and effect["before"] == 0.1 and effect["after"] == 0.2
    assert effect["default"] == 0.1 and effect["loosens"] is True
    assert effect["flags_withdrawn"] == 2 and effect["flags_added"] == 0 and effect["days_changed"] == 10
    assert len(effect["withdrawn"]) == 2 and {w["kind"] for w in effect["withdrawn"]} == {"distance_persistent"}
    assert effect["text"] == "tol_pct raised from 0.1 to 0.2: 2 flags withdrawn, 10 car days changed."
    group = decisions(client, auth)["cars"][-1]
    assert group["registration"] == "Fleet and sources" and group["leaving_evidence_out"] == 1
    assert group["decisions"][0]["text"].startswith(effect["text"])
    assert "Note: the GPS is poor on these cars" in group["decisions"][0]["text"]
    flags = client.get("/flags", headers=auth).json()
    assert {f["status"] for f in flags} == {"withdrawn"}
    assert {f["withdrawn_reason"] for f in flags} == {"settings_changed"}
    assert {f["withdrawn_note"] for f in flags} == {"tol_pct: the GPS is poor on these cars"}
    assert {f["withdrawn_reason_text"] for f in flags} == {"a setting was changed"}


@pytest.mark.parametrize("note", ["MISSING", "", "   ", "x" * 501])
def test_ba2_a_loosening_without_a_usable_note_is_refused_and_nothing_is_written(client, auth, note):
    two_cars(client)
    body = {"tol_pct": 0.2}
    if note != "MISSING":
        body["note"] = note
    response = client.put("/settings", json=body, headers=auth)
    assert response.status_code == 422
    errors = response.json()["errors"]
    assert errors and (
        errors[0]["message"] == "a note is required: say why" or "at most 500" in errors[0]["message"]
    )
    assert entries(client) == [] and stored(client) == {}
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Flag).where(Flag.status == "open")) == 2


def test_ba3_a_tightening_needs_no_note_and_does_not_leave_evidence_out(client, auth):
    two_cars(client)
    assert put(client, auth, tol_pct=0.2, note="checked").status_code == 200
    assert put(client, auth, tol_pct=0.05).status_code == 200
    last = entries(client)[-1]
    assert last.choice == "lowered" and last.leaves_evidence_out is False and last.note is None
    assert last.effect["loosens"] is False and last.effect["before"] == 0.2 and last.effect["after"] == 0.05
    kept = put(client, auth, tol_pct=0.08, note="more careful now")
    assert kept.status_code == 200 and entries(client)[-1].note == "more careful now"


def test_ba4_persistence_days_raised_needs_a_note_and_lowered_does_not(client, auth):
    assert put(client, auth, persistence_days=5).status_code == 422
    assert put(client, auth, persistence_days=5, note="fewer early flags").status_code == 200
    assert put(client, auth, persistence_days=4).status_code == 200
    assert [e.choice for e in entries(client)] == ["raised", "lowered"]


def test_ba5_fleet_notice_share_lowered_needs_a_note_and_raised_does_not(client, auth):
    assert put(client, auth, fleet_notice_share=0.5).status_code == 422
    assert put(client, auth, fleet_notice_share=0.8).status_code == 200
    assert put(client, auth, fleet_notice_share=0.5, note="notice sooner").status_code == 200
    assert [e.leaves_evidence_out for e in entries(client)] == [False, True]


def test_ba6_a_key_outside_the_map_needs_no_note(client, auth):
    assert put(client, auth, peer_days=40).status_code == 200
    entry = entries(client)[0]
    assert entry.effect["loosens"] is False and entry.leaves_evidence_out is False
    assert entry.effect["text"] == "peer_days raised from 28 to 40: no flag, day or stale car changed."


def test_ba7_raising_stale_days_reports_the_cars_no_longer_stale(client, auth):
    today = now_ist().date()
    freshness_seed(client, trips=[("platform", today - timedelta(days=10))])
    response = put(client, auth, stale_days=60, note="we upload monthly")
    assert response.status_code == 200
    effect = entries(client)[0].effect
    assert effect["stale_cars_before"] == 1 and effect["stale_cars_after"] == 0
    assert effect["text"] == "stale_days raised from 3 to 60: no flag, day or stale car changed; 1 car no longer stale."
    back = put(client, auth, stale_days=3)
    assert back.status_code == 200
    again = entries(client)[1].effect
    assert again["stale_cars_before"] == 0 and again["stale_cars_after"] == 1
    assert "1 car now stale" in again["text"]


def test_ba8_two_keys_in_one_request_are_two_entries_that_say_so(client, auth):
    two_cars(client)
    response = put(client, auth, tol_pct=0.2, persistence_days=4, peer_days=40, note="all three")
    assert response.status_code == 200
    rows = entries(client)
    assert len(rows) == 3 and {e.effect["key"] for e in rows} == {"tol_pct", "persistence_days", "peer_days"}
    for entry in rows:
        assert "with the other 2 changes in the same request" in entry.effect["text"]
        assert entry.effect["flags_withdrawn"] == rows[0].effect["flags_withdrawn"]
    flags = client.get("/flags", headers=auth).json()
    assert {f["withdrawn_note"] for f in flags if f["status"] == "withdrawn"} <= {
        "tol_pct, persistence_days, peer_days: all three"
    }


def test_ba9_a_reset_to_the_default_is_logged_as_a_reset(client, auth):
    two_cars(client)
    assert put(client, auth, tol_pct=0.2, note="checked").status_code == 200
    assert put(client, auth, tol_pct=None).status_code == 200
    reset = entries(client)[-1]
    assert reset.choice == "reset" and reset.effect["after"] == 0.1 and reset.effect["before"] == 0.2
    assert reset.effect["loosens"] is False and reset.leaves_evidence_out is False
    assert reset.effect["text"].startswith("tol_pct reset to the default 0.1 (was 0.2)")
    assert stored(client) == {}
    assert put(client, auth, persistence_days=5, note="checked").status_code == 200
    assert put(client, auth, persistence_days=None).status_code == 200
    assert entries(client)[-1].choice == "reset" and entries(client)[-1].effect["loosens"] is False
    assert put(client, auth, tol_pct=0.2, note="again").status_code == 200
    assert put(client, auth, tol_pct=0.1).status_code == 200
    assert stored(client) == {} and entries(client)[-1].choice == "reset"
    assert put(client, auth, tol_pct=0.1).status_code == 200
    assert len(entries(client)) == 6


def test_ba10_an_unknown_key_and_a_note_alone_are_refused(client, auth):
    unknown = put(client, auth, nonsense=1, note="checked")
    assert unknown.status_code == 422 and "not a setting" in unknown.json()["errors"][0]["message"]
    alone = client.put("/settings", json={"note": "just a note"}, headers=auth)
    assert alone.status_code == 422 and alone.json()["errors"][0]["message"] == "no setting in the request"
    assert entries(client) == [] and stored(client) == {}


def test_ba11_a_failed_rebuild_stores_nothing(client, auth, monkeypatch):
    two_cars(client)

    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(settings_router, "rebuild_with_summary", broken)
    response = put(client, auth, tol_pct=0.2, note="checked")
    assert response.status_code == 500
    assert entries(client) == [] and stored(client) == {}
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Flag).where(Flag.status == "open")) == 2


def test_ba12_the_screen_reads_show_the_date_note_and_one_caveat_while_a_loosening_stands(client, auth):
    two_cars(client)
    before = {i["key"]: i for i in client.get("/settings", headers=auth).json()}
    assert before["tol_pct"]["changed_on"] is None and before["tol_pct"]["last_change"] is None
    assert report(client, auth)["checks"]["settings_changed"] == {"items": [], "text": ""}
    assert put(client, auth, tol_pct=0.2, note="poor GPS", peer_days=40).status_code == 200
    today = now_ist().date().isoformat()
    after = {i["key"]: i for i in client.get("/settings", headers=auth).json()}
    assert after["tol_pct"]["changed_on"] == today
    assert after["tol_pct"]["last_change"] == {"changed_on": today, "note": "poor GPS"}
    assert after["persistence_days"]["last_change"] is None
    block = report(client, auth)["checks"]["settings_changed"]
    assert {i["key"] for i in block["items"]} == {"tol_pct", "peer_days"}
    tol = next(i for i in block["items"] if i["key"] == "tol_pct")
    assert tol == {
        "key": "tol_pct",
        "value": 0.2,
        "default": 0.1,
        "changed_on": today,
        "note": "poor GPS",
        "loosens": True,
    }
    assert block["text"] == "2 settings differ from the defaults: tol_pct, peer_days."
    line = f"tol_pct is 0.2 (default 0.1) since {today}"
    cars = summary(client, auth)["cars"]
    assert cars and all(line in c["caveat_lines"] for c in cars)
    assert not any("peer_days is" in l for c in cars for l in c["caveat_lines"])
    csv_text = client.get("/fleet/summary.csv", headers=auth).content.decode("utf-8-sig")
    assert line in csv_text
    assert put(client, auth, tol_pct=None).status_code == 200
    assert not any(line in c["caveat_lines"] for c in summary(client, auth)["cars"])
    assert [i["key"] for i in report(client, auth)["checks"]["settings_changed"]["items"]] == ["peer_days"]


def test_ba12_more_than_five_loosening_overrides_end_in_a_count(client, auth):
    two_cars(client)
    body = {
        "tol_pct": 0.2,
        "tol_abs_km": 8,
        "persistence_days": 4,
        "cum_pct": 0.2,
        "cum_min_km": 40,
        "offline_flag_days": 4,
        "note": "seven at once",
    }
    assert put(client, auth, **body).status_code == 200
    lines = summary(client, auth)["cars"][0]["caveat_lines"]
    shown = [l for l in lines if " is " in l and "(default" in l]
    assert len(shown) == 5 and "and 1 more" in lines


def test_ba13_a_preview_is_a_dry_run_and_writes_no_entry(client, auth):
    two_cars(client)
    body = client.post("/settings/preview", json={"tol_pct": 0.2, "note": "ignored"}, headers=auth)
    assert body.status_code == 200 and body.json()["flags_withdrawn"] == 2
    assert entries(client) == [] and stored(client) == {}


def test_ba14_another_owner_sees_nothing_of_it(client, auth):
    two_cars(client)
    assert put(client, auth, tol_pct=0.2, note="checked").status_code == 200
    make_owner(client, "B Cabs", "token-b")
    other = {"Authorization": "Bearer token-b"}
    assert client.get("/fleet/decisions", headers=other).json()["cars"] == []
    assert report(client, other)["checks"]["settings_changed"] == {"items": [], "text": ""}
    items = {i["key"]: i for i in client.get("/settings", headers=other).json()}
    assert items["tol_pct"]["changed_on"] is None and items["tol_pct"]["last_change"] is None
