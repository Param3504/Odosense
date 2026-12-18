import re
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.db import Base
from app.ingest import loader
from app.models import DailyReconciliation, Owner, Upload
from app.timeutil import now_ist
from test_report import report
from test_upload import TRIP_HEADER, add_source, add_vehicles, auth, make_owner, post

ODO_HEADER = "registration,recorded_at,reading_km\n"


def odometer_text(reg="KA01AA0001", days=3, start=1000, per_day=100):
    rows = [f"{reg},2026-11-0{d + 1}T12:00:00,{start + per_day * d}" for d in range(days)]
    return ODO_HEADER + "\n".join(rows) + "\n"


def trip_text(reg="KA01AA0001", days=3):
    rows = [
        f"{reg},2026-11-0{d + 1}T08:00:00,2026-11-0{d + 1}T09:00:00,100,platform"
        for d in range(1, days)
    ]
    return TRIP_HEADER + "\n".join(rows) + "\n"


def load_fleet(client, auth, reg="KA01AA0001"):
    add_vehicles(client, auth, (f"{reg},Dzire,petrol,18,km/l",))
    add_source(client, auth, "platform", "all_movement")
    assert post(client, auth, "trips", trip_text(reg)).status_code == 200
    assert post(client, auth, "odometer", odometer_text(reg)).status_code == 200


def uploads(client, owner_name="A Cabs"):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner).where(Owner.name == owner_name)).one()
        return list(s.scalars(select(Upload).where(Upload.owner_id == owner.id).order_by(Upload.id)))


def owner_row(client, name="A Cabs"):
    with client.session_factory() as s:
        return s.scalars(select(Owner).where(Owner.name == name)).one()


def lag(client, auth):
    return report(client, auth)["headline"]["report_lag"]


def break_rebuild(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("secret path /var/db")

    monkeypatch.setattr(loader, "rebuild", boom)


def fail_one(client, auth, monkeypatch, text=None):
    break_rebuild(monkeypatch)
    response = post(client, auth, "odometer", text or odometer_text(start=1300, days=2).replace("2026-11-0", "2026-11-1"))
    monkeypatch.undo()
    return response


def numbers_in(text):
    return {float(x) for x in re.findall(r"\d+(?:\.\d+)?", text)}


def test_v1_a_good_upload_is_done_and_the_report_is_not_lagging(client, auth):
    load_fleet(client, auth)
    response = post(client, auth, "odometer", odometer_text(days=4)).json()
    assert response["rebuild_state"] == "done" and response["rebuild_message"] is None
    last = uploads(client)[-1]
    assert last.rebuild_state == "done" and last.rebuilt_at is not None and last.rebuild_error is None
    state = lag(client, auth)
    assert state["lagging"] is False and state["message"] is None and state["pending_uploads"] == 0
    assert state["failed_uploads"] == 0 and state["uploads"] == [] and state["latest_upload_at"] is None


def test_v2_a_failed_rebuild_is_stored_and_answered_with_200(client, auth, monkeypatch):
    load_fleet(client, auth)
    before = owner_row(client).last_rebuilt_at
    with client.session_factory() as s:
        days_before = s.scalar(select(func.count()).select_from(DailyReconciliation))
    response = fail_one(client, auth, monkeypatch)
    assert response.status_code == 200
    body = response.json()
    assert body["rebuild_state"] == "failed" and "POST /rebuild" in body["rebuild_message"]
    assert body["loaded"] == 2
    last = uploads(client)[-1]
    assert last.rebuild_state == "failed" and last.rebuild_error == "RuntimeError"
    assert "secret" not in (last.rebuild_error or "")
    assert owner_row(client).last_rebuilt_at == before
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(DailyReconciliation)) == days_before


def test_v3_the_report_names_the_failed_upload_and_every_number_is_a_field(client, auth, monkeypatch):
    load_fleet(client, auth)
    flagged_before = report(client, auth)["headline"]["cars_flagged"]["count"]
    fail_one(client, auth, monkeypatch)
    state = lag(client, auth)
    assert state["failed_uploads"] == 1 and state["pending_uploads"] == 0 and state["lagging"] is True
    assert state["latest_upload_at"] in state["message"] and state["rebuilt_at"] in state["message"]
    assert state["message"].startswith("The rebuild after the upload of ")
    assert "Run a rebuild; the file is stored." in state["message"]
    allowed = numbers_in(state["latest_upload_at"]) | numbers_in(state["rebuilt_at"])
    assert numbers_in(state["message"]) <= allowed
    assert state["uploads"][0]["state"] == "failed" and state["uploads"][0]["error"] == "RuntimeError"
    assert report(client, auth)["headline"]["cars_flagged"]["count"] == flagged_before


def test_v4_a_full_rebuild_clears_the_failed_upload(client, auth, monkeypatch):
    load_fleet(client, auth)
    fail_one(client, auth, monkeypatch)
    assert client.post("/rebuild", headers=auth).status_code == 200
    assert uploads(client)[-1].rebuild_state == "done"
    state = lag(client, auth)
    assert state["message"] is None and state["failed_uploads"] == 0 and state["lagging"] is False


