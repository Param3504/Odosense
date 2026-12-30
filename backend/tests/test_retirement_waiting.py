from test_after_retirement import ENERGY, PLATE, later, scene, undo
from test_notes import report
from test_summary import summary
from test_upload import add_vehicles, auth, post

SECOND = "MH12BB0202"


def waiting(client, auth):
    body = report(client, auth)["headline"]["waiting_for_you"]
    return body["total"], {i["kind"]: i["count"] for i in body["items"]}


def test_bs1_a_retired_car_with_later_rows_counts_once_in_waiting_and_not_in_not_fully_checked(client, auth):
    car = scene(client, auth)
    before_total, before = waiting(client, auth)
    later(client, auth)
    total, kinds = waiting(client, auth)
    assert kinds["after_retirement"] == 1 and total == before_total + 1
    assert "after_retirement" not in before
    body = report(client, auth)
    assert [c["vehicle_id"] for c in body["checks"]["after_retirement"]["cars"]] == [car]
    named = body["headline"]["not_fully_checked"]["cars"]
    assert all("after retirement" not in c["text"] and "retired" not in c["text"] for c in named)
    for c in summary(client, auth)["cars"]:
        assert all(i["kind"] != "after_retirement" for i in c["not_fully_checked_items"])
        assert all("retire" not in line for line in c["caveat_lines"])


def test_bs2_two_retired_cars_with_rows_count_two(client, auth):
    add_vehicles(client, auth, (f"{PLATE},Dzire,petrol,18,km/l", f"{SECOND},Tigor,petrol,18,km/l"))
    for car in client.get("/vehicles", headers=auth).json():
        client.post(f"/vehicles/{car['id']}/retire", json={"retired_on": "2026-11-04"}, headers=auth)
    post(
        client,
        auth,
        "energy",
        ENERGY
        + f"{PLATE},2026-11-06T10:00:00,refuel,30,litre\n{SECOND},2026-11-06T10:00:00,refuel,25,litre\n",
    )
    assert waiting(client, auth)[1]["after_retirement"] == 2


def test_bs3_after_an_ignore_the_count_is_zero_and_one_more_row_makes_it_one(client, auth):
    car = scene(client, auth)
    later(client, auth)
    assert waiting(client, auth)[1]["after_retirement"] == 1
    client.post(f"/vehicles/{car}/retirement-ignore", json={"note": "late files"}, headers=auth)
    assert "after_retirement" not in waiting(client, auth)[1]
    post(client, auth, "energy", ENERGY + f"{PLATE},2026-11-08T10:00:00,refuel,20,litre\n")
    assert waiting(client, auth)[1]["after_retirement"] == 1


def test_bs4_putting_the_car_back_takes_it_out_of_waiting(client, auth):
    car = scene(client, auth)
    later(client, auth)
    assert undo(client, auth, car, "still on the road").status_code == 200
    assert "after_retirement" not in waiting(client, auth)[1]


def test_bs5_a_retired_car_with_no_later_rows_counts_zero(client, auth):
    scene(client, auth)
    assert "after_retirement" not in waiting(client, auth)[1]


def test_bs6_the_waiting_total_equals_the_sum_of_its_items(client, auth):
    scene(client, auth)
    later(client, auth)
    total, kinds = waiting(client, auth)
    assert total == sum(kinds.values())
