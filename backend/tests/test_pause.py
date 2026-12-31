from dataclasses import replace
from datetime import timedelta

from app.config import Settings
from app.engine.explain import flag_text
from app.engine.flagging import build_distance_flags
from test_flagging import START, numbers, unit
from test_report import NOW, build, report
from test_upload import auth

PAUSED = replace(Settings(), episode_pause=1)
CALENDAR = replace(Settings(), episode_pause=0)
FROM_FIRST_DAY = replace(PAUSED, cum_min_units=1, cum_min_km=5)
ONE_DAY = replace(PAUSED, window_days=1, cum_min_units=1, cum_min_km=5, min_used_days=1)


def line(pattern, excess=8.0, odo=100.0):
    units = []
    for i, c in enumerate(pattern):
        if c == "G":
            units.append(unit(i, "gap", excess, odo))
        elif c == "O":
            units.append(unit(i, "ok", 0.0, odo))
        elif c == "H":
            units.append(unit(i, "gap", excess, odo, held=True))
        elif c == "N":
            units.append(unit(i, "no_data", 0.0, 0.0, counting=False))
        elif c == "S":
            settling = unit(i, "gap", excess, odo)
            settling["settling"] = True
            units.append(settling)
    return units


def cumulative(units, settings, shadow=False):
    latest = units[-1]["day"]
    return [
        e
        for e in build_distance_flags(units, settings, latest, shadow=shadow)
        if e["kind"] == "distance_cumulative"
    ]


def test_a_hold_between_two_runs_is_one_episode_with_the_pause_and_with_used_days():
    units = line("G" * 10 + "H" * 3 + "G" * 17)
    paused = cumulative(units, PAUSED)
    assert len(paused) == 1
    assert paused[0]["first_as_of"] == START + timedelta(days=5)
    assert paused[0]["last_as_of"] == START + timedelta(days=29)
    assert len(cumulative(units, CALENDAR)) == 1


def test_the_window_stays_full_across_the_hold():
    units = line("G" * 10 + "H" * 3 + "G")
    paused = cumulative(units, PAUSED)
    assert len(paused) == 1 and paused[0]["last_as_of"] == START + timedelta(days=13)
    calendar = cumulative(units, CALENDAR)
    assert len(calendar) == 1 and calendar[0]["last_as_of"] == START + timedelta(days=13)


def test_judged_days_are_counted_and_promotion_happens_on_the_21st_judged_day():
    units = line("G" * 10 + "H" * 3 + "G" * 17)
    episode = cumulative(units, FROM_FIRST_DAY)[0]
    facts = episode["facts"]
    assert facts["watch_days"] == 27 and facts["paused_days"] == 3 and facts["calendar_days"] == 30
    assert facts["running_km"] == facts["unexplained_km"]
    assert episode["tier"] == "flag" and episode["promotion_reason"] == "persisted"
    assert episode["promoted_on"] == START + timedelta(days=23)
    assert facts["promotion_days"] == 21
    earlier = cumulative(line("G" * 10 + "H" * 3 + "G" * 10), FROM_FIRST_DAY)[0]
    assert earlier["tier"] == "watch" and earlier["promoted_on"] is None


def test_closing_needs_clean_days_and_pauses_of_no_data_or_settling_do_not_close():
    assert len(cumulative(line("G" + "OOO" + "G"), ONE_DAY)) == 2
    assert len(cumulative(line("G" + "OO" + "G"), ONE_DAY)) == 1
    assert len(cumulative(line("G" + "NNN" + "G"), ONE_DAY)) == 1
    assert len(cumulative(line("G" + "SSS" + "G"), ONE_DAY)) == 1
    assert len(cumulative(line("G" + "NNN" + "G"), replace(ONE_DAY, episode_pause=0))) == 1
    for pause, episodes in ((21, 1), (23, 1), (24, 2), (25, 2)):
        assert len(cumulative(line("G" + "N" * pause + "G"), ONE_DAY)) == episodes


def test_days_with_no_unit_at_all_are_paused_too():
    units = [unit(0, "gap", 8.0, 100.0), unit(4, "gap", 8.0, 100.0)]
    assert len(cumulative(units, ONE_DAY)) == 1
    assert len(cumulative(units, replace(ONE_DAY, episode_pause=0))) == 1


def test_a_persistence_run_crosses_a_hold_and_an_ok_day_still_breaks_it():
    for settings in (PAUSED, CALENDAR):
        across = [e for e in build_distance_flags(line("GGHG"), settings, START + timedelta(days=3))]
        assert [e["kind"] for e in across if e["kind"] == "distance_persistent"] == ["distance_persistent"]
        broken = build_distance_flags(line("GGOG"), settings, START + timedelta(days=3))
        assert [e for e in broken if e["kind"] == "distance_persistent"] == []


