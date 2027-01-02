from datetime import datetime, timedelta

from sqlalchemy import func, select

from app.config import Settings
from app.models import (
    DecisionLog,
    EnergyWindow,
    Flag,
    Owner,
    OwnReference,
    ReferenceProposal,
    Vehicle,
    VehicleEvent,
)
from app.services.decisions import decision_text
from app.services.rebuild import rebuild
from app.timeutil import now_ist
from test_energy import add_event
from test_report import build, report
from test_upload import auth, make_owner

DAYS = "O" * 16
NOTE = "checked the records"


def fills(quantities, start_qty=30, model=10.0, extra=None):
    def setup(session, owner, vehicle):
        vehicle.baseline_efficiency = model
        add_event(session, owner, vehicle, datetime(2026, 11, 1, 13), start_qty, odo=1100)
        for i, qty in enumerate(quantities):
            add_event(session, owner, vehicle, datetime(2026, 11, 3 + 2 * i, 13), qty, odo=1300 + 200 * i)
        if extra is not None:
            extra(session, owner, vehicle)

    return setup


def car_with(client, quantities, **kwargs):
    settings = kwargs.pop("settings", None)
    return build(client, [(DAYS, fills(quantities, **kwargs))], settings=settings)[0]


def windows(client, car_id):
    with client.session_factory() as s:
        rows = s.scalars(
            select(EnergyWindow)
            .where(EnergyWindow.vehicle_id == car_id, EnergyWindow.closed_at.is_not(None))
            .order_by(EnergyWindow.opened_at)
        )
        return [(w.state, w.gap_qty, w.efficiency_source, w.expected_qty) for w in rows]


def view(client, auth, car_id):
    response = client.get(f"/vehicles/{car_id}/reference", headers=auth)
    assert response.status_code == 200
    return response.json()


def confirm(client, auth, car_id, efficiency=None, note=NOTE):
    if efficiency is None:
        efficiency = view(client, auth, car_id)["proposal"]["efficiency"]
    return client.post(
        f"/vehicles/{car_id}/reference/confirm", json={"efficiency": efficiency, "note": note}, headers=auth
    )


def set_set_at(client, car_id, when):
    with client.session_factory() as s:
        row = s.scalars(select(OwnReference).where(OwnReference.vehicle_id == car_id)).one()
        row.set_at = when
        s.commit()


def rebuild_now(client, car_id, when=None):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).first()
        rebuild(s, owner.id, {car_id}, None, when or now_ist(), "data_changed")
        s.commit()


def counts(client, table):
    with client.session_factory() as s:
        return s.scalar(select(func.count()).select_from(table))


def test_1_four_low_windows_offer_a_reference_with_the_leak_warning_and_no_flag(client, auth):
    car_id = car_with(client, [14, 14, 14, 14])
    assert [w[0] for w in windows(client, car_id)] == ["low"] * 4
    body = view(client, auth, car_id)
    proposal = body["proposal"]
    assert body["state"] == "offered" and proposal["state"] == "offered"
    assert abs(proposal["efficiency"] - 14.29) < 0.01 and abs(proposal["headroom_qty"] - 3.0) < 0.01
    assert proposal["model_efficiency"] == 10 and proposal["windows_used"] == 4
    assert "real leak would read as normal" in proposal["text"]
    assert "Nothing is applied until you confirm with a note" in proposal["text"]
    assert "30.0 percent less" in proposal["text"]
    with client.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Flag)) == 0
    low = report(client, auth)["checks"]["energy_low"][0]
    assert low["proposal"]["efficiency"] == proposal["efficiency"]


def test_2_a_leak_on_top_of_the_low_windows_reads_ok_before_confirming(client, auth):
    car_id = car_with(client, [14, 14, 14, 14, 18.2])
    states = windows(client, car_id)
    assert states[4][0] == "ok" and states[4][3] == 20.0


def add_fifth(client, car_id, qty=18.2):
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).first()
        vehicle = s.get(Vehicle, car_id)
        add_event(s, owner, vehicle, datetime(2026, 11, 11, 13), qty, odo=2100)
        s.commit()
    rebuild_now(client, car_id)


