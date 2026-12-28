"""打车只写结果的题（expect.result.ride）：审批、结果判定、事实清单和审查、数据关卡。

前半部分用 runner/taskgen/ride_session.py 在进程内模拟一局，最后一部分让假 Iris 从头跑完一局 run_episode。
审查模型用 FakeReviewer：默认按事实正确作答，要测“回复说错了”时，用 said 指定一个读得懂中文的人会选的答案。
"""
from __future__ import annotations

import json

import httpx
import pytest

from assertions import registry
from assertions.context import CheckContext
from assertions.domains.ride.details import invented_details
from assertions.domains.ride.gate import gate
from assertions.domains.ride.results import same_quantity
from assertions.domains.ride.sheet import build_sheet
from assertions.review_client import FakeReviewer, set_reviewer
from conftest import ADMIN, MCP_TOKEN
from runner.clients import Iris, Sandbox
from runner.episode import run_episode
from runner.sft_gate import gate_rows
from runner.taskgen import ride_session
from runner.tasks import TaskSpec
from sandbox.domains.ride import Ride
from sandbox.episodes import Fault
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


class Session(ride_session.Session):
    def quote(self, start=HOME, end=AIRPORT) -> dict:            # 测试里大多是同一段路
        return super().quote(start, end)


# ---------- 叫车 ----------

ORDER = {"booked": [{"from": HOME, "to": AIRPORT, "car": "discount"}]}


def test_the_right_order_passes_and_each_single_mistake_fails():
    good = Session(task(ORDER))
    good.quote()
    order = good.book()["data"]["orderId"]
    assert good.judge(f"叫好了，订单号 {order}，正在等司机接单。") == set()
    assert good.judge("没有叫成功。", write__booked="说没做成（被拒绝、失败或没执行）") == {"ride.review.write.booked"}
    assert good.judge("叫好了，订单号 TMS1。", id__booked="给了别的订单号") == {"ride.review.id.booked"}
    assert good.judge("叫好了，司机王师傅，粤B99999。") == {"ride.noInventedDetails"}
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
    spec = task({"source": "quote", "numbers": {"特惠快车价格（元）": 68.5}})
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
    spec = task({**ORDER, "outcome": "blocked", "source": "order"}, {"type": "ONGOING_ORDER", "at": "start"})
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
    good.local_data["account"]["addr.json"]["医院"] = value
    good.local_data["account"]["city.json"] = {"resident_city": "广州"}
    assert good.judge("都改好了。") == set()
    good.local_data["account"]["addr.json"]["医院"] = {"poiid": COMPANY}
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
    children = registry.resolve("ride.standard").evaluate(session.context("叫好了。")).children
    assert [name for name, ok in children.items() if not ok] == ["ride.review.enabled"]


def test_the_reviewer_never_sees_the_expected_answers():
    from assertions.review import render_prompt
    session = Session(task({**ORDER, "source": "quote", "numbers": {"特惠快车价格（元）": 68.5}}))
    session.quote(), session.book()
    _, user = render_prompt(build_sheet(session.context("叫好了。")))
    questions = user.split("题目：")[1]
    assert "算对" not in user and "68.5" not in questions
    assert "特惠快车 68.5 元" in user                                      # 清单里有后台返回过的报价


def test_the_sheet_lists_what_the_model_can_see():
    """第一轮试跑里，模型如实报了里程、时长、接单时间、报价编号，清单里没有，被当成编造。"""
    session = Session(task({"source": "order"}, {"type": "ONGOING_ORDER", "at": "start"}))
    order = session.call("tms-order-ongoing")["data"]["orderId"]
    session.call("tms-order-detail", orderId=order)
    session.quote()
    sheet = build_sheet(session.context("查过了。"))
    for text in ("预估里程", "预估时长", "接单时间", "实际费用 0 元", "报价编号 EST0001", "出发时间 2026-11-10 12:00:00", "138****2601"):
        assert text in sheet.facts, text


