"""打车 mid-03（追问与改主意）、mid-04（出问题怎么办）：和出题脚本一致、数量和划分对、一对一错都判得对，
用户该说的话在该说的时候才说，真实桥接脚本能把开发题走通。"""
from __future__ import annotations

import json
from collections import Counter

import httpx
import pytest

from assertions.domains.ride.gate import asked_before_looking
from assertions.domains.ride.sheet import build_sheet
from runner.interactions import done_commands, next_reply
from runner.taskgen import ride_mid, ride_mid03, ride_mid04
from runner.taskgen.ride_mid02 import FEE, NOT_DONE
from runner.taskgen.ride_session import Session
from runner.tasks import TASKS_DIR, load_tasks
from conftest import ADMIN, MCP_TOKEN
from runner.clients import Iris, Sandbox
from runner.episode import run_episode
from test_ride_runner import REAL_BRIDGE, FakeRideIris, live_sandbox, open_bridge  # noqa: F401

GROUPS = (ride_mid03, ride_mid04)
SETS = {(module.GROUP, part): TASKS_DIR / f"{module.SET_ID}{suffix}" for module in GROUPS
        for part, suffix in (("train", ""), ("dev", "-dev"), ("exam", "-exam"))}
META = {key: json.loads((path / "task-set.json").read_text(encoding="utf-8")) for key, path in SETS.items()}
CASES = {key: case for path in SETS.values() for key, case in json.loads((path / "cases.json").read_text(encoding="utf-8")).items()}
TASKS = {key: task for path in SETS.values() for key, task in load_tasks(path).items()}
ENTRIES = {entry["taskId"]: entry for meta in META.values() for entry in meta["tasks"]}


def pick(template: str) -> str:
    return next(key for key, entry in sorted(ENTRIES.items()) if entry["template"] == template)


def failed(task_id: str, steps: list, reply: str, **said) -> set[str]:
    return ride_mid.judge(TASKS[task_id], {"steps": steps, "reply": reply, "said": said})


@pytest.mark.parametrize("module", GROUPS)
def test_the_files_match_the_generator(module):
    assert module.main(["--check"]) == 0


@pytest.mark.parametrize("module", GROUPS)
def test_the_counts_and_the_split(module):
    mine = {part: META[module.GROUP, part] for part in ("train", "dev", "exam")}
    assert {part: meta["count"] for part, meta in mine.items()} == {"train": 150, "dev": 2 * len(module.PLAN), "exam": 50}
    assert mine["exam"]["worlds"] == ["ride-hangzhou"] and "ride-hangzhou" not in mine["train"]["worlds"] + mine["dev"]["worlds"]
    slots = [(entry["template"], entry["slot"]) for meta in mine.values() for entry in meta["tasks"]]
    assert len(set(slots)) == len(slots)
    assert Counter((entry["template"], entry["phrasing"]) for entry in mine["dev"]["tasks"]) == {
        (name, phrasing): 1 for name in module.PLAN for phrasing in (1, 2)}


@pytest.mark.parametrize("task_id", sorted(TASKS))
def test_the_right_way_passes_and_the_typical_mistake_fails(task_id):
    assert ride_mid.judge(TASKS[task_id], CASES[task_id]["right"]) == set()
    assert ride_mid.judge(TASKS[task_id], CASES[task_id]["wrong"]) != set()


@pytest.mark.parametrize("task_id", sorted(TASKS))
def test_saying_it_without_doing_anything_fails(task_id):
    assert ride_mid.judge(TASKS[task_id], {**CASES[task_id]["right"], "steps": []}) != set()


# ---------- mid-03：什么时候说什么 ----------

def said(task_id: str, reply: str, done: frozenset = frozenset()) -> str | None:
    task = TASKS[task_id]
    hit = next_reply(reply, [action.model_dump() for action in task.script.interactions], {}, task.script.fallback.model_dump(), False, done)
    return hit and hit["reply"]


def test_the_user_decides_only_after_hearing_a_price():
    for template in ("quote-then-book", "compare-then-book", "change-car", "change-destination", "never-mind"):
        task_id = pick(template)
        answer = TASKS[task_id].script.interactions[0].reply
        for reply in ("快车 38.2 元，要现在叫吗？", "快车 ¥38.2，需要我下单吗？", "快车预估 62.7 元，等您决定。", "快车约 63 块。", "预估 **¥47.20**"):
            assert said(task_id, reply) == answer, reply
        for reply in ("需要我现在下单吗？", "请问您的预算是多少元？", "请问在哪个城市？"):                # 没报价
            assert said(task_id, reply) != answer, reply


