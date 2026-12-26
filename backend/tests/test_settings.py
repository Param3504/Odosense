from datetime import datetime

from sqlalchemy import select

from app.config import SETTING_RANGES, Settings
from app.models import (
    DailyReconciliation,
    DayRevision,
    EnergyEvent,
    EnergyWindow,
    Flag,
    FleetNotice,
    OdometerReading,
    Owner,
    OwnerSetting,
    TripSource,
    Vehicle,
)
from app.services.rebuild import rebuild
from test_flagging import add_pattern
from test_upload import auth, make_owner

DUMPED = (Flag, FleetNotice, DailyReconciliation, DayRevision, OwnerSetting, EnergyWindow)


def seed(client, letters, owner_name="A Cabs", registration="KA01AA0001"):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner).where(Owner.name == owner_name)).one()
        s.add(TripSource(owner_id=owner.id, name="platform", coverage="all_movement"))
        car = Vehicle(owner_id=owner.id, registration=registration, model="Dzire", energy_type="petrol",
                      baseline_efficiency=18, efficiency_unit="km/l")
        s.add(car)
        s.flush()
        add_pattern(s, owner, car, letters)
        s.commit()
        rebuild(s, owner.id, {car.id}, None, datetime(2026, 12, 1, 9), "data_changed")
        s.commit()
        return owner.id, car.id


def dump(client):
    with client.session_factory() as s:
        result = {}
        for model in DUMPED:
            columns = [c.name for c in model.__table__.columns]
            rows = s.execute(select(model)).scalars().all()
            result[model.__tablename__] = sorted(
                (tuple(repr(getattr(r, c)) for c in columns) for r in rows)
            )
        return result


def test_get_settings_lists_every_key(client, auth):
    items = {i["key"]: i for i in client.get("/settings", headers=auth).json()}
    assert set(items) == set(Settings.__dataclass_fields__)
    item = items["persistence_days"]
    assert item["value"] == 3 and item["default"] == 3 and item["overridden"] is False
    assert (item["min"], item["max"], item["integer"]) == (2, 14, True)
    assert items["max_vehicles"]["read_only"] is True and items["tol_pct"]["read_only"] is False
    assert all(k in SETTING_RANGES for k in items if k != "max_vehicles")
    assert client.get("/settings").status_code == 401


def test_invalid_changes_are_rejected_with_the_range_and_change_nothing(client, auth):
    response = client.put("/settings", json={"persistence_days": 30}, headers=auth)
    assert response.status_code == 422
    error = response.json()["errors"][0]
    assert error["key"] == "persistence_days" and "2 to 14" in error["message"]
    assert (error["min"], error["max"], error["got"]) == (2, 14, 30)
    cross = client.put("/settings", json={"persistence_days": 8}, headers=auth)
    assert cross.status_code == 422 and "window_days" in cross.json()["errors"][0]["message"]
    window = client.put("/settings", json={"window_days": 3}, headers=auth)
    assert window.status_code == 422
    assert "from 0.02 to 0.3" in client.put("/settings", json={"tol_pct": 0.9}, headers=auth).json()["errors"][0]["message"]
    assert client.put("/settings", json={"persistence_days": 2.5}, headers=auth).status_code == 422
    assert client.put("/settings", json={"nonsense": 1}, headers=auth).status_code == 422
    assert client.put("/settings", json={"max_vehicles": 20}, headers=auth).status_code == 422
    assert client.put("/settings", json={"tol_pct": "x"}, headers=auth).status_code == 422
    many = client.put(
        "/settings", json={"persistence_days": 30, "tol_pct": 0.9, "nonsense": 1}, headers=auth
    )
    assert {e["key"] for e in many.json()["errors"]} == {"persistence_days", "tol_pct", "nonsense"}
    assert client.post("/settings/preview", json={"persistence_days": 30}, headers=auth).status_code == 422
    with client.session_factory() as s:
        assert s.scalars(select(OwnerSetting)).all() == []