def test_v5_a_partial_rebuild_keeps_the_upload_and_a_settings_change_clears_it(client, auth, monkeypatch):
    load_fleet(client, auth)
    add_vehicles(client, auth, ("KB09ZZ0002,Dzire,petrol,18,km/l",))
    fail_one(client, auth, monkeypatch, odometer_text("KB09ZZ0002", days=2))
    assert lag(client, auth)["failed_uploads"] == 1
    from app.services.rebuild import rebuild

    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        first = [v for v in owner.vehicles if v.registration == "KA01AA0001"][0]
        rebuild(s, owner.id, {first.id}, None, now_ist(), "data_changed")
    assert lag(client, auth)["failed_uploads"] == 1
    response = client.put("/settings", json={"tol_abs_km": 3}, headers=auth)
    assert response.status_code == 200
    state = lag(client, auth)
    assert state["failed_uploads"] == 0 and state["message"] is None


def test_v6_duplicate_only_and_rejected_only_files_do_not_lag(client, auth):
    load_fleet(client, auth)
    duplicate = post(client, auth, "odometer", odometer_text()).json()
    assert duplicate["loaded"] == 0 and duplicate["rebuild_state"] == "none"
    rejected = post(client, auth, "odometer", ODO_HEADER + "NOCAR,2026-11-01T12:00:00,5\n").json()
    assert rejected["loaded"] == 0 and rejected["rebuild_state"] == "none"
    assert [u.rebuild_state for u in uploads(client)[-2:]] == ["none", "none"]
    state = lag(client, auth)
    assert state["lagging"] is False and state["message"] is None


def test_v7_a_pending_row_gives_the_pending_wording_and_no_figures_wording(client, auth):
    load_fleet(client, auth)
    with client.session_factory() as s:
        last = s.scalars(select(Upload).order_by(Upload.id.desc())).first()
        last.rebuild_state = "pending"
        s.commit()
    state = lag(client, auth)
    assert state["pending_uploads"] == 1 and state["lagging"] is True
    assert state["message"].startswith(f"The latest upload ({state['latest_upload_at']}) is not in this report yet.")
    assert f"Figures are as of {state['rebuilt_at']}." in state["message"]
    assert state["message"].endswith("Cars flagged 0 does not mean the fleet is clean.")
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        owner.last_rebuilt_at = None
        s.commit()
    state = lag(client, auth)
    assert state["rebuilt_at"] is None and "No figures have been built yet." in state["message"]
    assert "Figures are as of" not in state["message"]


def test_v8_another_owners_failed_upload_never_shows(client, auth, monkeypatch):
    load_fleet(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    add_vehicles(client, other, ("KB01AA0001,Dzire,petrol,18,km/l",))
    break_rebuild(monkeypatch)
    failed = post(client, other, "odometer", odometer_text("KB01AA0001")).json()
    monkeypatch.undo()
    assert failed["rebuild_state"] == "failed"
    assert lag(client, other)["failed_uploads"] == 1
    mine = lag(client, auth)
    assert mine["failed_uploads"] == 0 and mine["message"] is None and mine["uploads"] == []


def test_v9_uploaded_at_is_in_ist(client, auth):
    load_fleet(client, auth)
    last = uploads(client)[-1]
    assert abs(now_ist() - last.uploaded_at) < timedelta(minutes=1)


def test_v10_the_empty_report_carries_report_lag(client, auth):
    state = lag(client, auth)
    assert state == {
        "rebuilt_at": None,
        "pending_uploads": 0,
        "failed_uploads": 0,
        "latest_upload_at": None,
        "lagging": False,
        "message": None,
        "uploads": [],
    }


def test_v11_reading_the_report_writes_nothing(client, auth, monkeypatch):
    load_fleet(client, auth)
    fail_one(client, auth, monkeypatch)
    def counts():
        with client.session_factory() as s:
            return {t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}

    before = counts()
    with client.session_factory() as s:
        stamp = s.scalars(select(Owner)).one().last_rebuilt_at
    report(client, auth)
    report(client, auth, as_of="2026-12-10")
    assert counts() == before
    with client.session_factory() as s:
        assert s.scalars(select(Owner)).one().last_rebuilt_at == stamp
    assert lag(client, auth)["failed_uploads"] == 1


def test_v_only_the_five_newest_open_uploads_are_listed(client, auth, monkeypatch):
    load_fleet(client, auth)
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        for i in range(7):
            s.add(
                Upload(
                    owner_id=owner.id,
                    kind="odometer",
                    filename=f"f{i}.csv",
                    sha256="x",
                    uploaded_at=now_ist() + timedelta(minutes=i + 1),
                    rebuild_state="pending",
                )
            )
        s.commit()
    state = lag(client, auth)
    assert state["pending_uploads"] == 7 and len(state["uploads"]) == 5
    assert state["uploads"][0]["filename"] == "f6.csv"