def test_3_confirming_needs_a_note_logs_the_change_and_the_same_window_now_reads_a_gap(client, auth):
    car_id = car_with(client, [14, 14, 14, 14])
    figure = view(client, auth, car_id)["proposal"]["efficiency"]
    blank = client.post(f"/vehicles/{car_id}/reference/confirm", json={"efficiency": figure, "note": "  "}, headers=auth)
    assert blank.status_code == 422 and blank.json()["detail"]["nothing_changed"] is True
    assert counts(client, OwnReference) == 0
    done = confirm(client, auth, car_id, figure)
    assert done.status_code == 200 and done.json()["state"] == "confirmed"
    add_fifth(client, car_id)
    states = windows(client, car_id)
    assert [w[0] for w in states[:4]] == ["ok"] * 4
    assert states[4][0] == "gap" and states[4][3] == 14.0
    assert abs(states[4][1] - 4.2) < 0.01
    assert states[4][2] == "own"
    with client.session_factory() as s:
        entry = s.scalars(select(DecisionLog).where(DecisionLog.kind == "reference_confirmed")).one()
        assert entry.note == NOTE and entry.leaves_evidence_out is True
        assert entry.effect["before_efficiency"] == 10 and entry.effect["before_source"] == "model figure"
        assert entry.effect["windows_before"] == {"low": 4}
        assert entry.effect["windows_after"] == {"ok": 4}
        row = s.scalars(select(OwnReference)).one()
        assert row.owner_id == entry.owner_id and row.note == NOTE and row.model_efficiency_at_set == 10
    with client.session_factory() as s:
        text = decision_text(s.scalars(select(DecisionLog).where(DecisionLog.kind == "reference_confirmed")).one())
    assert text.startswith("Confirmed 14.3 km per litre as the car's own reference instead of the model figure of 10.0 km per litre;")
    assert "before low 4, after ok 4" in text and text.endswith(f"Note: {NOTE}")


def test_3b_the_reference_applies_before_the_own_history_exists(client, auth):
    car_id = car_with(client, [14, 14, 14, 14])
    assert client.put("/settings", json={"own_history_windows": 9}, headers=auth).status_code == 200
    assert confirm(client, auth, car_id).status_code == 200
    states = windows(client, car_id)
    assert [w[0] for w in states] == ["ok"] * 4
    assert {w[2] for w in states} == {"confirmed_reference"}


def test_4_a_figure_that_differs_from_the_offer_is_refused_and_nothing_changes(client, auth):
    car_id = car_with(client, [14, 14, 14, 14])
    before = windows(client, car_id)
    refused = confirm(client, auth, car_id, 15.0)
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["nothing_changed"] is True and "moved" in detail["sentence"]
    assert counts(client, OwnReference) == 0 and counts(client, DecisionLog) == 0
    assert windows(client, car_id) == before


def test_4b_no_offer_means_a_refusal(client, auth):
    car_id = car_with(client, [14, 14, 14])
    assert view(client, auth, car_id)["state"] == "none"
    assert confirm(client, auth, car_id, 14.2857).status_code == 409
    assert counts(client, OwnReference) == 0


def test_5_a_held_fill_inside_the_windows_withholds_the_offer(client, auth):
    def held(session, owner, vehicle):
        vehicle.capacity_qty = 40
        add_event(session, owner, vehicle, datetime(2026, 11, 6, 13), 90, full=False)

    car_id = car_with(client, [14, 14, 14, 14, 14], extra=held)
    body = view(client, auth, car_id)
    assert body["state"] == "withheld" and body["proposal"]["reason"] == "fills_held"
    assert confirm(client, auth, car_id, body["proposal"]["efficiency"]).status_code == 409
    assert counts(client, OwnReference) == 0


def test_6_three_low_windows_offer_nothing_and_the_last_run_counts(client, auth):
    car_id = car_with(client, [14, 14, 14])
    assert view(client, auth, car_id)["state"] == "none"
    assert counts(client, ReferenceProposal) == 0
    other = car_with(client, [14, 20, 14, 14, 14], settings=Settings(low_proposal_windows=3))
    body = view(client, auth, other)
    assert body["state"] == "offered" and body["proposal"]["windows_used"] == 3
    with client.session_factory() as s:
        row = s.scalars(select(ReferenceProposal).where(ReferenceProposal.vehicle_id == other)).one()
        assert len(row.window_ids) == 3


def test_6b_a_later_window_that_is_not_low_deletes_the_offer(client, auth):
    car_id = car_with(client, [14, 14, 14, 14])
    assert view(client, auth, car_id)["state"] == "offered"
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).first()
        vehicle = s.get(Vehicle, car_id)
        add_event(s, owner, vehicle, datetime(2026, 11, 11, 13), 20, odo=2100)
        s.commit()
    rebuild_now(client, car_id)
    assert view(client, auth, car_id)["state"] == "none"


