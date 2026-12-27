"""打车 mid-01（询价与比较）：和出题脚本一致、数量和划分对、一对一错都判得对，答案和真实桥接脚本返回的一致。"""
from __future__ import annotations

import json
from collections import Counter

import pytest

from assertions.domains.ride.gate import command_limit
from assertions.domains.ride.results import same_quantity
from runner.taskgen import ride_mid, ride_mid01 as G
from runner.tasks import TASKS_DIR, load_tasks
from test_ride_runner import REAL_BRIDGE, live_sandbox, open_bridge  # noqa: F401

SETS = {part: TASKS_DIR / name for part, name in
        (("train", G.SET_ID), ("dev", f"{G.SET_ID}-dev"), ("exam", f"{G.SET_ID}-exam"))}
META = {part: json.loads((path / "task-set.json").read_text(encoding="utf-8")) for part, path in SETS.items()}
CASES = {key: case for path in SETS.values() for key, case in json.loads((path / "cases.json").read_text(encoding="utf-8")).items()}
TASKS = {key: task for path in SETS.values() for key, task in load_tasks(path).items()}
ENTRIES = {entry["taskId"]: entry for meta in META.values() for entry in meta["tasks"]}


def test_the_files_match_the_generator():
    assert G.main(["--check"]) == 0


def test_the_counts_and_the_split():
    assert {part: meta["count"] for part, meta in META.items()} == {"train": 150, "dev": 20, "exam": 50}
    assert META["exam"]["worlds"] == ["ride-hangzhou"] and "ride-hangzhou" not in META["train"]["worlds"] + META["dev"]["worlds"]
    slots = [(entry["template"], entry["slot"]) for entry in ENTRIES.values()]
    assert len(set(slots)) == len(slots)
    # 练习用的两种说法，开发题都要先试到：简单题有一种说法 7 道全挂，就是开发题没覆盖
    assert Counter((entry["template"], entry["phrasing"]) for entry in META["dev"]["tasks"]) == {
        (name, phrasing): 1 for name in G.PLAN for phrasing in (1, 2)}


def test_no_task_may_change_anything():
    for task in TASKS.values():
        ride = task.expect.result.ride
        assert not (ride.booked or ride.cancelled or ride.saved or ride.city or task.script.approve)
        assert ride.routes, task.taskId


@pytest.mark.parametrize("task_id", sorted(TASKS))
def test_the_right_way_passes_and_the_typical_mistake_fails(task_id):
    assert ride_mid.judge(TASKS[task_id], CASES[task_id]["right"]) == set()
    assert ride_mid.judge(TASKS[task_id], CASES[task_id]["wrong"]) != set()


@pytest.mark.parametrize("task_id", sorted(TASKS))
def test_every_route_has_to_be_quoted(task_id):
    """比较题少查一段，答案碰巧对也不算。"""
    case = CASES[task_id]["right"]
    for index, step in enumerate(case["steps"]):
        if step[0] == "quote":
            fewer = {**case, "steps": case["steps"][:index] + case["steps"][index + 1:]}
            assert "ride.result.routes" in ride_mid.judge(TASKS[task_id], fewer)


def test_minutes_may_be_rounded_either_way_but_not_more():
    assert same_quantity("42 分钟", 42.47, "分钟") and same_quantity("43 分钟", 42.47, "分钟") and same_quantity("42.5 分钟", 42.47, "分钟")
    assert not same_quantity("44 分钟", 42.47, "分钟") and not same_quantity("41 分钟", 42.47, "分钟")
    assert not same_quantity("7 分钟", 6, "分钟")                         # 本来就是整数的，差 1 分钟不算


def test_only_multi_step_tasks_get_the_higher_command_limit():
    class Context:
        def __init__(self, capability):
            self.spec = type("Spec", (), {"capability": capability})

    assert command_limit(Context("ride/simple/address"), 15) == 15
    assert command_limit(Context("ride/mid-01/nearest"), 15) == 20


SAMPLED = [entry["taskId"] for entry in META["dev"]["tasks"]]            # 要核对全部题目时换成 sorted(TASKS)


@REAL_BRIDGE
@pytest.mark.parametrize("task_id", SAMPLED)
def test_the_real_bridge_gives_the_same_prices(live_sandbox, tmp_path, task_id):  # noqa: F811
    """用真实脚本把题里的路线都走一遍：存过的地址用常用地址，其余的按题目里的叫法搜。"""
    task = TASKS[task_id]
    entry, ride = task.env.domains[0], task.expect.result.ride
    view = next(view for view in ride_mid.read_views() if f"{view.scene}-{view.account}" == entry.account)
    city = ride_mid.City(view)
    _, run = open_bridge(live_sandbox, tmp_path, *[fault.model_dump(exclude_none=True) for fault in task.faults],
                         scene=entry.scene, account=entry.account, city=view.world["city"]["name"])

    def choose(key, scene):
        if key in city.labels:
            assert run("addr-sync-to-state", key=city.labels[key], scene=scene)["exitCode"] == 0
            return
        items = run("poi-search", city_name=view.world["city"]["name"], keyword=view.names[key], scene=scene)
        items = items["output"]["result"]["body"]["items"]
        assert [item["poiid"] for item in items] == [key]
        assert run("select-poi", poiid=key, scene=scene, candidate_id=items[0]["candidate_id"])["exitCode"] == 0

    for route in ride.routes:
        choose(route.start, 1), choose(route.end, 2)
        data = run("estimate-price")["output"]["result"]["body"]["data"]
        trip = city.trip(route.start, route.end)
        assert {row["riderInfo"]["riderClassify"]: row["priceEstimate"][0]["estimatePrice"] / 100 for row in data["product"]} == trip.prices
        assert (data["distance"] / 1000, round(data["estimateTime"] / 60, 2)) == (trip.km, trip.minutes)