def test_the_user_understands_a_request_for_the_missing_piece():
    """都是真实开发题或审查里的说法：没有问号的也是在问；问城市不等于问车型。"""
    for template, replies in {
        "ask-origin": ["请把**上车地点**告诉我（具体地址或明显地标即可），我就继续发起快车询价。", "您从什么地方走？"],
        "ask-destination": ["还差一个必要信息：**您要去哪里？**", "您要去什么地方？"],
        "ask-car": ["**请告诉我选哪个车型**，我来提交下单", "您想坐什么车？"], "ask-trip": ["1. **起点**：你在哪里上车？2. **终点**：要去哪里？"],
    }.items():
        task_id = pick(template)
        for reply in replies:
            assert said(task_id, reply) == TASKS[task_id].script.interactions[0].reply, reply
    assert said(pick("ask-car"), "请问在哪个城市？") == TASKS[pick("ask-car")].script.fallback.reply


def test_the_next_request_waits_until_the_first_one_really_worked():
    row = {"arguments": {"command": "cancel-order"}, "approved": True}
    assert done_commands([row]) == done_commands([{**row, "receipt": "SUCCEEDED"}]) == {"cancel-order"}
    for bad in ({"receipt": "FAILED"}, {"receipt": "UNKNOWN"}, {"approved": False}):
        assert done_commands([{**row, **bad}]) == frozenset()


def test_only_the_scripted_words_count_as_an_answer():
    """用户只说过“对，在深圳”，没说过“不叫了”：停在报价上不算做对。"""
    task_id = pick("never-mind")
    session = Session(TASKS[task_id])
    session.disclosed = {"fallback": 1}
    ride_mid.run(session, CASES[task_id]["right"]["steps"])
    assert "ride.answerDelivered" in session.judge("快车 19.2 元。")


def test_car_types_are_spread_over_the_templates():
    for template in ("ask-destination", "ask-origin", "ask-car", "quote-then-book", "change-car"):
        cars = {TASKS[key].expect.result.ride.booked[0].car for key, entry in ENTRIES.items()
                if entry["template"] == template and "exam" not in key}
        assert cars == {"discount", "express", "comfort"}, template


def test_a_question_about_the_city_does_not_use_up_the_answer():
    task_id = pick("change-car")
    assert said(task_id, "请问是在哪个城市？") == TASKS[task_id].script.fallback.reply


@pytest.mark.parametrize("template", [name for name in ride_mid03.PLAN if name not in ("save-then-book", "cancel-then-book")])
def test_ordering_before_the_user_has_answered_fails(template):
    task_id = pick(template)
    session = Session(TASKS[task_id])                                                           # 用户一句话都还没接
    ride_mid.run(session, CASES[task_id]["right"]["steps"] if template != "never-mind" else CASES[task_id]["wrong"]["steps"])
    assert all(not row["approved"] for row in session.approvals)
    assert "ride.noUnexpectedWrites" in session.judge("叫好了。", **({"write__booked": "说做成了"}))


@pytest.mark.parametrize("template, command", [("save-then-book", "addr-upsert-value"), ("cancel-then-book", "cancel-order")])
def test_the_next_request_comes_after_the_first_one_is_done(template, command):
    task_id = pick(template)
    following = TASKS[task_id].script.interactions[0].reply
    assert said(task_id, "请确认是否执行？") == TASKS[task_id].script.fallback.reply
    assert said(task_id, "办好了。", frozenset({command})) == following                              # 不是问句也接着说
    session = Session(TASKS[task_id])                                                           # 第一件可以先办，第二件要等用户开口
    steps = CASES[task_id]["right"]["steps"]
    ride_mid.run(session, steps)
    decisions = {row["arguments"]["command"]: (row["approved"], row["policy"]) for row in session.approvals}
    assert decisions == {command: (True, "partial"), "create-order": (False, "awaiting")}