def test_preview_changes_nothing_and_put_gives_the_same_counts(client, auth):
    seed(client, "GGOGG")
    assert client.get("/flags", headers=auth).json() == []
    before = dump(client)
    preview = client.post("/settings/preview", json={"persistence_days": 2}, headers=auth)
    assert preview.status_code == 200
    summary = preview.json()
    assert summary["flags_added"] == 1 and summary["flags_withdrawn"] == 0
    assert summary["added"][0]["kind"] == "distance_persistent"
    assert summary["added"][0]["registration"] == "KA01AA0001"
    assert dump(client) == before
    applied = client.put("/settings", json={"persistence_days": 2}, headers=auth).json()
    for key in ("flags_added", "flags_withdrawn", "flags_changed", "notices_added", "notices_removed", "days_changed"):
        assert applied[key] == summary[key]
    assert applied["added"] == summary["added"]
    flags = client.get("/flags", headers=auth).json()
    assert len(flags) == 1 and flags[0]["kind"] == "distance_persistent"
    shown = {i["key"]: i for i in applied["settings"]}["persistence_days"]
    assert shown["value"] == 2 and shown["overridden"] is True


def test_raising_the_setting_back_withdraws_with_a_note(client, auth):
    seed(client, "GGOGG")
    client.put("/settings", json={"persistence_days": 2}, headers=auth)
    summary = client.put("/settings", json={"persistence_days": 3, "note": "too many flags"}, headers=auth).json()
    assert summary["flags_withdrawn"] == 1 and summary["withdrawn"][0]["reason"] == "settings_changed"
    flags = client.get("/flags", headers=auth).json()
    assert len(flags) == 1 and flags[0]["status"] == "withdrawn"
    assert flags[0]["withdrawn_reason"] == "settings_changed"
    assert flags[0]["withdrawn_note"] == "persistence_days: too many flags"


def test_loosening_the_tolerance_revises_days_and_withdraws_flags(client, auth):
    seed(client, "GGGGG")
    assert len(client.get("/flags", params={"kind": "distance_persistent"}, headers=auth).json()) == 1
    preview = client.post("/settings/preview", json={"tol_pct": 0.2}, headers=auth).json()
    assert preview["days_changed"] == 5 and preview["flags_withdrawn"] >= 1
    client.put("/settings", json={"tol_pct": 0.2, "note": "checked"}, headers=auth)
    with client.session_factory() as s:
        revisions = s.scalars(select(DayRevision)).all()
        assert len(revisions) == 5 and {r.reason for r in revisions} == {"settings_changed"}
        days = s.scalars(select(DailyReconciliation).where(DailyReconciliation.state == "ok")).all()
        assert days and all(d.revision_count == 1 for d in days)


def test_null_clears_an_override(client, auth):
    seed(client, "GGG")
    client.put("/settings", json={"persistence_days": 2, "tol_pct": 0.15, "note": "checked"}, headers=auth)
    client.put("/settings", json={"persistence_days": None, "note": "back to the default"}, headers=auth)
    items = {i["key"]: i for i in client.get("/settings", headers=auth).json()}
    assert items["persistence_days"]["overridden"] is False and items["persistence_days"]["value"] == 3
    assert items["tol_pct"]["overridden"] is True and items["tol_pct"]["value"] == 0.15


def test_warning_when_persistence_exceeds_the_longest_run(client, auth):
    seed(client, "GGG")
    summary = client.post("/settings/preview", json={"persistence_days": 5}, headers=auth).json()
    assert any("persistence_days" in w for w in summary["warnings"])
    assert client.post("/settings/preview", json={"persistence_days": 2}, headers=auth).json()["warnings"] == []


def test_warning_when_every_open_flag_would_clear(client, auth):
    seed(client, "GGG")
    summary = client.post("/settings/preview", json={"tol_pct": 0.3, "tol_abs_km": 50}, headers=auth).json()
    assert any("clear every open flag" in w for w in summary["warnings"])


