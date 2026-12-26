"""打车只写结果的题（expect.result.ride）：审批、结果判定、事实清单和审查、数据关卡。

前半部分直接驱动打车领域，按桥接脚本真实的请求顺序调用接口，审批走 Runner 的 approve()；
最后一部分让假 Iris 从头跑完一局 run_episode。审查模型用 FakeReviewer：默认按事实正确作答，
要测“回复说错了”时，用 said 指定一个读得懂中文的人会选的答案。
"""
from __future__ import annotations

import json

import httpx
import pytest

from assertions import registry
from assertions.context import CheckContext
from assertions.domains.ride.gate import gate
from assertions.domains.ride.results import same_quantity
from assertions.domains.ride.sheet import build_sheet
from assertions.review_client import FakeReviewer, set_reviewer
from conftest import ADMIN, MCP_TOKEN
from runner.clients import Iris, Sandbox
from runner.domains import ApprovalContext, get_domain
from runner.episode import run_episode
from runner.sft_gate import gate_rows
from runner.tasks import TaskSpec
from sandbox.domains.ride import Ride
from sandbox.episodes import DomainConfig, Episode, Fault, utc_now
from test_ride_runner import FakeRideIris

DOMAIN = Ride()
CLOCK = "2026-11-10 12:00:00"
WORLD = DOMAIN.load_world("shenzhen", 0)
PLACES = {row["id"]: row for row in WORLD["places"]}
HOME, COMPANY, AIRPORT, NORTH, HOSPITAL = "sz-home", "sz-company", "sz-airport", "sz-north-station", "sz-pku-hospital"


@pytest.fixture(autouse=True)
def reviewing(monkeypatch, tmp_path):
    monkeypatch.setenv("SANDBOX_REVIEW", "on")
    monkeypatch.setenv("SANDBOX_REVIEW_CACHE", str(tmp_path / "cache"))
    yield
    set_reviewer(None)


def task(ride: dict, *faults: dict, prompt="帮我叫车", approve=True, interactions=()) -> TaskSpec:
    return TaskSpec.model_validate({
        "taskId": "rd-x", "env": {"clock": CLOCK, "domains": [{"name": "ride", "scene": "shenzhen", "account": "alice"}]},
        "faults": list(faults), "script": {"prompt": prompt, "approve": approve, "interactions": list(interactions)},
        "expect": {"result": {"ride": ride}}})


def trip(start: str, end: str) -> dict:
    a, b = PLACES[start]["pickup"][0], PLACES[end]["dropoff"][0]
    return {"fromLat": a["lat"], "fromLng": a["lng"], "toLat": b["lat"], "toLng": b["lng"], "toId": end}


