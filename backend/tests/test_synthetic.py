from functools import lru_cache
from pathlib import Path

import pytest

from app.config import Settings
from app.engine import flagging
from synthetic import (
    CAL,
    CAL63,
    FROZEN,
    calendar_clock,
    frozen_matches,
    DAYS,
    HONEST,
    PLANTED,
    RULESETS,
    SEEDS,
    _compare,
    _live,
    default_pause,
    make_fleet,
    render,
    run_fleet,
    score,
)

RESULTS = Path(__file__).resolve().parents[2] / "docs" / "results.md"


@lru_cache(maxsize=1)
def full_score():
    return score(SEEDS)


def signature(fleet):
    return [
        (
            c.name,
            [(r.recorded_at, r.reading_km) for r in c.readings],
            [(t.started_at, t.distance_km, t.arrives) for t in c.trips],
            list(c.seen),
            [(e.occurred_at, e.quantity) for e in c.events],
        )
        for c in fleet
    ]


def test_the_same_seed_gives_the_same_data_and_flags():
    assert signature(make_fleet(3)) == signature(make_fleet(3))
    assert signature(make_fleet(3)) != signature(make_fleet(4))
    first = run_fleet(make_fleet(3), Settings())
    second = run_fleet(make_fleet(3), Settings())
    for name in first["cars"]:
        a = [(e["kind"], e["first_as_of"], e["last_as_of"], e["suppressed_by_notice"]) for e in first["cars"][name]["episodes"]]
        b = [(e["kind"], e["first_as_of"], e["last_as_of"], e["suppressed_by_notice"]) for e in second["cars"][name]["episodes"]]
        assert a == b


def test_planted_and_honest_cars_behave_as_planted():
    scores = full_score()
    s1 = scores["rulesets"]["S1"]
    for name in PLANTED:
        assert s1["planted"][name]["detected"] == len(SEEDS)
    assert scores["rulesets"]["S0"]["honest_by_car"]["paid_control"] == 0
    assert scores["rulesets"]["S1"]["honest_by_car"]["paid_control"] == 0
    assert scores["outage"]["flagged_not_held"] == len(SEEDS)
    assert scores["outage"]["held_flags_on_outage_gap"] == 0
    assert scores["energy"]["theft_energy_gap"] == len(SEEDS)
    assert scores["energy"]["honest_energy_gap"] == 0
    assert scores["rulesets"]["S0"]["planted"]["drip"]["detected"] == 0
    run = run_fleet(make_fleet(1), Settings())
    assert _live(run["cars"]["honest_dropouts"]["episodes"], RULESETS["S0"]) == []
    assert _live(run["cars"]["drip"]["episodes"], RULESETS["S1"])
    assert len(run["notices"]) == 3


def test_outage_cover_is_held_and_described_in_every_seed():
    scores = full_score()
    cover = scores["outage_cover"]
    assert cover["held"] == len(SEEDS) and cover["held_with_sentence"] == len(SEEDS)
    assert cover["other_held_with_sentence"] == 0 and cover["other_held_flags"] > 0
    assert scores["tiered"]["T (S1 with tiers)"]["honest_flags"] <= scores["rulesets"]["S1"]["honest_flags"]


def test_the_runner_returns_plain_integers_and_repeats_exactly():
    first = score((1, 2))
    second = score((1, 2))
    assert first == second
    for item in first["rulesets"].values():
        assert isinstance(item["planted_detected"], int) and isinstance(item["honest_flags"], int)
        assert isinstance(item["held_flags"], int) and item["planted_possible"] == len(PLANTED) * 2
        for car in item["planted"].values():
            assert isinstance(car["detected"], int) and isinstance(car["flags_before_leak"], int)
    for item in first["late_data"].values():
        assert all(isinstance(v, int) for v in item.values())
    assert set(first["rulesets"]) == {"S0", "S1", "S0 persistence 2", "S0 persistence 4"}
    assert first["days"] == DAYS