def test_7_removing_needs_a_note_logs_and_brings_the_model_figure_back(client, auth):
    car_id = car_with(client, [14, 14, 14, 14])
    before = windows(client, car_id)
    confirm(client, auth, car_id)
    bare = client.request("DELETE", f"/vehicles/{car_id}/reference", json={"note": ""}, headers=auth)
    assert bare.status_code == 422 and counts(client, OwnReference) == 1
    gone = client.request("DELETE", f"/vehicles/{car_id}/reference", json={"note": "fills were missing"}, headers=auth)
    assert gone.status_code == 200 and gone.json()["state"] == "offered"
    assert windows(client, car_id) == before
    with client.session_factory() as s:
        kinds = [e.kind for e in s.scalars(select(DecisionLog).order_by(DecisionLog.id))]
        assert kinds == ["reference_confirmed", "reference_removed"]
        removed = s.scalars(select(DecisionLog).where(DecisionLog.kind == "reference_removed")).one()
        assert removed.reverses_id is not None
    again = client.request("DELETE", f"/vehicles/{car_id}/reference", json={"note": "again"}, headers=auth)
    assert again.status_code == 404 and again.json()["detail"]["nothing_changed"] is True


def test_8_a_due_review_waits_an_overdue_one_lapses_and_a_lapsed_one_cannot_be_reviewed(client, auth):
    car_id = car_with(client, [14, 14, 14, 14])
    confirm(client, auth, car_id)
    assert view(client, auth, car_id)["state"] == "confirmed"
    set_set_at(client, car_id, now_ist() - timedelta(days=65))
    body = view(client, auth, car_id)
    assert body["state"] == "due"
    waiting = report(client, auth)["headline"]["waiting_for_you"]["items"]
    assert {"kind": "reference_review", "count": 1} in waiting
    assert report(client, auth)["checks"]["own_references"][0]["state"] == "due"
    blank = client.post(f"/vehicles/{car_id}/reference/review", json={"note": ""}, headers=auth)
    assert blank.status_code == 422
    done = client.post(f"/vehicles/{car_id}/reference/review", json={"note": "still right"}, headers=auth)
    assert done.status_code == 200 and done.json()["state"] == "confirmed"
    assert client.post(f"/vehicles/{car_id}/reference/review", json={"note": "again"}, headers=auth).status_code == 409
    entries_before = counts(client, DecisionLog)
    set_set_at(client, car_id, now_ist() - timedelta(days=100))
    with client.session_factory() as s:
        row = s.scalars(select(OwnReference)).one()
        row.reviewed_at = None
        s.commit()
    rebuild_now(client, car_id)
    body = view(client, auth, car_id)
    assert body["state"] == "lapsed" and body["reference"]["lapse_reason"] == "review_overdue"
    assert [w[0] for w in windows(client, car_id)] == ["low"] * 4
    assert counts(client, DecisionLog) == entries_before
    lapsed = client.post(f"/vehicles/{car_id}/reference/review", json={"note": "late"}, headers=auth)
    assert lapsed.status_code == 409 and lapsed.json()["detail"]["nothing_changed"] is True
    waiting = report(client, auth)["headline"]["waiting_for_you"]["items"]
    assert {"kind": "reference_review", "count": 1} in waiting
    fresh = confirm(client, auth, car_id)
    assert fresh.status_code == 200 and fresh.json()["state"] == "confirmed"
    assert [w[0] for w in windows(client, car_id)] == ["ok"] * 4


def test_9_a_type_change_after_the_reference_lapses_it_as_car_changed(client, auth):
    car_id = car_with(client, [14, 14, 14, 14])
    confirm(client, auth, car_id)
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).first()
        s.add(
            VehicleEvent(
                owner_id=owner.id,
                vehicle_id=car_id,
                kind="energy_type_change",
                effective_at=now_ist() + timedelta(days=1),
                new_energy_type="cng",
                new_baseline_efficiency=12,
                new_efficiency_unit="km/kg",
            )
        )
        s.commit()
    rebuild_now(client, car_id, now_ist() + timedelta(days=2))
    body = view(client, auth, car_id)
    assert body["state"] == "lapsed" and body["reference"]["lapse_reason"] == "car_changed"
    assert "type changed" in body["text"]


def test_9b_a_type_correction_after_the_reference_lapses_it(client, auth):
    car_id = car_with(client, [14, 14, 14, 14])
    confirm(client, auth, car_id)
    with client.session_factory() as s:
        owner = s.scalars(select(Owner)).first()
        s.add(
            DecisionLog(
                owner_id=owner.id,
                vehicle_id=car_id,
                kind="car_type_corrected",
                item_kind="car_type",
                item_id=car_id,
                choice="corrected",
                effect={},
                leaves_evidence_out=False,
                decided_at=now_ist() + timedelta(minutes=5),
            )
        )
        s.commit()
    rebuild_now(client, car_id, now_ist() + timedelta(minutes=10))
    assert view(client, auth, car_id)["reference"]["lapse_reason"] == "car_changed"