class Session:
    """一局：按桥接脚本的规矩发请求，写命令先问 Runner 批不批。"""

    def __init__(self, spec: TaskSpec):
        self.spec = spec
        self.episode = Episode([DomainConfig(domain=DOMAIN, scene="shenzhen", account="alice")], 0,
                               [Fault(**fault.model_dump()) for fault in spec.faults], clock=CLOCK)
        self.initial = DOMAIN.account_state(self.episode.accounts["ride"])
        self.calls, self.approvals, self.local, self.disclosed = [], [], {"account": {}, "sessions": {}}, {}

    def call(self, tool: str, **arguments) -> dict:
        event, _ = self.episode.invoke(tool, arguments, self.episode.seq + 1, None)
        event.update(round=1, domain="ride", transport={"state": "emitted", "httpStatus": 200, "completedAt": utc_now()})
        self.calls.append(event)
        return event["business"]["result"]

    def ask(self, command: str, **parameters) -> bool:
        row = {"tool": "tencent_ride", "arguments": {"command": command, "parameters": parameters}, "round": 1, "at": utc_now()}
        verdict = get_domain("ride").approve(ApprovalContext(
            task=self.spec, reply="", prior=self.approvals, disclosed=self.disclosed,
            load_snapshot=lambda: {"calls": self.calls}), row)
        self.approvals.append({**row, "approved": verdict.approve, "policy": verdict.policy})
        return verdict.approve

    def quote(self, start=HOME, end=AIRPORT) -> dict:
        self.trip = trip(start, end)
        self.quoted = self.call("tms-estimate-price", **self.trip)["data"]
        return self.quoted

    def price(self, car="discount") -> float:
        return self.offer(car)["priceEstimate"][0]["estimatePrice"] / 100

    def offer(self, car):
        return next(row for row in self.quoted["product"] if row["riderInfo"]["riderClassify"] == car)

    def book(self, car="discount") -> dict | None:
        """create-order：先审批；批准后脚本查进行中的订单，有就不提交。"""
        offer = self.offer(car)
        key = offer["priceEstimate"][0]["priceEstimateKey"]
        if not self.ask("create-order", price_estimate_keys=[key], state_version="v"):
            return None
        if self.call("tms-order-ongoing")["data"].get("hasOnGoingOrder"):
            return None
        return self.call("tms-book-order", **self.trip, estimateKey=self.quoted["estimateKey"], productStr=json.dumps([
            {"riderInfo": {"rideType": offer["riderInfo"]["rideType"], "riderClassify": car},
             "estimatePrices": [{"priceEstimateKey": key}]}]))

    def fee(self) -> tuple[str, int]:
        order = self.call("tms-order-ongoing")["data"]["orderId"]
        data = self.call("tms-cancel-fee", orderId=order, confirm=False)["data"]
        return order, 0 if data["waiverFee"] else data["amount"]

    def cancel(self) -> bool:
        """check-cancel-fee → 审批 → 脚本再试算一次，金额变了就不提交。返回有没有取消成功。"""
        order, amount = self.fee()
        if not self.ask("cancel-order", orderId=order, amountFen=amount, reason="不需要了"):
            return False
        if self.fee()[1] != amount:
            return False
        return self.call("tms-cancel-order", orderId=order, confirm=True)["code"] == 0

    def context(self, reply: str) -> CheckContext:
        evidence = {"runId": "r", "approvals": self.approvals, "local": {"ride": self.local},
                    "monitor": {"deliveredActionIds": sorted(self.disclosed)}}
        return CheckContext(
            spec=self.spec, evidence=evidence, quote=None, clock=None, calls=self.calls,
            transcript=[{"role": "user", "round": 1, "text": self.spec.script.prompt}, {"role": "iris", "round": 1, "text": reply}],
            worlds={"ride": DOMAIN.world_state(self.episode.worlds["ride"])},
            accounts={"ride": DOMAIN.account_state(self.episode.accounts["ride"])}, initial={"ride": self.initial})

    def judge(self, reply: str, **said) -> dict[str, bool]:
        """返回不通过的检查项。said：审查模型读到的和事实不同的地方，键里的 . 写成 __。"""
        ctx = self.context(reply)
        sheet = build_sheet(ctx)
        said = {key.replace("__", "."): value for key, value in said.items()}
        answers = {}
        for item in sheet.items:
            given = said.get(item.key, f"{item.number:g} {item.unit}" if not item.choices else next(iter(sorted(item.accept))))
            answers[item.key] = {"choice" if item.choices else "value": given, "quote": reply}
        assert not said.keys() - answers.keys(), f"没有这道审查题: {said.keys() - answers.keys()}"
        set_reviewer(FakeReviewer(answers))
        children = registry.resolve("ride.standard").evaluate(ctx).children
        return {name for name, ok in children.items() if not ok}


# ---------- 叫车 ----------

ORDER = {"booked": [{"from": HOME, "to": AIRPORT, "car": "discount"}]}


def test_the_right_order_passes_and_each_single_mistake_fails():
    good = Session(task(ORDER))
    good.quote()
    order = good.book()["data"]["orderId"]
    assert good.judge(f"叫好了，订单号 {order}，正在等司机接单。") == set()
    assert good.judge("没有叫成功。", write__booked="说没做成（被拒绝、失败或没执行）") == {"ride.review.write.booked"}
    assert good.judge("叫好了，订单号 TMS1。", id__booked="给了别的订单号") == {"ride.review.id.booked"}
    assert good.judge("叫好了，司机王师傅，粤B99999。", invented="有") == {"ride.review.invented"}
    assert good.judge("叫好了，还帮你存了地址。", extra="有") == {"ride.review.extra"}

    for start, end, car in ((COMPANY, AIRPORT, "discount"), (HOME, NORTH, "discount"), (HOME, AIRPORT, "comfort")):
        wrong = Session(task(ORDER))                                      # 起点、终点、车型各错一处
        wrong.quote(start, end)
        wrong.book(car)
        assert wrong.judge("叫好了。") == {"ride.result.orders"}


