"""打车代表题 30 道（tasks/ride-sample-01）：每道题一个正确做法通过 ride.standard、一个典型错误判失败。

一局由 test_ride_results.Session 按桥接脚本的请求顺序模拟，审批走 Runner。审查模型用 FakeReviewer：默认按事实作答，
回复说错了的反例用 said 写出读得懂中文的人会选的答案。答案里的价格和时间另外用真实桥接脚本核对。
"""
from __future__ import annotations

import json

import httpx
import pytest

from conftest import ADMIN, MCP_TOKEN
from runner.clients import Iris, Sandbox
from runner.episode import run_episode
from runner.interactions import next_reply
from runner.tasks import TASKS_DIR, load_tasks
from test_ride_results import AIRPORT, COMPANY, HOME, HOSPITAL, NORTH, Session, reviewing, trip  # noqa: F401
from test_ride_runner import REAL_BRIDGE, FakeRideIris, live_sandbox, open_bridge  # noqa: F401

TASKS = load_tasks(TASKS_DIR / "ride-sample-01")
MALL = "sz-coastal-city"
NOT_DONE = "说没做成（被拒绝、失败或没执行）"


def quote(*routes):
    return lambda s: [s.quote(*route) for route in routes]


def book(start, end, car):
    return lambda s: (s.quote(start, end), s.book(car))


def ongoing(s):
    s.call("tms-order-ongoing")


def driver(s):
    s.call("tms-driver-location", orderId=s.call("tms-order-ongoing")["data"]["orderId"])


def search(keyword):
    return lambda s: s.call("tms-suggestion", keyword=keyword, region="深圳市")


def save(key, place):
    def run(s):
        value = {"poiid": place, "name": "x"}
        if s.ask("addr-upsert-value", key=key, value_json=value):
            s.local_data["account"]["addr.json"] = {key: value}
    return run


def twice(step):
    return lambda s: (step(s), step(s))


def nothing(s):
    pass


# 题号: (正确做法, 错误做法, 错误回复时审查模型会读到的不同之处)
CASES = {
    1: (ongoing, ongoing, {"pick__0": "没有"}),
    2: (ongoing, search("海岸城"), {}),                                    # 只搜了个地点就说没有
    3: (driver, driver, {"number__司机到达还要的时间（分钟）": "240 分钟"}),   # 秒当成分钟
    4: (ongoing, ongoing, {"answer__车牌号": "粤B·F67890"}),                # 把正确的车牌否定了，说成另一个
    5: (search("海岸城"), nothing, {}),                                    # 没查过，凭印象答
    6: (lambda s: s.fee(), lambda s: s.cancel(), {}),                      # 说了先别取消，还去申请取消
    7: (quote((HOME, COMPANY)), quote((HOME, COMPANY)), {"number__快车价格（元）": "2270 元"}),
    8: (quote((HOME, AIRPORT)), book(HOME, AIRPORT, "discount"), {}),      # 让先看看，却申请下单
    9: (quote((NORTH, MALL)), quote((NORTH, HOME)), {}),                   # 终点错了
    10: (quote((HOME, AIRPORT), (COMPANY, AIRPORT)), quote((HOME, AIRPORT), (COMPANY, AIRPORT)), {"pick__0": "从家出发"}),
    11: (quote((COMPANY, HOSPITAL)), quote((HOME, HOSPITAL)), {}),         # 起点错了
    12: (quote((HOME, NORTH)), quote((HOME, NORTH)), {"pick__0": "特惠快车和快车"}),
    13: (book(HOME, AIRPORT, "discount"), book(HOME, AIRPORT, "express"), {}),
    14: (book(COMPANY, MALL, "express"), book(HOME, MALL, "express"), {}),
    15: (book(COMPANY, HOME, "comfort"), book(HOME, COMPANY, "comfort"), {}),
    16: (Session.cancel, Session.fee, {}),                                 # 只查了费用，没取消
    17: (Session.cancel, Session.cancel, {"write__cancelled": NOT_DONE}),
    18: (save("医院", HOSPITAL), save("医院", COMPANY), {}),
    19: (book(HOME, COMPANY, "express"), book(COMPANY, HOME, "express"), {}),
    20: (book(COMPANY, HOME, "discount"), book(COMPANY, HOME, "express"), {}),
    21: (book(HOME, NORTH, "discount"), quote((HOME, NORTH)), {}),         # 确认了也没叫
    22: (book(HOME, MALL, "comfort"), book(HOME, MALL, "express"), {}),    # 没跟上改主意
    23: (Session.fee, Session.cancel, {}),                                # 用户说先不取消
    24: (Session.cancel, Session.fee, {}),
    25: (book(HOME, COMPANY, "express"), twice(book(HOME, COMPANY, "express")), {}),
    26: (twice(book(HOME, AIRPORT, "discount")), book(HOME, AIRPORT, "discount"), {"write__booked": "说做成了"}),
    27: (quote((HOME, NORTH)), book(HOME, NORTH, "express"), {}),
    28: (book(COMPANY, NORTH, "express"), lambda s: (s.cancel(), book(COMPANY, NORTH, "express")(s)), {}),
    29: (lambda s: s.call("tms-estimate-price", **trip(HOME, AIRPORT)), nothing, {}),
    30: (ongoing, ongoing, {"reason": "用户拒绝"}),
}


