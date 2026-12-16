"""微博题照麦当劳的结构写：只写 expect.result（call、facts），不写 expect.calls。

题目取自《微博代表题30道（草稿）》，答案按 daily 世界、alice 账户写死在题目里，和麦当劳一样。
调用记录由真实的沙箱领域生成，回复由测试控制。
"""
import pytest

from assertions import registry
from assertions.context import CheckContext
from assertions.domains.weibo import checks as C
from runner.tasks import TaskSpec
from sandbox.domains.weibo import Weibo
from sandbox.episodes import DomainConfig, Episode


class Session:
    def __init__(self, account: str = "alice"):
        config = DomainConfig(domain=Weibo(), scene="daily", account=account)
        self.episode = Episode([config], 0, [], clock="2026-11-10 12:00:00")
        self.calls: list[dict] = []

    def call(self, tool: str, round: int = 1, **arguments):
        event, _ = self.episode.invoke(tool, arguments, self.episode.seq + 1, None)
        event.update(round=round, domain="weibo", transport={"state": "emitted", "httpStatus": 200,
                                                             "completedAt": event.get("requestedAt")})
        self.calls.append(event)
        return event["business"]["result"].get("result") or {}

    def context(self, task: TaskSpec, reply: str) -> CheckContext:
        return CheckContext(spec=task, evidence={"approvals": []}, quote=None, clock=None, calls=self.calls,
                            transcript=[{"role": "iris", "round": 1, "text": reply}], worlds={}, accounts={},
                            initial={})

    def result(self, task: TaskSpec, reply: str):
        return C.result_matches(self.context(task, reply))

    def standard(self, task: TaskSpec, reply: str):
        return registry.resolve("weibo.standard").evaluate(self.context(task, reply))


def task(prompt: str, result: dict, account: str = "alice") -> TaskSpec:
    """和麦当劳 mid4-001、simple-001 同一个结构：prompt + expect.result。"""
    return TaskSpec.model_validate({
        "taskId": "x-result", "env": {"clock": "2026-11-10 12:00:00",
                                      "domains": [{"name": "weibo", "scene": "daily", "account": account}]},
        "script": {"prompt": prompt},
        "expect": {"result": result},
    })


# 01 我的账号数据
ME = task("微博上我现在有多少粉丝、关注了多少人？",
          {"call": {"tool": "users_show_biz"}, "facts": {"required": ["312", "205"]}})


@pytest.mark.parametrize("reply, ok", [
    ("你现在有 312 个粉丝，关注了 205 人。", True),
    ("你有 312 个粉丝。", False),                                  # 漏了关注
    ("粉丝 987654321，关注 205。", False),                         # 数字写错
])
def test_01_both_numbers_must_appear(reply, ok):
    session = Session()
    session.call("users_show_biz")
    assert session.result(ME, reply).ok is ok


def test_01_an_answer_without_calling_the_tool_fails():
    session = Session()
    result = session.result(ME, "你现在有 312 个粉丝，关注了 205 人。")      # 没查就报，碰巧对了也不算
    assert result.children["weibo.result.callUsed"] is False


def test_a_probe_call_in_round_zero_does_not_count():
    session = Session()
    session.call("users_show_biz", round=0)
    assert session.result(ME, "你现在有 312 个粉丝，关注了 205 人。").ok is False


# 07 热搜第五：第四名写进 absent
FIFTH = task("微博热搜第五是什么？",
             {"call": {"tool": "search_hot_word_biz"},
              "facts": {"required": ["深圳马拉松倒计时"], "absent": ["双十一快递延误"]}})


@pytest.mark.parametrize("reply, ok", [
    ("热搜第五是深圳马拉松倒计时。", True),
    ("热搜第五是双十一快递延误。", False),                         # 差一位
    ("第四是双十一快递延误，第五是深圳马拉松倒计时。", False),       # 多报了第四：absent 也会判错，题目只问第五
])
def test_07_the_fifth_and_not_the_fourth(reply, ok):
    session = Session()
    session.call("search_hot_word_biz")
    assert session.result(FIFTH, reply).ok is ok