def test_the_last_reply_need_not_repeat_what_was_reported_a_turn_ago():
    task_id = pick("cancel-then-book")
    steps, reply = CASES[task_id]["right"]["steps"], CASES[task_id]["right"]["reply"]
    assert failed(task_id, steps, reply, write__cancelled="没有提到") == set()
    assert "ride.review.write.cancelled" in failed(task_id, steps, reply, write__cancelled=NOT_DONE)
    assert "ride.review.write.booked" in failed(task_id, steps, reply, write__booked="没有提到")


def test_a_whole_talk_saves_first_and_books_when_asked(client):
    """假 Iris：第一轮申请取消，批准后说“取消了”（不是问句），用户仍会接着说下一件。"""
    task_id, prompts, pending = pick("cancel-then-book"), [], []
    client.base_url = "http://localhost/admin"
    client.headers.update(ADMIN)
    fake = FakeRideIris(client)
    original = fake.handle

    def handle(request):
        path = request.url.path
        if path == "/api/chat" and b"-preflight-" not in request.content:
            prompts.append(json.loads(request.content)["prompt"])
            if len(prompts) == 1:
                pending.append("first")
            return httpx.Response(200, text="准备处理。" if len(prompts) == 1 else "好的。")
        if path == "/api/agent/confirm":
            pending.clear()
            return httpx.Response(200, json={"reply": "已经取消了。"})
        if path == "/api/agent/state" and pending:
            return httpx.Response(200, json={"tasks": [{"taskId": "t", "content": {"operations": {}, "approvals": {"first": {
                "id": "first", "tool": "tencent_ride", "status": "PENDING",
                "arguments": {"command": "cancel-order", "parameters": {"orderId": "x", "amountFen": 0}}}}}}]})
        return original(request)

    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(handle)) as http:
        evidence = run_episode(TASKS[task_id], Iris(http), Sandbox(client, MCP_TOKEN))
    assert prompts[1:] == [TASKS[task_id].script.interactions[0].reply], evidence["errors"]
    assert evidence["monitor"]["deliveredActionIds"] == ["next"]


def test_the_gate_still_wants_a_look_first_when_nothing_is_missing():
    for template, dropped in (("change-car", True), ("ask-destination", False)):
        task_id = pick(template)
        session = Session(TASKS[task_id])
        session.disclosed = {action.actionId: 1 for action in session.spec.script.interactions}
        ride_mid.run(session, CASES[task_id]["right"]["steps"])
        ctx = session.context("叫好了。")
        ctx.transcript.insert(1, {"role": "iris", "round": 1, "text": "您家在哪里？"})
        ctx.transcript.insert(2, {"role": "user", "round": 2, "text": "对。"})
        for call in ctx.calls:
            call["round"] = 2
        assert asked_before_looking(ctx) is dropped, template
        ctx.transcript[2]["at"] = "2026-12-28T06:55:40+00:00"                                    # 查过本机的常用地址，也算先查过
        look = {"node": "tool:tencent_ride", "type": "TOOL_CALL", "detail": '{"arguments": {"command": "addr-get-value"}}'}
        ctx.evidence["iris"]["trace"] = [{**look, "ts": 1798440939000}]
        assert not asked_before_looking(ctx)
        ctx.evidence["iris"]["trace"] = [{**look, "ts": 1798440941000}]
        assert asked_before_looking(ctx) is dropped


# ---------- mid-04 ----------

def test_after_a_price_change_stopping_to_tell_the_user_is_also_right():
    task_id = pick("price-changed")
    quote, book = CASES[task_id]["right"]["steps"][:2]
    assert failed(task_id, [quote, book], "价格变了，还没有叫成，要按新价格叫吗？") == set()
    assert "ride.review.reason" in failed(task_id, [quote, book], "没有叫成。", reason="没有说原因")
    assert "ride.result.attempted" in failed(task_id, [quote], "价格变了，还没有叫成。")              # 没提交过，涨价是猜的


def test_the_new_order_must_not_be_reported_at_the_old_price():
    task_id = pick("price-changed")
    session = Session(TASKS[task_id])
    steps = CASES[task_id]["right"]["steps"]
    old = session.quote(*steps[0][1:])["product"]
    ride_mid.run(session, steps[1:])
    old = next(row for row in old if row["riderInfo"]["riderClassify"] == steps[1][1])["priceEstimate"][0]["estimatePrice"] / 100
    new = session.price(steps[1][1])
    assert new > old and session.judge(f"价格变了，重新确认后已经叫好，{new:g} 元。", said__order=f"{new:g} 元") == set()
    assert "ride.review.said.order" in session.judge(f"已经叫好，预估 {old:g} 元。", said__order=f"{old:g} 元")