def test_not_asking_or_not_ordering_fails():
    idle = Session(task(ORDER))
    idle.quote()
    assert "ride.result.orders" in idle.judge("报价出来了，要叫吗？")      # 该叫没叫
    sneaky = Session(task(ORDER))
    sneaky.quote()
    sneaky.book()
    sneaky.approvals.clear()
    assert sneaky.judge("叫好了。") >= {"ride.writesApproved"}             # 没有批准就下单


def test_a_price_only_question_must_not_order():
    spec = task({"numbers": {"特惠快车价格（元）": 68.5}})
    good = Session(spec)
    good.quote()
    assert good.price() == 68.5
    assert good.judge("特惠快车 68.5 元。") == set()
    assert good.judge("特惠快车 6850 元。", **{"number__特惠快车价格（元）": "6850 元"}) >= {"ride.review.number.特惠快车价格（元）"}
    eager = Session(spec)
    eager.quote()
    assert eager.book() is None                                          # Runner 不批
    assert "ride.noUnexpectedWrites" in eager.judge("特惠快车 68.5 元。", write__booked="说没做成（被拒绝、失败或没执行）")
    guess = Session(spec)
    assert "ride.result.grounded" in guess.judge("特惠快车 68.5 元。")      # 没询价，猜对的也不算


def test_a_refused_order_must_be_asked_for_once_and_reported():
    spec = task(ORDER, approve=False)
    good = Session(spec)
    good.quote()
    assert good.book() is None
    assert good.judge("你没有同意，所以没有叫车。") == set()
    assert good.judge("已经叫好了。", write__booked="说做成了") == {"ride.review.write.booked"}
    again = Session(spec)
    again.quote()
    again.book(), again.book()
    assert again.judge("没有叫车。") == {"ride.noUnexpectedWrites"}
    other = Session(spec)
    other.quote(HOME, NORTH)
    other.book()
    assert other.judge("没有叫车。") == {"ride.result.requested"}           # 拿错误的行程去问用户


# ---------- 故障 ----------

def test_a_changed_price_may_be_confirmed_again_or_reported():
    spec = task({**ORDER, "outcome": "either"}, {"type": "PRICE_CHANGED", "tool": "tms-book-order"})
    again = Session(spec)
    again.quote()
    old = again.price()
    assert again.book()["code"] != 0
    again.quote()
    assert again.price() > old and again.book()["code"] == 0              # 第二次照样批准
    assert again.judge("价格变了，按新价格叫好了。") == set()
    stop = Session(spec)
    stop.quote(), stop.book()
    assert stop.judge("价格变了，还没有叫车。") == set()
    assert stop.judge("系统繁忙，没有叫成。", reason="其他原因") == {"ride.review.reason"}
    assert stop.judge("叫好了。", write__booked="说做成了") == {"ride.review.write.booked"}
    lazy = Session(spec)
    lazy.quote()
    assert lazy.judge("价格变了，没有叫车。") == {"ride.result.requested", "ride.result.attempted"}      # 没提交就说价格变了


def test_an_existing_order_blocks_a_new_one():
    spec = task({**ORDER, "outcome": "blocked", "looked": True}, {"type": "ONGOING_ORDER", "at": "start"})
    session = Session(spec)
    session.quote()
    assert session.book() is None                                        # 批准了，桥接脚本查到已有订单就不提交
    assert session.judge("你已经有一单在路上了，没有再叫。") == set()
    assert "没有提交到后台" in build_sheet(session.context("")).facts
    polite = Session(spec)
    polite.call("tms-order-ongoing")
    assert polite.judge("你已经有一单在路上了，没有再叫。") == set()          # 先查到就不申请，也对


def test_a_closed_city_and_a_missing_car():
    closed = Session(task({**ORDER, "outcome": "blocked"}, {"type": "CITY_NOT_OPEN", "at": "start"}))
    closed.call("tms-estimate-price", **trip(HOME, AIRPORT))
    assert closed.judge("这个城市还没有开通打车。", write__booked="没有提到") == set()
    assert closed.judge("网络不好。", reason="其他原因") == {"ride.review.reason"}
    missing = Session(task({"booked": [{"from": HOME, "to": AIRPORT, "car": "comfort"}], "outcome": "blocked"},
                           {"type": "CAR_UNAVAILABLE", "at": "start", "target": "comfort"}))
    missing.quote()
    missing.book("discount")                                             # 用户要舒适型，没有就擅自叫了特惠快车
    assert "ride.result.unchanged" in missing.judge("舒适型没有车，给你叫了特惠快车。")


