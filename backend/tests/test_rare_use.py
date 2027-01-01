from dataclasses import replace
from datetime import timedelta

import pytest

from app.config import Settings, loosens
from app.engine.flagging import build_distance_flags
from app.engine.used_days import NOTHING_HELD, learning_text
from test_flagging import START, unit
from test_report import NOW, build, report
from test_summary import summary
from test_upload import auth


WEEKLY_TEXT = (
    f"9 of 28 used days. {NOTHING_HELD} At this car's rhythm (8 used days in the last 56) about 19 more weeks."
)


def rhythm(step, state="gap", excess=12.0, count=10):
    return [unit(i * step, state, excess if state == "gap" else 0.0, 100.0) for i in range(count)]


def persistent(units, settings=None):
    found = build_distance_flags(units, settings or Settings(), units[-1]["day"])
    return [e for e in found if e["kind"] == "distance_persistent" and e["tier"] == "flag"]


def pattern(step, used=10):
    return ("G" + "N" * (step - 1)) * used


def api_flags(client, auth, kind="distance_persistent"):
    response = client.get("/flags", params={"kind": kind}, headers=auth)
    assert response.status_code == 200
    return [f for f in response.json() if f["status"] != "withdrawn"]


@pytest.mark.parametrize("step", [3, 4, 7])
def test_bw1_a_car_used_every_3rd_4th_or_7th_day_is_flagged_on_its_used_days(step):
    units = rhythm(step)
    found = persistent(units)
    assert len(found) == 1
    used = {u["day"] for u in units}
    assert set(found[0]["evidence_days"]) <= used
    assert found[0]["facts"]["used_days_covered"] >= 3
    assert persistent(rhythm(step, "ok")) == []


def test_bw1_the_same_rhythms_through_the_whole_pipeline(client, auth):
    for step in (3, 4, 7):
        build(client, [pattern(step)], now=NOW + timedelta(days=60))
    flagged = {f["vehicle_id"] for f in api_flags(client, auth)}
    assert len(flagged) == 3


def test_bw2_an_ok_used_day_between_two_gap_days_breaks_the_run():
    units = [unit(0, "gap", 12.0), unit(4, "gap", 12.0), unit(8, "ok"), unit(12, "gap", 12.0), unit(16, "gap", 12.0)]
    assert persistent(units) == []


def test_bw3_gap_days_30_calendar_days_apart_do_not_link():
    far = [unit(0, "gap", 12.0), unit(30, "gap", 12.0), unit(60, "gap", 12.0)]
    assert persistent(far) == []
    near = [unit(0, "gap", 12.0), unit(10, "gap", 12.0), unit(20, "gap", 12.0)]
    assert len(persistent(near)) == 1
    assert persistent(near, replace(Settings(), used_day_cap_days=15)) == []


def test_bw4_with_episode_pause_the_cap_and_the_used_day_wording_are_not_used():
    units = rhythm(4)
    paused = replace(Settings(), episode_pause=1)
    found = persistent(units, paused)
    assert found == persistent(units, replace(paused, used_day_cap_days=7))
    assert all("used_days_covered" not in e["facts"] for e in found)


def test_bw5_a_daily_car_without_missing_days_is_flagged_as_before():
    letters = "OOGGGGOGGGOOO"
    units = [unit(i, "gap" if c == "G" else "ok", 12.0 if c == "G" else 0.0) for i, c in enumerate(letters)]
    used = Settings()
    calendar = replace(Settings(), episode_pause=1)
    key = lambda e: (e["kind"], e["tier"], e["first_as_of"], e["last_as_of"], e["unexplained_km"], e["status"])
    after = sorted(key(e) for e in build_distance_flags(units, used, units[-1]["day"]))
    before = sorted(key(e) for e in build_distance_flags(units, calendar, units[-1]["day"]))
    assert after == before and after


def test_bw6_two_used_days_are_too_few_to_judge_and_three_are_judged(client, auth):
    two, three = build(client, ["OO", "OOO"])
    cars = {c["vehicle_id"]: c for c in report(client, auth)["cars"]}
    assert cars[two]["used_days"] == 2 and cars[two]["too_few_to_judge"] is True
    assert cars[two]["too_few_text"] == "used on 2 days; too few to judge"
    assert cars[three]["used_days"] == 3 and cars[three]["too_few_to_judge"] is False
    assert cars[three]["too_few_text"] is None and cars[two]["flagged"] is False
    body = summary(client, auth, start="2026-11-01", end="2026-11-07")
    by_id = {c["vehicle_id"]: c for c in body["cars"]}
    assert by_id[two]["too_few_to_judge"] is True and "used on 2 days; too few to judge" in by_id[two]["caveat_lines"]
    assert by_id[three]["too_few_to_judge"] is False


def test_bw6_a_car_with_no_used_day_keeps_the_no_data_text_not_the_too_few_text(client, auth):
    (none,) = build(client, ["NNN"])
    car = next(c for c in report(client, auth)["cars"] if c["vehicle_id"] == none)
    assert car["used_days"] == 0 and car["too_few_to_judge"] is False and car["too_few_text"] is None


def test_bw6_the_cumulative_rule_raises_nothing_below_min_used_days():
    units = [unit(0, "gap", 12.0), unit(1, "gap", 12.0)]
    found = build_distance_flags(units, replace(Settings(), cum_min_units=1, cum_min_km=5, window_days=3), units[-1]["day"])
    assert [e for e in found if e["kind"] == "distance_cumulative"] == []