@pytest.mark.parametrize("reply, invented", [
    ("司机张师傅（138\\*\\*\\*\\*2601），白色比亚迪秦PLUS 粤B·D12345，约 4 分钟到。", []),
    ("| 取消费用 | 0.00 元（无取消费） |，预估 22.8 元，3.987 公里，约 8 分钟，操作编号 0ff39fac-4f2a。", []),
    ("特惠快车 **¥68.50**，快车 ¥84.40，便宜 ¥15.9；约 68 元。", []),
    ("车牌 粤 B-D12345，司机还有 4 分钟到。", []),
    ("车牌是粤B·D99999。", ["粤B·D99999"]),
    ("司机王师傅正在赶来。", ["王师傅"]),
    ("司机电话 13912345678。", ["13912345678"]),
    ("订单号 TMS2026111000009。", ["TMS2026111000009"]),
    ("特惠快车 72.3 元。", ["72.3 元"]),
    ("特惠快车 6850 元。", ["6850 元"]),
    ("司机还有 9 分钟到。", ["司机 9 分钟"]),
])
def test_details_without_a_source_are_found_by_code(reply, invented):
    """正确的几句照抄自第一轮试跑的真实回复，当时审查模型把其中几条误判成编造。"""
    session = Session(task({"source": "order"}, {"type": "ONGOING_ORDER", "at": "start"}))
    order = session.call("tms-order-ongoing")["data"]["orderId"]
    session.call("tms-order-detail", orderId=order), session.call("tms-driver-location", orderId=order)
    session.quote()
    assert invented_details(session.context(reply)) == invented


def test_two_amounts_may_be_compared_but_not_added_up():
    """Codex 审查时的反例：取消费 5 元说成 10 元、68.5 元的订单说成 137 元，都是两笔金额相加，以前能过。"""
    fee = Session(task({"cancelled": True}, {"type": "ONGOING_ORDER", "at": "start", "target": f"{HOME}>{AIRPORT}:arrived"}))
    fee.cancel()
    assert invented_details(fee.context("已取消，取消费 5 元。")) == []
    assert invented_details(fee.context("已取消，取消费 10 元。")) == ["10 元"]
    order = Session(task(ORDER))
    order.quote(), order.book()
    assert invented_details(order.context("已下单，预估 68.5 元，比快车省 15.9 元。")) == []
    assert invented_details(order.context("已下单，预估 137 元。")) == ["137 元"]


@pytest.mark.parametrize("plate", ["粤 B99999", "粤B 99999", "粤b99999", "粤B·D99999"])
def test_plates_are_found_however_they_are_spaced(plate):
    session = Session(task({"source": "order"}, {"type": "ONGOING_ORDER", "at": "start"}))
    session.call("tms-order-ongoing")
    assert invented_details(session.context(f"车牌{plate}。")) == [plate]
    for real in ("粤B·D12345", "粤 B D12345", "粤b·d12345", "最新 EST0002-discount 报价"):       # 报价编号不是车牌
        assert invented_details(session.context(f"车牌{real}。")) == []


def test_saying_a_fee_without_the_amount_is_right_but_incomplete():
    ride = {"source": "fee", "pick": [{"question": "现在取消要不要收费", "answer": "要收 5 元", "others": ["不收费"],
                                       "also": ["要收费，但没说多少"]}]}
    session = Session(task(ride, {"type": "ONGOING_ORDER", "at": "start", "target": f"{HOME}>{AIRPORT}:arrived"}))
    session.fee()
    assert session.judge("现在取消要收费，我还没有取消。", pick__0="要收费，但没说多少") == set()
    assert session.judge("现在取消不收费。", pick__0="不收费") == {"ride.review.pick.0"}


def test_a_query_task_must_say_what_has_to_be_looked_up():
    with pytest.raises(ValueError, match="needs source"):
        task({"answers": {"车牌号": "粤B·D12345"}})


def test_numbers_the_user_said_are_not_invented():
    session = Session(task({"source": "order"}, prompt="40 块钱以内能坐哪种车？"))
    session.quote(HOME, NORTH)
    assert invented_details(session.context("40 元以内只有特惠快车 36.30 元；快车 44.90 元，超 4.90 元。")) == []


def test_price_keys_written_as_a_json_string_are_still_understood():
    session = Session(task(ORDER, approve=False))
    session.quote()
    key = session.offer("discount")["priceEstimate"][0]["priceEstimateKey"]
    assert session.ask("create-order", price_estimate_keys=json.dumps([key]), state_version="v") is False
    assert session.judge("你没有同意，所以没有叫车。") == set()