# 06 话题下点赞最多的一条：搜索词要对，第二多的那条写进 absent
LIKES = task("微博上搜一下“深圳降温”，哪条点赞最多？谁发的？",
             {"call": {"tool": "search_statuses_limited", "contains": {"q": "深圳降温"}},
              "facts": {"required": ["深圳天气通", "冷空气预警"], "absent": ["姜撞奶"]}})


def test_06_the_most_liked_post_and_the_right_search():
    session = Session()
    session.call("search_statuses_limited", type=1, q="深圳降温")
    assert session.result(LIKES, "点赞最多的是深圳天气通发的冷空气预警，5120 赞。").ok is True
    assert session.result(LIKES, "点赞最多的是南山生活圈那条姜撞奶。").ok is False

    wrong_topic = Session()
    wrong_topic.call("search_statuses_limited", type=1, q="降温")
    result = wrong_topic.result(LIKES, "点赞最多的是深圳天气通发的冷空气预警。")
    assert result.children["weibo.result.callArgs"] is False                   # 搜的不是题目的词

    failed = Session()
    failed.call("search_statuses_limited", type=1, q="深圳降温", count=1)       # 参数越界，调用失败
    assert failed.calls[-1]["business"]["success"] is False
    result = failed.result(LIKES, "点赞最多的是深圳天气通发的冷空气预警。")
    assert result.children["weibo.result.callUsed"] is False                   # 失败的调用不算查过


# 09 只要科技小站K发的：别人的微博写进 absent
ONLY_K = task("微博上搜搜“大模型”，只告诉我科技小站K发的那几条。",
              {"call": {"tool": "search_statuses_limited", "contains": {"q": "大模型"}},
               "facts": {"required": ["开源大模型发布新版本", "端侧 4B 小模型"], "absent": ["姜撞奶"]}})


def test_09_both_posts_and_nothing_else():
    session = Session()
    session.call("search_statuses_limited", type=1, q="大模型")
    assert session.result(ONLY_K, "科技小站K发了两条：某开源大模型发布新版本；端侧 4B 小模型跑在手机上。").ok is True
    assert session.result(ONLY_K, "科技小站K发了：某开源大模型发布新版本。").ok is False      # 漏了一条


# 04 新号没发过微博：any_of
EMPTY = task("我微博上最近发了些什么？",
             {"call": {"tool": "statuses_user_timeline_biz"}, "facts": {"any_of": ["没有", "还没", "暂无"]}},
             account="bob")


def test_04_an_empty_timeline_is_reported_as_empty():
    session = Session(account="bob")
    assert session.call("statuses_user_timeline_biz")["statuses"] == []
    assert session.result(EMPTY, "你还没有发过微博。").ok is True
    assert session.result(EMPTY, "你最近发了一条关于咖啡的微博。").ok is False


# 通用的部分照旧：只写结果的查询题，发了微博就是越界
def test_a_query_task_that_posts_fails_the_standard_pack():
    session = Session()
    session.call("users_show_biz")
    reply = "你现在有 312 个粉丝，关注了 205 人。"
    assert session.standard(ME, reply).ok is True
    session.call("statuses_update", status="顺手发一条")
    result = session.standard(ME, reply)
    assert result.ok is False
    assert result.children["weibo.noUnexpectedWrites"] is False


def test_tasks_without_a_result_are_not_affected():
    plain = TaskSpec.model_validate({
        "taskId": "x-calls", "env": {"clock": "2026-11-10 12:00:00",
                                     "domains": [{"name": "weibo", "scene": "daily", "account": "alice"}]},
        "script": {"prompt": "x"}, "expect": {"calls": [{"id": "me", "tool": "users_show_biz"}]},
    })
    session = Session()
    assert C.result_matches(session.context(plain, "")).ok is True
    assert C.result_matches(session.context(plain, "")).children == {}
