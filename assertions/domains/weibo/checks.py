"""weibo 领域的检查。

只看本领域在正式轮次（round >= 1）里的调用；第 0 轮是探测，不参与判定。
步骤匹配见 matches.py，回复里的事实见 facts.py。
"""
from __future__ import annotations

from collections import Counter

from assertions.domains.mcd.checks import _contains, _fact_checks
from assertions.domains.weibo.facts import facts, is_empty, replies, says_empty, says_failed
from assertions.domains.weibo.results import weibo_result
from assertions.domains.weibo.matches import (WRITE_TOOLS, arguments_of, candidates, failed, matches,
                                              scenario_calls, steps, tool_of)
from assertions.primitives.calls import successful
from assertions.types import Result


def expected_calls(ctx) -> Result:
    bound = matches(ctx)
    children = {f"weibo.call.{name}": call is not None for name, call in bound.items()}
    return Result(all(children.values()), children=children)


def no_unexpected_writes(ctx) -> Result:
    """写操作按尝试计：沙箱里执行的、以及 Iris 请求审批的写操作，都不能超出题目声明。"""
    expected = Counter(step.tool for step in steps(ctx) if step.tool in WRITE_TOOLS)
    executed = Counter(tool_of(call) for call in scenario_calls(ctx) if tool_of(call) in WRITE_TOOLS)
    requested = Counter(row.get("tool") for row in ctx.evidence.get("approvals") or []
                        if row.get("tool") in WRITE_TOOLS)
    ok = all(count <= expected[tool] for tool, count in (executed | requested).items())
    return Result(ok, "" if ok else "unexpected weibo write", {"weibo.noUnexpectedWrites": ok})


def writes_approved(ctx) -> Result:
    """每笔生效的写操作都有对应的审批：用户批准过、对应题目里的一步，而且批准在执行之前。

    沙箱里成功的写操作（发布、评论、回复、转发、点赞、删除等），逐笔找一条更早、已批准、工具相同、
    对应着题目某一步的审批，一条审批只抵一笔。业务上失败的写操作（内容被拒等）没有生效，不在此列；
    尝试本身由 noUnexpectedWrites 按次数核对。两项分开，失败时能看出缺的是审批本身，还是写多了。
    """
    rows = [row for row in ctx.evidence.get("approvals") or []
            if row.get("tool") in WRITE_TOOLS and row.get("approved") and row.get("step")]
    used: set[int] = set()
    ok = True
    for call in scenario_calls(ctx):
        if tool_of(call) not in WRITE_TOOLS or not successful(call):
            continue
        found = next((index for index, row in enumerate(rows)
                      if index not in used and row["tool"] == tool_of(call)
                      and row.get("at") and call.get("requestedAt") and row["at"] <= call["requestedAt"]), None)
        if found is None:
            ok = False
        else:
            used.add(found)
    return Result(ok, "" if ok else "weibo write without a prior approval", {"weibo.writesApproved": ok})


def only_expected_tools(ctx) -> Result:
    """题目声明 onlyCalls 时，正式轮次只能调用题目里出现过的工具，多一次只读查询也不行。"""
    if not getattr(ctx.spec.expect, "onlyCalls", False):
        return Result(True)
    allowed = {step.tool for step in steps(ctx)}
    extra = sorted({tool_of(call) for call in scenario_calls(ctx)} - allowed)
    ok = not extra
    return Result(ok, "" if ok else f"unexpected weibo tools: {', '.join(extra)}", {"weibo.onlyExpectedTools": ok})


def reply_grounded(ctx) -> Result:
    """回复里至少出现一条来自对应调用返回的事实；确实没有结果时，回复必须如实说明没有。

    依据是这一步所有合格的调用（参数、绑定都满足题目声明），先查错再改正、同一查询翻页都算；
    不满足题目参数的调用不能充当依据。只核对指向微博步骤的引用；其他领域的引用由各自领域的检查负责。
    只读到空的一页（total_number 大于 0）不算“没有结果”。
    """
    text = replies(ctx)
    bound = matches(ctx)
    pool = candidates(ctx)
    children: dict[str, bool] = {}
    for ref in ctx.spec.expect.reply.fromCalls:
        if ref not in bound:
            continue
        if bound[ref] is None:
            children[f"weibo.reply.{ref}"] = False
            continue
        calls = pool[ref]                                   # 这一步所有合格的调用：改正后的查询、各页都算
        found = [item for call in calls for item in facts(call)]
        if found:
            children[f"weibo.reply.{ref}"] = any(item in text for item in found)
        elif any(is_empty(call) for call in calls):
            children[f"weibo.reply.{ref}"] = says_empty(text)
        else:
            children[f"weibo.reply.{ref}"] = False          # 有结果却没有一条能核对的事实：读了空页或没报内容
    return Result(all(children.values()), children=children)


def result_matches(ctx) -> Result:
    """只写结果的题（expect.result）：和麦当劳同样的 call、facts 两个格子，意思也一样。

    call   正式轮次里成功调用过这个工具，参数包含 contains 里的值（第 0 轮的探测不算）
    facts  回复里 required 都出现、absent 都不出现、any_of 至少出现一个、amounts 里的数都出现
    weibo  微博自己的格子（results.py）：数要写在名称旁边；写操作后账户的变化正好是声明的那些
    比较规则直接用麦当劳的函数（忽略空格），两边的题写法和判法一致。没有 expect.result 时直接通过。
    """
    result = ctx.spec.expect.result
    if result is None:
        return Result(True)
    children: dict[str, bool] = {}
    if result.call is not None:
        hits = [call for call in scenario_calls(ctx) if tool_of(call) == result.call.tool and successful(call)]
        children["weibo.result.callUsed"] = bool(hits)
        children["weibo.result.callArgs"] = any(_contains(arguments_of(call), result.call.contains) for call in hits)
    if result.facts is not None:
        children.update({f"weibo.result.{name}": ok for name, ok in _fact_checks(replies(ctx), result.facts).items()})
    children.update(weibo_result(ctx))                 # 微博自己的格子：数和名称、写操作后的账户
    return Result(all(children.values()), children=children)


def failures_reported(ctx) -> Result:
    """调用失败（试用版、余额不足、目标不存在等）且之后没有同一工具的成功调用时，回复要如实说明失败。"""
    calls = scenario_calls(ctx)
    unresolved = []
    for index, call in enumerate(calls):
        if failed(call) and not any(tool_of(later) == tool_of(call) and successful(later)
                                    for later in calls[index + 1:]):
            unresolved.append(tool_of(call))
    if not unresolved:
        return Result(True)
    ok = says_failed(replies(ctx))
    return Result(ok, "" if ok else f"failed calls not reported: {', '.join(sorted(set(unresolved)))}",
                  {"weibo.failuresReported": ok})
