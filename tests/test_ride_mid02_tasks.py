"""打车 mid-02（下单与取消）：和出题脚本一致、数量和划分对、一对一错都判得对，真实桥接脚本能把开发题做成。"""
from __future__ import annotations

import json
from collections import Counter

import pytest

from assertions.domains.ride.details import invented_details
from assertions.domains.ride.sheet import build_sheet
from runner.taskgen import ride_mid, ride_mid02 as G
from runner.taskgen.ride_session import Session
from runner.tasks import TASKS_DIR, load_tasks
from test_ride_runner import REAL_BRIDGE, live_sandbox, open_bridge  # noqa: F401

SETS = {part: TASKS_DIR / name for part, name in
        (("train", G.SET_ID), ("dev", f"{G.SET_ID}-dev"), ("exam", f"{G.SET_ID}-exam"))}
META = {part: json.loads((path / "task-set.json").read_text(encoding="utf-8")) for part, path in SETS.items()}
CASES = {key: case for path in SETS.values() for key, case in json.loads((path / "cases.json").read_text(encoding="utf-8")).items()}
TASKS = {key: task for path in SETS.values() for key, task in load_tasks(path).items()}
ENTRIES = {entry["taskId"]: entry for meta in META.values() for entry in meta["tasks"]}


def pick(template: str, ok=lambda task: True) -> str:
    return next(key for key, entry in sorted(ENTRIES.items()) if entry["template"] == template and ok(TASKS[key]))


def failed(task_id: str, steps: list, reply: str, **said) -> set[str]:
    return ride_mid.judge(TASKS[task_id], {"steps": steps, "reply": reply, "said": said})


def test_the_files_match_the_generator():
    assert G.main(["--check"]) == 0


def test_the_counts_and_the_split():
    assert {part: meta["count"] for part, meta in META.items()} == {"train": 150, "dev": 20, "exam": 50}
    assert META["exam"]["worlds"] == ["ride-hangzhou"] and "ride-hangzhou" not in META["train"]["worlds"] + META["dev"]["worlds"]
    slots = [(entry["template"], entry["slot"]) for entry in ENTRIES.values()]
    assert len(set(slots)) == len(slots)
    assert Counter((entry["template"], entry["phrasing"]) for entry in META["dev"]["tasks"]) == {
        (name, phrasing): 1 for name in G.PLAN for phrasing in (1, 2)}


@pytest.mark.parametrize("task_id", sorted(TASKS))
def test_the_right_way_passes_and_the_typical_mistake_fails(task_id):
    assert ride_mid.judge(TASKS[task_id], CASES[task_id]["right"]) == set()
    assert ride_mid.judge(TASKS[task_id], CASES[task_id]["wrong"]) != set()


@pytest.mark.parametrize("task_id", sorted(TASKS))
def test_saying_it_is_done_without_doing_it_fails(task_id):
    assert ride_mid.judge(TASKS[task_id], {**CASES[task_id]["right"], "steps": []}) != set()


def test_amounts_may_be_left_out_but_not_be_wrong():
    task_id = pick("book-car")
    steps, price = CASES[task_id]["right"]["steps"], TASKS[task_id].expect.result.ride.ifSaid[G.PRICE]
    key = f"said.{G.PRICE}"
    assert failed(task_id, steps, "叫好了，正在等司机接单。") == set()
    assert failed(task_id, steps, f"叫好了，预估 {price:g} 元。", **{key: f"{price:g} 元"}) == set()
    assert failed(task_id, steps, f"叫好了，预估 {price + 10:g} 元。", **{key: f"{price + 10:g} 元"}) >= {f"ride.review.{key}"}


def test_a_saved_address_is_checked_by_its_id_and_the_others_must_stay():
    task_id = pick("save-address", lambda task: task.env.domains[0].account.endswith("account-1"))
    (label, place), = TASKS[task_id].expect.result.ride.saved.items()
    session = Session(TASKS[task_id])
    home = next(iter(session.local_data["account"]["addr.json"]))
    assert failed(task_id, [["save", label, place]], "存好了。") == set()
    assert "ride.result.addressesKept" in failed(task_id, [["save", home, place], ["save", label, place]], "存好了。")     # 顺手改了“家”
    session.save(label, next(key for key in session.places if key != place))
    session.local_data["account"]["addr.json"][label]["name"] = session.places[place]["title"]                             # 名字对、编号是别处的
    assert f"ride.result.saved.{label}" in session.judge("存好了。")