def test_10_units_are_never_mixed_each_car_has_its_own_row(client, auth):
    def kwh(session, owner, vehicle):
        vehicle.energy_type = "ev"
        vehicle.efficiency_unit = "km/kWh"
        vehicle.baseline_efficiency = 6
        for i, qty in enumerate([10, 20, 20, 20, 20]):
            add_event(
                session, owner, vehicle, datetime(2026, 11, 1 + 2 * i, 13), qty,
                odo=1100 + 200 * i, etype="ev", unit="kWh",
            )

    ids = build(client, [(DAYS, fills([14, 14, 14, 14])), (DAYS, kwh)])
    litre, electric = view(client, auth, ids[0]), view(client, auth, ids[1])
    assert litre["state"] == "offered" and litre["proposal"]["energy_unit"] == "litre"
    assert electric["state"] == "offered" and electric["proposal"]["energy_unit"] == "kWh"
    assert electric["proposal"]["efficiency_unit"] == "km/kWh"
    assert electric["proposal"]["efficiency"] > 6
    assert confirm(client, auth, ids[1]).status_code == 200
    assert view(client, auth, ids[0])["state"] == "offered"


def test_11_the_setting_has_a_range_and_a_raise_needs_no_note(client, auth):
    for bad in (2, 13):
        assert client.put("/settings", json={"low_proposal_windows": bad}, headers=auth).status_code == 422
    for good in (3, 12, 5):
        assert client.put("/settings", json={"low_proposal_windows": good}, headers=auth).status_code == 200
    from app.config import loosens

    assert loosens("low_proposal_windows", 4, 12) is False


def test_12_rows_carry_owner_id_another_owner_gets_404_and_reads_write_nothing(client, auth):
    car_id = car_with(client, [14, 14, 14, 14])
    confirm(client, auth, car_id)
    other = make_owner(client, "B Cabs", "token-b")
    theirs = {"Authorization": "Bearer token-b"}
    assert client.get(f"/vehicles/{car_id}/reference", headers=theirs).status_code == 404
    assert client.request("DELETE", f"/vehicles/{car_id}/reference", json={"note": "x"}, headers=theirs).status_code == 404
    assert confirm(client, theirs, car_id, 14.2857).status_code == 404
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (OwnReference, ReferenceProposal, DecisionLog)]
        assert all(r.owner_id is not None for r in s.scalars(select(OwnReference)))
    view(client, auth, car_id)
    report(client, auth)
    with client.session_factory() as s:
        after = [s.scalar(select(func.count()).select_from(t)) for t in (OwnReference, ReferenceProposal, DecisionLog)]
    assert before == after
    assert other is not None


def test_the_proposal_text_uses_only_its_own_figures(client, auth):
    car_id = car_with(client, [14, 14, 14, 14])
    text = view(client, auth, car_id)["proposal"]["text"]
    for figure in ("14.3", "10.0", "3.00", "30.0"):
        assert figure in text


def test_a_km_estimate_uses_the_confirmed_reference_and_says_so():
    from types import SimpleNamespace

    from app.engine.money import efficiency_for

    vehicle = SimpleNamespace(baseline_efficiency=10, efficiency_unit="km/l")
    reference = SimpleNamespace(efficiency=14.2857, efficiency_unit="km/l")
    found = efficiency_for(vehicle, None, Settings(), reference)
    assert found == {"value": 14.2857, "unit": "km/l", "source": "confirmed_reference"}
    assert efficiency_for(vehicle, None, Settings())["source"] == "model"
    check = SimpleNamespace(own_efficiency=13.0, windows_used=3)
    assert efficiency_for(vehicle, check, Settings(), reference)["source"] == "own"


def test_the_engine_ignores_an_inactive_reference():
    from types import SimpleNamespace

    from app.engine.energy import reference_active
    from app.engine.eras import Era

    era = Era(datetime(2026, 11, 5), "petrol", 10, "km/l")
    fresh = SimpleNamespace(efficiency_unit="km/l", set_at=datetime(2026, 11, 6), lapsed_at=None)
    assert reference_active(fresh, era) is True
    assert reference_active(SimpleNamespace(**{**vars(fresh), "lapsed_at": datetime(2026, 11, 7)}), era) is False
    assert reference_active(SimpleNamespace(**{**vars(fresh), "efficiency_unit": "km/kg"}), era) is False
    assert reference_active(SimpleNamespace(**{**vars(fresh), "set_at": datetime(2026, 11, 4)}), era) is False
    assert reference_active(None, era) is False