def test_settling_days_at_the_end_neither_close_nor_extend_an_episode():
    units = line("G" * 10 + "S" * 3)
    paused = cumulative(units, FROM_FIRST_DAY)[0]
    assert paused["status"] == "open" and paused["last_as_of"] == START + timedelta(days=9)
    calendar = cumulative(units, replace(FROM_FIRST_DAY, episode_pause=0))[0]
    assert calendar["status"] == "ended" and calendar["last_as_of"] == START + timedelta(days=9)


def test_the_shadow_pass_judges_held_days_so_it_has_no_pause():
    units = line("G" * 10 + "H" * 3 + "G" * 17)
    real = cumulative(units, FROM_FIRST_DAY)[0]["facts"]
    shadow = cumulative(units, FROM_FIRST_DAY, shadow=True)[0]["facts"]
    assert real["watch_days"] == 27 and real["paused_days"] == 3
    assert shadow["watch_days"] == 30 and shadow["paused_days"] == 0


def test_growth_promotion_uses_judged_ages_across_a_hold():
    units = [unit(i, "gap", 4.0, 60.0) for i in range(10)]
    units += [unit(i, "gap", 4.0, 60.0, held=True) for i in range(10, 13)]
    units += [unit(i, "gap", 10.0, 60.0) for i in range(13, 25)]
    episode = cumulative(units, PAUSED)[0]
    assert episode["tier"] == "flag" and episode["promotion_reason"] == "grew"
    assert episode["promoted_on"] == START + timedelta(days=21)


def test_watch_wording_says_days_building_and_what_was_not_counted():
    units = line("G" * 10 + "H" * 3 + "G" * 10)
    episode = cumulative(units, FROM_FIRST_DAY)[0]
    text = flag_text(episode["code"], episode["facts"])
    assert "20 days building" in text and "3 days that could not be judged are not counted" in text
    assert "after 21 judged days or if it grows" in text
    assert numbers(text) <= {
        episode["facts"]["unexplained_km"],
        20.0,
        3.0,
        21.0,
    }
    clean = cumulative(line("G" * 10), FROM_FIRST_DAY)[0]
    assert "could not be judged" not in flag_text(clean["code"], clean["facts"])
    old = cumulative(line("G" * 10 + "H" * 3 + "G" * 10), replace(FROM_FIRST_DAY, episode_pause=0))[0]
    assert "days building" not in flag_text(old["code"], old["facts"])


def test_the_setting_has_the_range_0_to_1_and_defaults_to_the_scored_rule(client, auth):
    for bad in (2, -1, 0.5):
        assert client.put("/settings", json={"episode_pause": bad}, headers=auth).status_code == 422
    assert client.put("/settings", json={"episode_pause": 1, "note": "checked"}, headers=auth).status_code == 200
    items = {i["key"]: i for i in client.get("/settings", headers=auth).json()}
    assert items["episode_pause"]["value"] == 1 and items["episode_pause"]["default"] == Settings().episode_pause


def test_report_watch_rows_carry_building_paused_and_running_figures(client, auth):
    pattern = "GGOGGOGO" + "SS" + "OGGOGGOGGOGG"
    ids = build(client, [pattern] * 4, settings=replace(PAUSED, lean_share=0.5))
    body = report(client, auth, end="2026-11-11")
    assert body["notices"]
    rows = [w for c in body["cars"] for w in c["watch"]]
    assert rows
    for row in rows:
        assert row["paused_days"] == 2
        assert row["building_days"] >= 10
        assert row["running_km"] == row["unexplained_km"] > 0
        assert "days building" in row["explanation"] and "could not be judged" in row["explanation"]
    stored = client.get("/flags", params={"vehicle_id": ids[0], "kind": "distance_cumulative"}, headers=auth).json()
    assert stored
    for item in stored:
        detail = client.get(f"/flags/{item['id']}", headers=auth).json()
        for key in ("watch_days", "paused_days", "running_km"):
            assert key in detail["facts"]


def test_an_open_watch_row_is_listed_in_a_later_week_and_a_closed_one_is_not(client, auth):
    ids = build(client, ["GGO" * 7, "GGO" * 3 + "O" * 12], settings=CALENDAR)
    open_id, closed_id = ids
    stored = {
        f["vehicle_id"]: f
        for f in client.get("/flags", params={"kind": "distance_cumulative"}, headers=auth).json()
    }
    assert stored[open_id]["status"] == "open" and stored[closed_id]["status"] == "ended"
    body = report(client, auth, end="2026-11-28")
    cars = {c["vehicle_id"]: c for c in body["cars"]}
    assert len(cars[open_id]["watch"]) == 1 and cars[closed_id]["watch"] == []
    assert body["cars_watched"] == 1
    assert cars[open_id]["watch"][0]["building_days"] is not None