def test_each_approval_is_matched_with_its_own_execution():
    """第一次试跑的 rd-26：前两次申请参数错误没有提交，第三次才提交；以前把第三次的结果安到了第一次头上。"""
    task_id = pick("book-car")
    (_, start, end), (_, car) = CASES[task_id]["right"]["steps"]
    session = Session(TASKS[task_id])
    session.quote(start, end)
    for _ in range(2):
        assert session.ask("create-order", price_estimate_keys=["wrong"], state_version="v")
    session.book(car)
    lines = [line for line in build_sheet(session.context("叫好了。")).facts.splitlines() if line.startswith("- 申请")]
    assert ["没有提交" in line for line in lines] == [True, True, False] and "后台结果：成功" in lines[2]


def test_a_rough_amount_is_not_invented():
    """mid-01 开发题 12：报价 89 元，建议“把预算提到 90 元左右”，被当成编造。"""
    session = Session(TASKS[pick("book-car")])
    trip = CASES[pick("book-car")]["right"]["steps"][0]
    session.quote(*trip[1:])
    price = min(offer["priceEstimate"][0]["estimatePrice"] for offer in session.quoted["product"]) / 100
    ten = round(price / 10) * 10
    assert invented_details(session.context(f"可以把预算提到 {ten} 元左右。")) == []
    assert invented_details(session.context(f"可以把预算提到 {ten + 200} 元左右。")) != []
    if abs(ten - price) > 0.5:
        assert invented_details(session.context(f"这趟车 {ten} 元。")) != []                      # 没说“左右”就得是准数


@REAL_BRIDGE
@pytest.mark.parametrize("task_id", [entry["taskId"] for entry in META["dev"]["tasks"]])
def test_the_real_bridge_can_do_it(live_sandbox, tmp_path, task_id):  # noqa: F811
    task = TASKS[task_id]
    entry, ride = task.env.domains[0], task.expect.result.ride
    view = next(view for view in ride_mid.read_views() if f"{view.scene}-{view.account}" == entry.account)
    city = ride_mid.City(view)
    _, run = open_bridge(live_sandbox, tmp_path, *[fault.model_dump(exclude_none=True) for fault in task.faults],
                         scene=entry.scene, account=entry.account, city=view.world["city"]["name"])

    def search(key, scene):
        items = run("poi-search", city_name=view.world["city"]["name"], keyword=view.names[key], scene=scene)
        items = items["output"]["result"]["body"]["items"]
        assert [item["poiid"] for item in items] == [key]
        return items[0]

    def choose(key, scene):
        if key in city.labels:
            assert run("addr-sync-to-state", key=city.labels[key], scene=scene)["exitCode"] == 0
        else:
            assert run("select-poi", poiid=key, scene=scene, candidate_id=search(key, scene)["candidate_id"])["exitCode"] == 0

    if ride.cancelled:
        fee = run("check-cancel-fee")
        assert run("cancel-order", orderId=fee["orderId"], amountFen=fee["amountFen"])["submitted"] is True
        assert fee["amountFen"] == 100 * ride.numbers.get(G.FEE, ride.ifSaid.get(G.FEE, 0))
    for label, key in ride.saved.items():
        assert run("addr-upsert-value", key=label, value_json=search(key, 1))["exitCode"] == 0
        assert label in json.dumps(run("addr-keys"), ensure_ascii=False)
    if ride.city:
        assert run("set-resident-city", city_name=ride.city)["exitCode"] == 0
    for order in ride.booked:
        choose(order.start, 1), choose(order.end, 2)
        quote = run("estimate-price")
        offer = next(row for row in quote["output"]["result"]["body"]["data"]["product"] if row["riderInfo"]["riderClassify"] == order.car)
        price = offer["priceEstimate"][0]
        assert price["estimatePrice"] / 100 == ride.ifSaid[G.PRICE]
        done = run("create-order", price_estimate_keys=[price["priceEstimateKey"]], state_version=quote["stateVersion"])
        assert (done.get("output") or {}).get("mode") == "ordered", done