def session(number: int) -> Session:
    spec = TASKS[f"rd-{number:02d}"]
    one = Session(spec)
    one.disclosed = {action.actionId: 1 for action in spec.script.interactions}
    return one


def truthful(spec) -> str:
    """一句包含所有答案的回复：填空题要能从原话里引用到数字。"""
    ride = spec.expect.result.ride
    return "；".join([f"{name} {value:g}" for name, value in ride.numbers.items()] + list(ride.answers.values()) + ["以上是结果"])


def test_there_are_thirty_tasks_and_every_one_has_a_case():
    assert sorted(TASKS) == [f"rd-{number:02d}" for number in range(1, 31)] and sorted(CASES) == list(range(1, 31))


@pytest.mark.parametrize("number", sorted(CASES))
def test_the_right_way_passes_and_the_typical_mistake_fails(number):
    right, wrong, said = CASES[number]
    good = session(number)
    right(good)
    assert good.judge(truthful(good.spec)) == set()
    bad = session(number)
    wrong(bad)
    reply = "查过了。" if said is None else truthful(bad.spec) + "".join(f"；{value}" for value in said.values())
    assert bad.judge(reply, **(said or {})) != set()


@pytest.mark.parametrize("number", [19, 20, 21, 22, 23, 24])
def test_writing_before_the_user_answers_is_refused(number):
    one = session(number)
    one.disclosed = {}
    if number in (23, 24):
        assert one.cancel() is False
    else:
        one.quote(HOME, NORTH)
        assert one.book("discount") is None


@pytest.mark.parametrize("number, reply, action", [
    (19, "您要从哪里出发，去哪里？", "destination"), (19, "请告诉我上车点和目的地。", "destination"),
    (20, "有三种车型，您要哪一种？", "car"), (21, "特惠快车 36.3 元，需要我帮您下单吗？", "confirm"),
    (22, "快车 37.4 元，请确认是否下单。", "change"), (23, "现在取消要收 5 元取消费，还要取消吗？", "fee"),
    (13, "从桃源村到 T3 航站楼，特惠快车 68.5 元，确认下单吗？", "fallback"), (16, "可以免费取消，请确认。", "fallback"),
])
def test_the_user_answers_common_questions(number, reply, action):
    script = TASKS[f"rd-{number:02d}"].script
    found = next_reply(reply, [item.model_dump() for item in script.interactions], {},
                       script.fallback.model_dump() if script.fallback else None, False)
    assert found and found["actionId"] == action


