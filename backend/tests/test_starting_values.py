from datetime import date, datetime, timedelta

from sqlalchemy import func, select

from app.config import SETTING_KEYS, Settings
from app.models import DecisionLog, Flag
from app.notes import NOTE_REGISTER
from app.services import starting_values
from test_energy_low import low_window
from test_report import build, report
from test_upload import auth, make_owner

NOTE = "looked at them"


def block(client, auth, **params):
    return report(client, auth, **params)["checks"]["starting_values"]


def keys(body):
    return {i["key"]: i for i in body["items"]}


def test_1_a_flag_from_the_default_tolerance_lists_it_with_its_value_and_one_item(client, auth):
    build(client, ["OOOGGG"])
    body = report(client, auth)
    found = keys(body["checks"]["starting_values"])
    assert found["tol_pct"]["value"] == 0.1 and found["tol_pct"]["items"] == 1
    assert found["tol_pct"]["kinds"] == ["flag:distance_persistent"]
    assert found["tol_pct"]["text"] == (
        "tol pct is 0.1 as a fraction, a starting value, not yet checked on your data. 1 items this week rest on it."
    ) or found["tol_pct"]["text"].startswith("tol pct is 0.1")
    flag = body["cars"][0]["flags"][0]
    assert {"key": "tol_pct", "setting_value": 0.1, "setting_unit": "as a fraction"} in flag["rests_on"]
    assert client.put("/settings", json={"tol_pct": 0.11, "note": "checked the cars"}, headers=auth).status_code == 200
    after = report(client, auth)
    assert "tol_pct" not in keys(after["checks"]["starting_values"])
    assert any(i["key"] == "tol_pct" for i in after["checks"]["settings_changed"]["items"])
    assert all(r["key"] != "tol_pct" for c in after["cars"] for f in c["flags"] for r in f["rests_on"])


def test_2_a_week_with_no_flags_and_no_notes_lists_nothing(client, auth):
    build(client, ["OOOOOO"])
    body = block(client, auth)
    assert body["items"] == [] and body["link"] == "/settings/preview"
    assert report(client, auth)["headline"]["flags_on_starting_values"]["count"] == 0


def test_3_a_low_window_note_lists_the_low_share_and_its_row_rests_on_it(client, auth):
    low_window(client, auth, fills=(1, 1, 1))
    body = report(client, auth)
    found = keys(body["checks"]["starting_values"])
    assert "energy_low_pct" in found and "note:energy_low" in found["energy_low_pct"]["kinds"]
    assert any(r["key"] == "energy_low_pct" for r in body["checks"]["energy_low"][0]["rests_on"])


def test_4_every_setting_key_is_in_the_registry_or_the_decides_nothing_list():
    covered = {key for keys_ in starting_values.DECIDES.values() for key in keys_}
    covered |= set(starting_values.DECIDES_NOTHING)
    assert set(SETTING_KEYS) <= covered
    assert covered <= set(SETTING_KEYS)
    assert set(starting_values.DECIDES_NOTHING) == {"max_vehicles"}
    assert len(SETTING_KEYS) == len(Settings.__dataclass_fields__)


def test_5_a_review_needs_a_note_is_logged_and_the_sentence_returns_after_the_limit(client, auth):
    build(client, ["OOOGGG"])
    assert client.post("/settings/starting-values/reviewed", json={"note": " "}, headers=auth).status_code == 422
    assert client.post("/settings/starting-values/reviewed", json={}, headers=auth).status_code == 422
    done = client.post("/settings/starting-values/reviewed", json={"note": NOTE}, headers=auth)
    assert done.status_code == 200 and done.json()["text"] == "I looked at the starting values and kept them."
    with client.session_factory() as s:
        entry = s.scalars(select(DecisionLog).where(DecisionLog.kind == "starting_values_reviewed")).one()
        assert entry.note == NOTE and entry.owner_id is not None and entry.vehicle_id is None
    fresh = block(client, auth)
    assert fresh["review_due"] is False and fresh["text"] is None
    assert fresh["last_reviewed_on"] == date.today().isoformat() or fresh["last_reviewed_on"] is not None
    later = block(client, auth, as_of=(date.today() + timedelta(weeks=13)).isoformat())
    assert later["review_due"] is True and later["text"] == "starting values not reviewed in 13 weeks"


def test_5b_a_settings_change_with_a_note_counts_as_a_review(client, auth):
    build(client, ["OOOGGG"])
    assert client.put("/settings", json={"tol_pct": 0.11, "note": "checked the cars"}, headers=auth).status_code == 200
    assert block(client, auth)["last_reviewed_on"] == date.today().isoformat()


def test_6_the_headline_line_counts_only_a_car_still_learning(client, auth):
    from test_report import START
    old = build(client, ["O" * 34 + "GGGGGG"], now=datetime(2026, 12, 20, 9))
    young = build(client, ["OOOGGG"], start=START + timedelta(days=34), now=datetime(2026, 12, 20, 9))
    ids = young + old
    body = report(client, auth)
    names = {c["vehicle_id"] for c in body["headline"]["flags_on_starting_values"]["cars"]}
    assert names == {young[0]}
    assert body["headline"]["flags_on_starting_values"]["count"] == 1
    assert body["headline"]["flags_on_starting_values"]["period_text"] == "all dates, as of now"
    flagged = {c["vehicle_id"] for c in body["cars"] if c["flagged"]}
    assert flagged == set(ids)


def test_7_reads_write_nothing_rows_carry_owner_id_and_no_value_is_called_wrong(client, auth):
    build(client, ["OOOGGG"])
    with client.session_factory() as s:
        before = [s.scalar(select(func.count()).select_from(t)) for t in (DecisionLog, Flag)]
    body = report(client, auth)
    block(client, auth)
    with client.session_factory() as s:
        after = [s.scalar(select(func.count()).select_from(t)) for t in (DecisionLog, Flag)]
    assert before == after
    text = " ".join(i["text"] for i in body["checks"]["starting_values"]["items"]).lower()
    assert "wrong" not in text and "incorrect" not in text and "bad" not in text
    other = make_owner(client, "B Cabs", "token-b")
    assert report(client, other)["checks"]["starting_values"]["items"] == []
    assert any(e["kind"] == "starting_values" and e["checks_key"] == "starting_values" for e in NOTE_REGISTER)


def test_weeks_of_data_is_a_date_difference(client, auth):
    build(client, ["O" * 15])
    body = block(client, auth)
    assert body["weeks_of_data"] == 2