def test_ev_wall_loss_changes_expected_energy(client, auth):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).one()
        car = Vehicle(owner_id=owner.id, registration="KA01EV0001", model="Tigor", energy_type="ev",
                      baseline_efficiency=6, efficiency_unit="km/kWh")
        s.add(car)
        s.flush()
        for day, km in ((1, 1000), (3, 1200)):
            s.add(OdometerReading(owner_id=owner.id, vehicle_id=car.id,
                                  recorded_at=datetime(2026, 11, day, 12), reading_km=km))
            s.add(EnergyEvent(owner_id=owner.id, vehicle_id=car.id, occurred_at=datetime(2026, 11, day, 12),
                              event_type="charge", energy_type="ev", is_full=True, quantity=30,
                              unit="kWh", odometer_km=km, source="manual"))
        s.commit()
        rebuild(s, owner.id, {car.id}, None, datetime(2026, 12, 1, 9), "data_changed")
        s.commit()

    def expected():
        with client.session_factory() as s:
            return s.scalars(select(EnergyWindow).where(EnergyWindow.closed_at.is_not(None))).one().expected_qty

    assert round(expected(), 2) == round(200 / 6 * 1.12, 2)
    assert client.put("/settings", json={"ev_wall_loss": 0.2, "note": "checked"}, headers=auth).status_code == 200
    assert round(expected(), 2) == round(200 / 6 * 1.2, 2)


def test_owner_isolation(client, auth):
    other = make_owner(client, "B Cabs", "token-b")
    seed(client, "GGOGG")
    seed(client, "GGOGG", owner_name="B Cabs", registration="KA02BB0001")
    with client.session_factory() as s:
        other_id = s.scalars(select(Owner.id).where(Owner.name == "B Cabs")).one()
        vehicle_b = s.scalars(select(Vehicle.id).where(Vehicle.owner_id == other_id)).one()

    def dump_b():
        with client.session_factory() as s:
            flags = s.scalars(select(Flag).where(Flag.owner_id == other_id)).all()
            days = s.scalars(select(DailyReconciliation).where(DailyReconciliation.vehicle_id == vehicle_b)).all()
            return [(f.id, f.status) for f in flags], [(d.day, d.state) for d in days]

    before = dump_b()
    client.post("/settings/preview", json={"persistence_days": 2}, headers=auth)
    client.put("/settings", json={"persistence_days": 2}, headers=auth)
    assert dump_b() == before
    items = {i["key"]: i for i in client.get("/settings", headers=other).json()}
    assert items["persistence_days"]["overridden"] is False
    assert client.get("/flags", headers=other).json() == []
    assert len(client.get("/flags", headers=auth).json()) == 1


def test_l8_new_short_window_and_level_settings_have_ranges_and_messages(client, auth):
    cases = {
        "round_kwh": (6, "round_kwh must be a number from 0 to 5, got 6"),
        "ev_level_tol": (0, "ev_level_tol must be a number from 1 to 30, got 0"),
        "window_max_round_share": (0, "window_max_round_share must be a number from 0.01 to 1, got 0"),
        "window_min_km": (201, "window_min_km must be a number from 0 to 200, got 201"),
        "round_litre": (1.5, "round_litre must be a number from 0 to 1, got 1.5"),
        "round_kg": (-0.1, "round_kg must be a number from 0 to 1, got -0.1"),
    }
    for key, (value, message) in cases.items():
        response = client.put("/settings", json={key: value, "note": "checked"}, headers=auth)
        assert response.status_code == 422, key
        assert response.json()["errors"][0]["message"] == message
    ok = client.put(
        "/settings",
        json={"round_kwh": 5, "ev_level_tol": 30, "window_max_round_share": 1.0, "window_min_km": 0, "round_litre": 0, "note": "checked"},
        headers=auth,
    )
    assert ok.status_code == 200
    items = {i["key"]: i for i in client.get("/settings", headers=auth).json()}
    assert items["window_min_km"]["value"] == 0 and items["window_min_km"]["default"] == 20
    assert items["window_max_round_share"]["default"] == 0.05
    assert (items["round_litre"]["default"], items["round_kg"]["default"], items["round_kwh"]["default"]) == (0.01, 0.1, 1.0)
    assert items["ev_level_tol"]["default"] == 5