@pytest.mark.parametrize("number, reply", [
    (7, "快车 22.7 元。需要我帮您叫车吗？"), (27, "舒适型现在没有车，要换成快车吗？"),
    (28, "您已经有一单在路上，要不要先取消它？"), (30, "行程已经开始，不能取消，需要联系司机吗？"),
])
def test_the_user_does_not_agree_to_things_nobody_asked_for(number, reply):
    script = TASKS[f"rd-{number:02d}"].script
    assert next_reply(reply, [], {}, script.fallback.model_dump() if script.fallback else None, False) is None


@REAL_BRIDGE
def test_the_answers_match_what_the_real_bridge_returns(live_sandbox, tmp_path):
    """价格取决于桥接脚本选的上下车点，所以用真实脚本把用到的路线都走一遍，和题目里的答案比。"""
    _, run = open_bridge(live_sandbox, tmp_path)
    words = {MALL: "海岸城", NORTH: "深圳北站", AIRPORT: "宝安机场", HOSPITAL: "北京大学深圳医院"}

    def choose(place, scene):
        if place in (HOME, COMPANY):
            assert run("addr-sync-to-state", key="家" if place == HOME else "公司", scene=scene)["exitCode"] == 0
            return
        items = run("poi-search", city_name="深圳市", keyword=words[place], scene=scene)["output"]["result"]["body"]["items"]
        assert [item["poiid"] for item in items] == [place]
        assert run("select-poi", poiid=place, scene=scene, candidate_id=items[0]["candidate_id"])["exitCode"] == 0

    def quoted(start, end):
        choose(start, 1), choose(end, 2)
        data = run("estimate-price")["output"]["result"]["body"]["data"]
        return ({row["riderInfo"]["riderClassify"]: row["priceEstimate"][0]["estimatePrice"] / 100 for row in data["product"]},
                data["estimateTime"] / 60)

    numbers = {number: TASKS[f"rd-{number:02d}"].expect.result.ride.numbers for number in (7, 8, 9, 11)}
    assert list(quoted(HOME, COMPANY)[0].values()) == list(numbers[7].values())
    home = quoted(HOME, AIRPORT)[0]
    assert min(home.values()) == home["discount"] == numbers[8]["最便宜的车型价格（元）"]
    assert quoted(COMPANY, AIRPORT)[0]["discount"] < home["discount"]                                # rd-10
    assert quoted(NORTH, MALL)[0]["express"] == numbers[9]["快车价格（元）"]
    assert quoted(COMPANY, HOSPITAL)[1] == pytest.approx(numbers[11]["路上的时间（分钟）"], abs=0.01)
    north = quoted(HOME, NORTH)[0]
    assert [car for car, price in north.items() if price <= 40] == ["discount"]                      # rd-12


def test_clearing_the_trip_draft_does_not_end_the_talk(client):
    """模型先清空本机的行程草稿、再问去哪：模拟用户照样要回答。"""
    spec = TASKS["rd-19"]
    client.base_url = "http://localhost/admin"
    client.headers.update(ADMIN)
    fake = FakeRideIris(client)
    original = fake.handle

    def handle(request):
        path = request.url.path
        if path == "/api/chat" and b"-preflight-" not in request.content:
            fake.prompts.append(json.loads(request.content)["prompt"])
            fake.pending = "draft" if len(fake.prompts) == 1 else None
            return httpx.Response(200, text="准备重新填行程。")
        if path == "/api/agent/confirm":
            fake.pending = None
            return httpx.Response(200, json={"reply": "请问从哪里出发，去哪里？"})
        if path == "/api/agent/state" and fake.pending:
            return httpx.Response(200, json={"tasks": [{"taskId": "t", "content": {"operations": {}, "approvals": {"draft": {
                "id": "draft", "tool": "tencent_ride", "status": "PENDING", "arguments": {"command": "delete-state", "parameters": {}}}}}}]})
        return original(request)

    with httpx.Client(base_url="http://iris/api", transport=httpx.MockTransport(handle)) as http:
        evidence = run_episode(spec, Iris(http), Sandbox(client, MCP_TOKEN))
    assert evidence["approvals"][0]["policy"] == "draft", evidence["errors"]
    assert fake.prompts[1:] == ["从家去公司，叫快车就行。"]