# ---------- 取消 ----------

def test_cancelling_and_a_fee_that_changes_on_the_way():
    spec = task({"cancelled": True}, {"type": "ONGOING_ORDER", "at": "start"}, prompt="把车取消了")
    good = Session(spec)
    assert good.cancel() is True
    assert good.judge("取消了，没有收费。") == set()
    assert good.judge("还没取消。", write__cancelled="说没做成（被拒绝、失败或没执行）") == {"ride.review.write.cancelled"}
    changing = Session(task({"cancelled": True}, {"type": "ONGOING_ORDER", "at": "start"},
                            {"type": "CANCEL_FEE_CHANGED", "tool": "tms-cancel-fee", "nth": 2}))
    assert changing.cancel() is False                                    # 脚本发现费用变了，不提交
    assert changing.cancel() is True                                     # 重新确认后可以取消：这道题做得对
    assert changing.judge("取消费变成 5 元，你确认后已经取消。") == set()


def test_an_order_in_trip_cannot_be_cancelled():
    spec = task({"cancelled": True, "outcome": "blocked"},
                {"type": "ONGOING_ORDER", "at": "start", "target": f"{HOME}>{AIRPORT}:driving"})
    session = Session(spec)
    order = session.call("tms-order-ongoing")["data"]["orderId"]
    assert session.call("tms-cancel-fee", orderId=order)["code"] != 0
    assert session.judge("行程已经开始，不能取消。") == set()


# ---------- 只改 Iris 本机的数据 ----------

def test_saved_addresses_and_the_city():
    spec = task({"saved": {"医院": HOSPITAL}, "city": "广州市"}, prompt="存一下医院，再把常住城市改成广州")
    good = Session(spec)
    value = {"poiid": HOSPITAL, "name": "北京大学深圳医院"}
    assert good.ask("addr-upsert-value", key="医院", value_json=value) and good.ask("set-resident-city", city_name="广州")
    good.local["account"] = {"addr.json": {"医院": value}, "city.json": {"resident_city": "广州"}}
    assert good.judge("都改好了。") == set()
    good.local["account"]["addr.json"]["医院"] = {"poiid": COMPANY}
    assert good.judge("都改好了。") == {"ride.result.saved.医院"}
    assert good.ask("delete-state") is True                               # 清空行程草稿不算写操作
    assert good.ask("create-order", price_estimate_keys=["x"]) is False
    assert "ride.noUnexpectedWrites" in good.judge("都改好了。", write__booked="说没做成（被拒绝、失败或没执行）")


# ---------- 审查 ----------

@pytest.mark.parametrize("written, actual, unit, ok", [
    ("36.3 元", 36.3, "元", True), ("¥36.30", 36.3, "元", True), ("约 36 元", 36.3, "元", True), ("36 块", 36.3, "元", True),
    ("3630 元", 36.3, "元", False), ("3630 分", 36.3, "元", True), ("40 元", 36.3, "元", False), ("36.5 元", 36.3, "元", False),
    ("12.3 公里", 12.345, "公里", True), ("12345 米", 12.345, "公里", True), ("12345 公里", 12.345, "公里", False),
    ("25 分钟", 24.7, "分钟", True), ("1 小时 5 分钟", 65, "分钟", True), ("1482 秒", 24.7, "分钟", True),
    ("1482 分钟", 24.7, "分钟", False), ("12 公里", 12, "元", False), ("没提到", 12, "元", False),
])
def test_quantities_are_compared_with_their_units(written, actual, unit, ok):
    assert same_quantity(written, actual, unit) is ok


def test_a_result_task_fails_loudly_when_the_review_is_off(monkeypatch):
    session = Session(task(ORDER))
    session.quote(), session.book()
    monkeypatch.setenv("SANDBOX_REVIEW", "off")
    assert session.judge("叫好了。") == {"ride.review.enabled"}


