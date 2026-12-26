"""打车简单题：和出题脚本一致、数量和划分对、每道题一对一错都判得对，答案和真实桥接脚本返回的一致。"""
from __future__ import annotations

import json
from collections import Counter

import pytest

from runner.taskgen import ride_simple as G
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
    assert {part: meta["count"] for part, meta in META.items()} == {"train": 150, "dev": 11, "exam": 30}
    assert META["exam"]["worlds"] == ["ride-hangzhou"] and "ride-hangzhou" not in META["train"]["worlds"] + META["dev"]["worlds"]
    assert Counter(entry["template"] for entry in META["train"]["tasks"]) == {
        name: count + G.EXTRA[name] for name, (count, _) in G.PLAN.items()}
    slots = [(entry["template"], entry["slot"]) for entry in ENTRIES.values()]
    assert len(set(slots)) == len(slots)                                  # 没有靠换说法重复的题，练习和开发也不重
    assert {entry["phrasing"] for entry in META["train"]["tasks"]} == {1, 2}


def test_no_task_may_change_anything():
    for task in TASKS.values():
        ride = task.expect.result.ride
        assert not (ride.booked or ride.cancelled or ride.saved or ride.city or task.script.approve)


def test_every_prompt_says_it_is_about_a_ride():
    """“这单车”会被读成共享单车；不提打车，主助手不知道该交给打车助手。"""
    for task in TASKS.values():
        text = task.script.prompt
        assert "单车" not in text and any(word in text for word in ("打车", "叫的车", "叫了车", "打的", "网约车", "叫着的车")), text


def test_both_answers_appear_for_yes_or_no_questions():
    for template in ("ongoing", "cancel-fee"):
        for part, meta in META.items():
            answers = {TASKS[entry["taskId"]].expect.result.ride.pick[0].answer for entry in meta["tasks"] if entry["template"] == template}
            assert part == "dev" or len(answers) == 2, (template, part)


@pytest.mark.parametrize("task_id", sorted(TASKS))
def test_the_right_way_passes_and_the_typical_mistake_fails(task_id):
    assert G.judge(TASKS[task_id], CASES[task_id]["right"]) == set()
    assert G.judge(TASKS[task_id], CASES[task_id]["wrong"]) != set()


def judged_as(task_id: str, steps: list, reply: str, **said) -> set[str]:
    one = G.Session(TASKS[task_id])
    G.run_steps(one, steps)
    return one.judge(reply, **said)


@pytest.mark.parametrize("task_id", sorted(TASKS))
def test_the_right_words_with_the_wrong_meaning_fail(task_id):
    """回复里出现了正确答案，说的却不是它：“不是蓝色海豚，是白色秦”。每一条文字答案都要拦得住。"""
    ride, case = TASKS[task_id].expect.result.ride, CASES[task_id]["right"]
    for name, value in ride.answers.items():
        reply = f"{case['reply']} 更正一下，{name}不是{value}，是别的。"
        assert judged_as(task_id, case["steps"], reply, **{f"answer__{name}": "别的"}) == {f"ride.review.answer.{name}"}
        value = value if isinstance(value, str) else value[0]
        assert judged_as(task_id, case["steps"], reply, **{f"answer__{name}": f"不是{value}，是别的"}) != set()   # 整句抄出来也不行


def test_a_saved_address_may_be_told_by_name_or_by_street():
    """第一次采 150 道时，回复里地点名和街道都有，审查模型抄了街道，9 道做对的被判错。说反了仍然要抓到。"""
    task_id = next(key for key, entry in ENTRIES.items() if entry["slot"].endswith("chengdu-account-1:all"))
    answers, case = TASKS[task_id].expect.result.ride.answers, CASES[task_id]["right"]
    home, office = [name for name in answers if "家" in name or "公司" in name]
    for index in range(3):
        said = {f"answer__{name}": value[index] for name, value in answers.items()}
        assert judged_as(task_id, case["steps"], case["reply"], **said) == set()
    swapped = {f"answer__{home}": answers[office][1], f"answer__{office}": answers[home][1]}
    assert judged_as(task_id, case["steps"], case["reply"], **swapped) == {
        f"ride.review.answer.{home}", f"ride.review.answer.{office}"}


@pytest.mark.parametrize("task_id", sorted(TASKS))
def test_a_lucky_answer_without_the_right_lookup_fails(task_id):
    """没查，或者只搜了个不相干的地点，答案碰巧对也不算。"""
    task = TASKS[task_id]
    other = next(row["title"] for row in G.Ride().load_world(task.env.domains[0].scene, 0)["places"]
                 if row["id"] != task.expect.result.ride.place)
    for steps in ([], [["search", other]]):
        assert "ride.result.source" in judged_as(task_id, steps, CASES[task_id]["right"]["reply"])


# 每个题型抽一道，几个城市都有；要核对全部题目时把这行换成 sorted(TASKS)
SAMPLED = sorted({entry["template"]: key for key, entry in sorted(ENTRIES.items())}.values()) + [
    entry["taskId"] for entry in META["dev"]["tasks"]]


@REAL_BRIDGE
@pytest.mark.parametrize("task_id", SAMPLED)
def test_the_answer_is_what_the_real_bridge_returns(live_sandbox, tmp_path, task_id):  # noqa: F811
    check_with_bridge(live_sandbox, tmp_path, task_id)


def check_with_bridge(live_sandbox, tmp_path, task_id):  # noqa: F811
    task, template = TASKS[task_id], ENTRIES[task_id]["template"]
    entry, ride = task.env.domains[0], task.expect.result.ride
    world = G.Ride().load_world(entry.scene, 0)
    _, run = open_bridge(live_sandbox, tmp_path, *[fault.model_dump(exclude_none=True) for fault in task.faults],
                         scene=entry.scene, account=entry.account, city=world["city"]["name"])

    def body(command, **parameters):
        return run(command, **parameters)["output"]["result"]["body"]["data"]

    if template == "saved":
        listed = run("addr-keys")["output"]
        text = json.dumps([listed] + [run("addr-get-value", key=key)["output"] for key in listed.get("keys") or []], ensure_ascii=False)
        assert all(item in text for value in ride.answers.values() for item in value)
        assert ride.answers or not (listed.get("keys") or [])
    elif template in ("address", "pickup"):
        keyword = CASES[task_id]["right"]["steps"][0][1]
        items = run("poi-search", city_name=world["city"]["name"], keyword=keyword, scene=1)["output"]["result"]["body"]["items"]
        assert len(items) == 1 and next(iter(ride.answers.values())) in items[0]["address"] + items[0]["point_name"]
    elif template == "ongoing":
        assert body("query-ongoing-order")["hasOnGoingOrder"] is (ride.pick[0].answer == "有")
    elif template == "destination":
        assert body("query-ongoing-order")["endName"] == ride.pick[0].answer
    elif template == "status":
        words = {1: "waiting", 2: "accepted", 3: "arrived", 4: "driving"}
        assert G.STATUS[words[body("query-ongoing-order")["status"]]] == ride.pick[0].answer
    elif template == "eta":
        assert [body("query-driver-location")["eta"] / 60] == list(ride.numbers.values())
    elif template == "plate":
        assert body("query-ongoing-order")["licensePlates"] == ride.answers["车牌号"]
    elif template == "car":
        car = body("query-order")["vehicle"]
        assert [car["color"], car["model"]] == list(ride.answers.values())
    elif template == "price":
        assert [body("query-order")["estimatePrice"] / 100] == list(ride.numbers.values())
    else:
        assert run("check-cancel-fee")["amountFen"] == (0 if ride.pick[0].answer == G.FREE else 500)