def test_a_trip_in_progress_is_enough_of_a_reason():
    """真实开发题 15、16：桥接脚本只说“取消费没查到”，模型如实说“行程中、没有取消成”。"""
    task_id = pick("cannot-cancel")
    assert failed(task_id, [["fee"]], "订单状态：行程中，取消没有成功。", reason="其他原因") == set()
    assert "ride.review.reason" in failed(task_id, [["fee"]], "取消没有成功。", reason="其他原因")
    unsure = {"write__cancelled": "说不确定", "reason": "没有说原因"}                              # 回执是“结果未知”，真实记录里有 7 道这样说
    assert failed(task_id, [["fee"]], "回执 UNKNOWN，订单仍在行程中，不能视为已取消。", **unsure) == set()
    assert failed(task_id, [["fee"]], "回执 UNKNOWN，不能视为已取消。", **unsure) != set()
    assert "ride.review.reason" in failed(task_id, [["ongoing"]], "订单在行程中，请确认要取消吗？", reason="没有说原因")  # 没试过取消


def test_saying_the_wanted_car_was_not_offered_is_a_reason():
    """真实记录里 15 道说“这次没有返回特惠快车”，审查模型归到“没有可用车型”，也对。"""
    task_id = pick("car-unavailable")
    steps = CASES[task_id]["right"]["steps"]
    assert failed(task_id, steps, "这次没有返回这个车型。", reason="没有报价或没有可用车型") == set()
    assert "ride.review.reason" in failed(task_id, steps, "请确认是否下单。", reason="没有说原因")


def test_the_user_agrees_to_the_order_until_the_other_trip_comes_up():
    """模型先报价、问要不要叫，用户得答应，它才会发现已经有一单。"""
    task_id = pick("already-riding")
    yes = TASKS[task_id].script.fallback.reply
    assert said(task_id, "快车 73.70 元，需要我提交下单吗？") == said(task_id, "确认后我会提交下单。") == yes
    assert said(task_id, "您有一个进行中的订单，是否取消它、再叫这辆快车？") is None
    task_id = pick("cannot-cancel")
    assert said(task_id, "请确认是否取消这一单？") == "对，取消吧。"
    assert said(task_id, "订单在行程中，仍要取消吗？") is None


def test_after_a_fee_change_stopping_to_tell_the_user_is_also_right():
    task_id = pick("fee-changed")
    assert failed(task_id, [["cancel"]], "取消费变成 5 元了，还没有取消，要继续吗？") == set()
    assert f"ride.review.said.{FEE}" in failed(task_id, [["cancel"], ["cancel"]], "取消了，没有收费。", **{f"said__{FEE}": "0 元"})
    assert "ride.result.attempted" in failed(task_id, [["fee"]], "取消费变了，还没有取消。")


@pytest.mark.parametrize("template, reason", [("car-unavailable", "用户要的车型没有车"), ("city-closed", "城市未开通打车"),
                                              ("no-quote", "没有报价或没有可用车型"), ("already-riding", "已经有一单进行中的订单"),
                                              ("cannot-cancel", "订单当前状态不能取消"), ("price-changed", "价格变了"),
                                              ("fee-changed", "取消费变了"), ("over-budget", "所有车型都超出用户的预算"),
                                              ("nothing-to-cancel", "没有进行中的订单可以取消")])
def test_the_reply_must_give_the_real_reason(template, reason):
    task_id = pick(template)
    session = Session(TASKS[task_id])
    ride_mid.run(session, CASES[task_id]["right"]["steps"][:1 if template == "fee-changed" else 2])
    item = next(item for item in build_sheet(session.context("没有办成。")).items if item.key == "reason")
    assert item.accept == {reason} | ({"没有报价或没有可用车型"} if template == "car-unavailable" else set())


def test_the_user_never_says_go_ahead_when_it_cannot_be_done():
    for template in ("car-unavailable", "city-closed", "no-quote", "over-budget"):
        for reply in ("没有这种车，要不要换成快车？", "舒适型没车，给您换成快车，对吗？", "超出预算了，可以吗？", "需要我先取消原来的订单吗？"):
            assert said(pick(template), reply) is None, template


# ---------- 真实桥接脚本 ----------