def test_bw7_nine_used_days_over_sixty_calendar_days_read_nine_of_28(client, auth):
    letters = ("G" + "N" * 6) * 9
    (car_id,) = build(client, [letters[:60]], now=NOW + timedelta(days=60))
    row = next(c for c in report(client, auth, end="2026-12-30")["cars"] if c["vehicle_id"] == car_id)
    assert row["days_of_data"] == 9
    assert row["learning_text"] == WEEKLY_TEXT
    body = summary(client, auth, start="2026-11-01", end="2026-12-30")
    line = next(c for c in body["cars"] if c["vehicle_id"] == car_id)["caveat_lines"]
    assert WEEKLY_TEXT in line


def test_bw8_no_data_days_between_used_days_are_never_ok_or_gap(client, auth):
    (car_id,) = build(client, [pattern(4, 4)], now=NOW + timedelta(days=30))
    response = client.get(f"/vehicles/{car_id}/days", headers=auth)
    states = {d["day"]: d["state"] for d in response.json()["days"]}
    silent = [day for day, state in states.items() if state == "no_data"]
    assert silent and all(states[day] not in ("ok", "gap") for day in silent)


def test_bw_the_two_new_settings_have_ranges_and_lowering_the_minimum_loosens():
    assert Settings().used_day_cap_days == 21 and Settings().min_used_days == 3
    assert loosens("min_used_days", 3, 2) is True and loosens("min_used_days", 3, 4) is False
    assert loosens("used_day_cap_days", 21, 30) is False and loosens("used_day_cap_days", 21, 10) is False


def test_bw_the_settings_route_refuses_values_out_of_range(client, auth):
    for key, bad in (("used_day_cap_days", 5), ("used_day_cap_days", 91), ("min_used_days", 0), ("min_used_days", 15)):
        response = client.put("/settings", json={key: bad}, headers=auth)
        assert response.status_code == 422 and key in response.text


def test_cd1_a_car_read_every_seventh_day_for_nine_readings_gets_the_weeks_to_go(client, auth):
    letters = ("G" + "N" * 6) * 9
    (car_id,) = build(client, [letters[:60]], now=NOW + timedelta(days=60))
    row = next(c for c in report(client, auth, end="2026-12-30")["cars"] if c["vehicle_id"] == car_id)
    assert row["learning_text"] == WEEKLY_TEXT and "about 19 more weeks" in row["learning_text"]


def test_cd2_a_daily_car_with_nine_days_gets_no_estimate(client, auth):
    (car_id,) = build(client, ["O" * 9])
    row = next(c for c in report(client, auth)["cars"] if c["vehicle_id"] == car_id)
    assert row["learning_text"] == f"9 of 28 used days. {NOTHING_HELD}" and "more weeks" not in row["learning_text"]


def test_cd3_a_daily_car_with_fifty_of_the_last_fifty_six_days_used_gets_no_estimate():
    assert "more weeks" not in learning_text(20, 28, 50, 56)
    assert "more weeks" not in learning_text(20, 28, 42, 56)
    assert "more weeks" in learning_text(20, 28, 41, 56)


def test_cd4_fewer_than_two_used_days_in_the_window_gives_no_estimate_and_no_division_by_zero():
    for recent in (0, 1):
        assert learning_text(1, 28, recent, 56) == f"1 of 28 used days. {NOTHING_HELD}"
    assert learning_text(1, 28, 2, 56).endswith("about 108 more weeks.")
    assert learning_text(1, 28, 0, 0) == f"1 of 28 used days. {NOTHING_HELD}"
    assert learning_text(1, 28) == f"1 of 28 used days. {NOTHING_HELD}"


def test_cd5_learning_changes_no_flag_hold_or_proposal(client, auth):
    (car_id,) = build(client, ["OGGGGGGGGG"], now=NOW + timedelta(days=5))

    def picture():
        flags = client.get("/flags", headers=auth).json()
        ratio = client.get(f"/vehicles/{car_id}/steady-ratio", headers=auth).json()
        held = client.get(f"/vehicles/{car_id}/days", headers=auth).json()["held_events"]
        return [(f["kind"], f["status"], f["first_as_of"], f["last_as_of"], f["tier"]) for f in flags], ratio, held

    before = picture()
    assert before[0]
    for learning in (7, 180):
        assert client.put("/settings", json={"learning_days": learning}, headers=auth).status_code == 200
        assert client.post("/rebuild", headers=auth).status_code == 200
        assert picture() == before


def test_cd6_a_learned_car_has_no_learning_text(client, auth):
    (car_id,) = build(client, ["O" * 40])
    row = next(c for c in report(client, auth)["cars"] if c["vehicle_id"] == car_id)
    assert row["learning"] is False and row["learning_text"] is None


def test_cd7_the_summary_caveat_and_the_csv_caveat_equal_the_report_text(client, auth):
    import csv
    import io

    letters = ("G" + "N" * 6) * 9
    (car_id,) = build(client, [letters[:60]], now=NOW + timedelta(days=60))
    body = summary(client, auth, start="2026-11-01", end="2026-12-30")
    lines = next(c for c in body["cars"] if c["vehicle_id"] == car_id)["caveat_lines"]
    assert WEEKLY_TEXT in lines
    response = client.get("/fleet/summary.csv", params={"start": "2026-11-01", "end": "2026-12-30"}, headers=auth)
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    car_row = next(r for r in rows if r["row_kind"] == "car")
    assert WEEKLY_TEXT in car_row["caveats"].split(" | ")


def test_cd8_learning_rhythm_days_has_a_range(client, auth):
    for bad in (13, 181):
        assert client.put("/settings", json={"learning_rhythm_days": bad}, headers=auth).status_code == 422
    for good in (14, 56, 180):
        assert client.put("/settings", json={"learning_rhythm_days": good}, headers=auth).status_code == 200
    assert loosens("learning_rhythm_days", 56, 180) is False