def test_episode_pause_0_reproduces_the_earlier_scoring_and_the_default_follows_the_decision_rule():
    scores = full_score()
    t0 = scores["paused"]["T0"]
    assert (t0["detected_flag"], t0["detected_any"], t0["honest_flags"], t0["honest_watch"]) == (120, 120, 4, 44)
    t1 = scores["paused"]["T1"]
    assert default_pause(scores) == (1 if t1["honest_flags"] < t0["honest_flags"] else 0)
    assert Settings().episode_pause == default_pause(scores)
    assert scores["settings"]["episode_pause"] == default_pause(scores)
    shipped = scores["tiered"]["T (S1 with tiers)"]
    chosen = scores["paused"]["T1" if default_pause(scores) else "T0"]
    assert shipped["honest_flags"] == chosen["honest_flags"] and shipped["detected_flag"] == chosen["detected_flag"]
    for label in ("T0 63 days", "T1 63 days"):
        assert scores["paused"][label]["possible"] == len(PLANTED) * len(SEEDS)


def test_the_lapse_scoring_brings_back_exactly_what_the_ratio_hid():
    lapse = full_score()["ratio_lapse"]
    assert lapse["states"] == {"overdue": len(SEEDS)}
    for stages in lapse["cars"].values():
        assert stages["applying"] == {"flags": 0, "watch": 0}
        assert stages["after"] == stages["before"]


def test_results_file_matches_the_measured_numbers_and_states_the_limits():
    if not RESULTS.parent.exists():
        pytest.skip("docs folder is not present")
    text = RESULTS.read_text(encoding="utf-8")
    scores = full_score()
    assert text == render(scores)
    assert ", ".join(str(s) for s in SEEDS) in text
    for key in ("persistence_days 3", "settling_days 1", "gps_lost_share 0.2"):
        assert key in text
    rs = scores["rulesets"]
    assert _compare("distance_cumulative (S1)", "S1", "S0", rs) in text
    assert "## Watch tier (EC-036)" in text and "## distance_repeating removed" in text
    assert "## Episodes across days that cannot be judged (EC-041)" in text
    assert "Horizon sensitivity, 63 days" in text and "Decision." in text
    assert "## Ratio lapse (EC-037)" in text
    assert "A confirmed ratio hides a drip of the same size" in text
    assert "The data are synthetic" in text
    assert "Flags before" in text and "Withdrawn after being shown" in text
    for name in HONEST:
        assert name in text


def test_cc1_the_frozen_calendar_clock_row_reproduces_the_earlier_numbers_or_says_it_does_not():
    scores = full_score()
    row = scores["paused"][CAL]
    assert row["possible"] == len(PLANTED) * len(SEEDS)
    text = RESULTS.read_text() if RESULTS.exists() else None
    if text is not None:
        assert CAL in text
        if frozen_matches(row):
            assert "T-cal reproduces the numbers recorded before 2026-12-31" in text
        else:
            assert "not an exact reproduction" in text
    assert scores["paused"][CAL63]["possible"] == len(PLANTED) * len(SEEDS)
    assert scores["settings"]["min_used_days"] == Settings().min_used_days


def test_cc2_the_harness_patch_is_restored_after_each_run_and_after_an_error():
    real = flagging.judged_clock
    with calendar_clock():
        assert flagging.judged_clock is not real
        assert flagging.judged_clock([], Settings(), None) is flagging._ordinal
    assert flagging.judged_clock is real
    with pytest.raises(RuntimeError):
        with calendar_clock():
            raise RuntimeError("boom")
    assert flagging.judged_clock is real
    full_score()
    assert flagging.judged_clock is real


def test_cc3_the_frozen_row_does_not_change_the_rows_it_sits_beside():
    scores = full_score()
    t0 = scores["paused"]["T0"]
    assert (t0["detected_flag"], t0["detected_any"], t0["honest_flags"], t0["honest_watch"]) == (120, 120, 4, 44)
    assert FROZEN == {"detected_flag": 80, "honest_flags": 3, "honest_watch": 43}