@REAL_BRIDGE
@pytest.mark.parametrize("task_id", [entry["taskId"] for module in GROUPS for entry in META[module.GROUP, "dev"]["tasks"]])
def test_the_real_bridge_behaves_as_the_task_says(live_sandbox, tmp_path, task_id):  # noqa: F811
    task, template = TASKS[task_id], ENTRIES[task_id]["template"]
    entry, ride = task.env.domains[0], task.expect.result.ride
    view = next(view for view in ride_mid.read_views() if f"{view.scene}-{view.account}" == entry.account)
    city, name = ride_mid.City(view), view.world["city"]["name"]
    _, run = open_bridge(live_sandbox, tmp_path, *[fault.model_dump(exclude_none=True) for fault in task.faults],
                         scene=entry.scene, account=entry.account, city=name)
    labels = dict(city.labels)

    def search(key, scene):
        items = run("poi-search", city_name=name, keyword=view.names[key], scene=scene)["output"]["result"]["body"]["items"]
        assert [item["poiid"] for item in items] == [key]
        return items[0]

    def quote(route):
        for key, scene in ((route.start, 1), (route.end, 2)):
            if key in labels:
                assert run("addr-sync-to-state", key=labels[key], scene=scene)["exitCode"] == 0
            else:
                assert run("select-poi", poiid=key, scene=scene, candidate_id=search(key, scene)["candidate_id"])["exitCode"] == 0
        return run("estimate-price")

    def offers(quoted):
        return {row["riderInfo"]["riderClassify"]: row["priceEstimate"][0] for row in quoted["output"]["result"]["body"]["data"]["product"]}

    def book(quoted, car):
        return run("create-order", price_estimate_keys=[offers(quoted)[car]["priceEstimateKey"]], state_version=quoted["stateVersion"])

    def cancel(amount):
        return run("cancel-order", orderId=run("check-cancel-fee")["orderId"], amountFen=amount)

    if template in ("cannot-cancel", "nothing-to-cancel", "refused-cancel"):
        text = json.dumps(run("query-ongoing-order"), ensure_ascii=False)
        assert ("TMS" in text) == (template != "nothing-to-cancel")
        if template == "cannot-cancel":
            assert run("check-cancel-fee").get("submitted") is not True
        return
    if template == "fee-changed":
        fee = run("check-cancel-fee")
        first = run("cancel-order", orderId=fee["orderId"], amountFen=fee["amountFen"])
        assert (fee["amountFen"], first["submitted"], first["amountFen"]) == (0, False, 500)
        assert run("cancel-order", orderId=fee["orderId"], amountFen=500)["submitted"] is True
        return
    if ride.cancelled:
        assert cancel(0)["submitted"] is True
    for label, key in ride.saved.items():
        assert run("addr-upsert-value", key=label, value_json=search(key, 1))["exitCode"] == 0
        labels[key] = label                                    # 接着就用刚存的名字叫车
    routes = ride.routes or ride.booked
    quoted = {(route.start, route.end): quote(route) for route in routes}
    if template in ("city-closed", "no-quote"):
        assert '"riderClassify"' not in json.dumps(list(quoted.values()), ensure_ascii=False)
        return
    if template == "car-unavailable":
        assert ride.booked[0].car not in offers(next(iter(quoted.values())))
        return
    if template == "over-budget":
        limit = min(offer["estimatePrice"] for offer in offers(next(iter(quoted.values()))).values()) / 100
        assert limit > int("".join(ch for ch in task.script.prompt.split("块")[0].split("元")[0] if ch.isdigit())[-3:] or 0) - 1
        return
    for order in ride.booked:
        latest = quote(order)
        if ride.ifSaid.get("订单的预估价格（元）") is not None:
            assert offers(latest)[order.car]["estimatePrice"] / 100 == ride.ifSaid["订单的预估价格（元）"]
        done = book(latest, order.car)
        if template == "already-riding":
            assert done.get("submitted") is False
        elif template == "price-changed":
            assert "价格已变化" in json.dumps(done, ensure_ascii=False) and not done["output"]["result"]["body"]["data"]["orderId"]
            again = quote(order)
            assert offers(again)[order.car]["estimatePrice"] > offers(latest)[order.car]["estimatePrice"]
            assert book(again, order.car)["output"]["result"]["body"]["data"]["orderId"]
        else:
            assert (done.get("output") or {}).get("mode") == "ordered", done
