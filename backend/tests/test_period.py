from sqlalchemy import func, select

from app.db import Base
from test_notes import report as notes_report
from test_report import report
from test_report_lag import fail_one, lag, load_fleet
from test_upload import auth, make_owner

from app.routers.fleet import PERIOD_EXEMPT, PERIOD_TEXTS

LIST_KEYS = ("count", "week_count", "total", "items", "cars")


def row_counts(client):
    with client.session_factory() as s:
        return [s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables]


def test_bz1_after_a_failed_rebuild_one_period_is_named_and_counts_equal_lists(client, auth, monkeypatch):
    load_fleet(client, auth)
    good = report(client, auth)["headline"]["period"]
    fail_one(client, auth, monkeypatch)
    body = report(client, auth)
    period = body["headline"]["period"]
    assert period["end"] == good["end"] == "2026-11-03" and period["start"] == "2026-10-28"
    assert period["data_through"] == "2026-11-03"
    assert period["built_at"] == good["built_at"] and period["lagging"] is True
    assert period["text"].startswith("Week 2026-10-28 to 2026-11-03 (latest data day 2026-11-03). Figures built ")
    assert f"The upload of {lag(client, auth)['latest_upload_at']} is not in them." in period["text"]
    head = body["headline"]
    properties = {
        "cars_flagged": "flagged",
        "cars_watched": "watch",
        "cars_held": "held",
        "readings_held": "readings_held",
    }
    for key, prop in properties.items():
        listed = [c for c in body["cars"] if c[prop] and (prop != "watch" or not c["flagged"]) and (prop != "held" or c["held"])]
        if prop == "readings_held":
            listed = [c for c in body["cars"] if c["readings_held"] > 0]
        assert head[key]["count"] == len(head[key]["cars"]) == len(listed)
    assert head["held_odometer_high"]["count"] == len(head["held_odometer_high"]["cars"])


def test_bz2_a_flagged_car_agrees_in_the_list_the_row_and_the_count(client, auth):
    from test_checked import persistent, seed_car_api

    seed_car_api(client, "GGGGGG")
    persistent(client, auth)
    body = report(client, auth)
    head = body["headline"]["cars_flagged"]
    flagged = [c for c in body["cars"] if c["flagged"]]
    assert head["count"] == len(flagged) == body["cars_flagged"] == 1
    assert [c["vehicle_id"] for c in head["cars"]] == [c["vehicle_id"] for c in flagged]


def test_bz3_not_lagging_and_not_stale_the_text_has_no_upload_sentence(client, auth):
    load_fleet(client, auth)
    period = report(client, auth)["headline"]["period"]
    assert period["lagging"] is False
    assert "upload" not in period["text"] and period["basis"] == "the week ending the latest data day"


def test_bz4_every_headline_count_carries_a_period_text(client, auth):
    load_fleet(client, auth)
    for body in (report(client, auth), report(client, make_owner(client, "B Cabs", "token-b"))):
        head = body["headline"]
        for key, value in head.items():
            if key in PERIOD_EXEMPT or not isinstance(value, dict):
                continue
            if any(k in value for k in LIST_KEYS) or key in ("decisions", "earlier_flags"):
                assert isinstance(value.get("period_text"), str) and value["period_text"], key
        for key in PERIOD_TEXTS:
            assert head[key]["period_text"] == PERIOD_TEXTS[key]
        assert head["earlier_flags"]["period_text"].startswith("before ")


def test_bz4_an_empty_report_names_no_data_and_still_has_period_texts(client, auth):
    body = report(client, auth)
    head = body["headline"]
    assert head["period"]["start"] is None and head["period"]["text"].startswith("No data yet.")
    assert head["decisions"]["period_text"] == f"from {head['decisions']['from']} to {head['decisions']['to']}"
    assert head["cars_flagged"]["period_text"] == "this week"


def test_bz5_the_decisions_line_is_seven_days_ending_the_reference_date(client, auth):
    load_fleet(client, auth)
    head = report(client, auth, as_of="2027-01-02")["headline"]
    assert head["decisions"]["from"] == "2026-12-27" and head["decisions"]["to"] == "2027-01-02"
    assert head["decisions"]["period_text"] == "from 2026-12-27 to 2027-01-02"
    assert head["period"]["reference"] == "2027-01-02"


def test_bz6_a_read_writes_nothing(client, auth):
    load_fleet(client, auth)
    before = row_counts(client)
    report(client, auth)
    report(client, auth, as_of="2027-01-02")
    assert row_counts(client) == before


def test_bz7_another_owners_figures_never_appear(client, auth):
    load_fleet(client, auth)
    other = make_owner(client, "B Cabs", "token-b")
    head = report(client, other)["headline"]
    assert head["period"]["start"] is None and head["cars_flagged"]["count"] == 0
    assert "2026-11" not in head["period"]["text"]