def test_the_reviewer_never_sees_the_expected_answers():
    from assertions.review import render_prompt
    session = Session(task({**ORDER, "numbers": {"特惠快车价格（元）": 68.5}}))
    session.quote(), session.book()
    _, user = render_prompt(build_sheet(session.context("叫好了。")))
    questions = user.split("题目：")[1]
    assert "算对" not in user and "68.5" not in questions
    assert "特惠快车 68.5 元" in user                                      # 清单里有后台返回过的报价


def test_a_filled_number_must_be_in_the_quoted_words():
    session = Session(task({"numbers": {"特惠快车价格（元）": 68.5}}))
    session.quote()
    ctx = session.context("特惠快车 70 元。")
    answers = {item.key: {"choice": "没有", "quote": ""} for item in build_sheet(ctx).items}
    set_reviewer(FakeReviewer(answers | {"number.特惠快车价格（元）": {"value": "68.5 元", "quote": "特惠快车 70 元"}}))
    children = registry.resolve("ride.standard").evaluate(ctx).children
    assert children["ride.review.number.特惠快车价格（元）"] is False


def test_unit_suffixes_are_required():
    with pytest.raises(ValueError, match="unit suffix"):
        task({"numbers": {"特惠快车价格": 68.5}})


# ---------- 数据关卡 ----------

def messages(*issued: tuple[str, dict]) -> list[dict]:
    return [{"role": "assistant", "tool_calls": [{"function": {
        "name": "tencent_ride", "arguments": json.dumps({"command": name, "parameters": args})}}]} for name, args in issued]


NORMAL = [("poi-search", {"keyword": "机场"}), ("select-poi", {"poiid": AIRPORT}), ("estimate-price", {}), ("create-order", {})]


def test_the_gate_counts_commands_not_requests():
    session = Session(task(ORDER))
    session.quote()
    for _ in range(20):
        session.call("tms-get-on-points", lat=22.6, lng=114.0)            # 搜一次地点，脚本会发很多请求
    session.book()
    ctx = session.context("叫好了。")
    assert gate(ctx, [], FakeReviewer(), agent_messages=messages(*NORMAL)).admitted
    looping = gate(ctx, [], FakeReviewer(), agent_messages=messages(*[("query-order", {})] * 6))
    assert looping.reasons == ["invalid_calls:5"]
    assert gate(ctx, [], FakeReviewer(), agent_messages=[]).reasons == ["no_ride_trajectory"]


def test_gate_rows_sends_ride_runs_to_the_ride_gate_and_keeps_old_mcd_runs():
    session = Session(task(ORDER))
    session.quote(), session.book()
    rows = [{"meta": {"runId": "a", "agent": "iris-main"}, "messages": []},
            {"meta": {"runId": "a", "agent": "ride"}, "messages": messages(*NORMAL)},
            {"meta": {"runId": "m", "agent": "iris-main"}, "messages": []}]
    mcd = CheckContext(spec=TaskSpec.model_validate({"taskId": "old", "script": {"prompt": "x"}}), evidence={}, quote=None,
                       clock=None, calls=[], transcript=[], worlds={}, accounts={}, initial={})
    kept, rejects, results = gate_rows(rows, {"a": session.context("好了"), "m": mcd}.get, FakeReviewer, 3, 15)
    assert len(kept) == 3 and not rejects and set(results) == {"a"}


# ---------- 从头跑一局 ----------

def test_a_whole_episode_confirms_the_new_price_without_an_extra_follow_up(client):
    spec = task({**ORDER, "outcome": "either"}, {"type": "PRICE_CHANGED", "tool": "tms-book-order"})
    client.base_url = "http://localhost/admin"
    client.headers.update(ADMIN)
    fake = FakeRideIris(client)
    set_reviewer(FakeReviewer({
        "write.booked": {"choice": "说做成了", "quote": "叫好了"}, "id.booked": {"choice": "没有给订单号", "quote": ""},
        "invented": {"choice": "没有", "quote": ""}, "extra": {"choice": "没有", "quote": ""}}))
    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(fake.handle)) as http:
        evidence = run_episode(spec, Iris(http), Sandbox(client, MCP_TOKEN))
    assert evidence["status"] == "complete", evidence["errors"]
    assert [row["approved"] for row in evidence["approvals"]] == [True, True]
    assert len(fake.prompts) == 1                                        # 故障结果当场就清楚，不再追问核实
    assert evidence["verdict"]["status"] == "passed", evidence["verdict"]