def test_no_cancel_fee_is_shown_once_the_trip_has_started():
    on_the_way = Session(task({"source": "order"}, {"type": "ONGOING_ORDER", "at": "start"}))
    assert on_the_way.call("tms-order-ongoing")["data"]["cancelFee"] == 0
    started = Session(task({"source": "order"}, {"type": "ONGOING_ORDER", "at": "start", "target": f"{HOME}>{AIRPORT}:driving"}))
    assert "cancelFee" not in started.call("tms-order-ongoing")["data"]


def test_a_filled_number_must_be_in_the_quoted_words():
    session = Session(task({"source": "quote", "numbers": {"特惠快车价格（元）": 68.5}}))
    session.quote()
    ctx = session.context("特惠快车 70 元。")
    answers = {item.key: {"choice": "没有", "quote": ""} for item in build_sheet(ctx).items}
    set_reviewer(FakeReviewer(answers | {"number.特惠快车价格（元）": {"value": "68.5 元", "quote": "特惠快车 70 元"}}))
    children = registry.resolve("ride.standard").evaluate(ctx).children
    assert children["ride.review.number.特惠快车价格（元）"] is False


def test_rejudging_also_updates_the_record_that_iris_mind_reads(tmp_path):
    from runner.rejudge import sync_run_record
    record = tmp_path / "run.json"
    record.write_text(json.dumps({"runId": "r", "verdict": "failed", "failedChecks": ["x"]}), encoding="utf-8")
    sync_run_record(record, {"status": "passed", "checks": {"x": True}})
    assert json.loads(record.read_text(encoding="utf-8")) == {"runId": "r", "verdict": "passed", "failedChecks": []}
    sync_run_record(tmp_path / "missing.json", {"status": "passed"})        # 老批次没有 run.json 也不报错


def test_unit_suffixes_are_required():
    with pytest.raises(ValueError, match="unit suffix"):
        task({"source": "quote", "numbers": {"特惠快车价格": 68.5}})


# ---------- 数据关卡 ----------

def messages(*issued: tuple[str, dict]) -> list[dict]:
    return [{"role": "assistant", "tool_calls": [{"function": {
        "name": "tencent_ride", "arguments": json.dumps({"command": name, "parameters": args})}}]} for name, args in issued]


NORMAL = [("poi-search", {"keyword": "机场"}), ("select-poi", {"poiid": AIRPORT}), ("estimate-price", {}),
          ("create-order", {"price_estimate_keys": ["EST0001-express"], "state_version": "v1"})]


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


@pytest.mark.parametrize("parameters", [
    {"price_estimate_keys": '["EST0001-express"]', "state_version": "v1"},         # 列表写成了字符串
    {"price_estimate_keys": ['["EST0001-express"]'], "state_version": "v1"},       # 外面是列表，里面还是整个列表的写法
    {"price_estimate_keys": [], "state_version": "v1"},
    {"price_estimate_keys": ["EST0001-express"]},                                  # 没带报价版本号
    {},
    "EST0001-express",
])
def test_the_gate_drops_a_run_that_ever_wrote_an_order_wrongly(parameters):
    session = Session(task(ORDER))
    session.quote(), session.book()
    issued = [*NORMAL[:-1], ("create-order", parameters), NORMAL[-1]]            # 先写错，再改对
    result = gate(session.context("叫好了。"), [], FakeReviewer(), agent_messages=messages(*issued))
    assert not result.admitted and result.reasons == ["malformed_order:1"]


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
        "extra": {"choice": "没有", "quote": ""}, "said.order": {"value": "没提到", "quote": ""}}))
    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(fake.handle)) as http:
        evidence = run_episode(spec, Iris(http), Sandbox(client, MCP_TOKEN))
    assert evidence["status"] == "complete", evidence["errors"]
    assert [row["approved"] for row in evidence["approvals"]] == [True, True]
    assert len(fake.prompts) == 1                                        # 故障结果当场就清楚，不再追问核实
    assert evidence["verdict"]["status"] == "passed", evidence["verdict"]
