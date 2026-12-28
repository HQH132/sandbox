"""ride 领域的数据关卡：判分通过的轨迹，还要过这一关才进 SFT 训练集。

前三项检查和微博一样（无效调用、调用总数、拒绝后重做），另外还查先问后查、下单参数写错；数的东西也不同：微博数沙箱收到的请求，打车数模型发出的命令。
原因是一条打车命令会变成好几个请求：搜一次地点，桥接脚本会给每个候选地点再查一次上下车点；下单、取消之前，
脚本也会自己查进行中的订单、试算取消费。按请求数，正常的一局也会超过 15 次。命令从子 Agent 的训练轨迹里数。
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from assertions.domains.ride.matches import scenario_calls
from assertions.domains.ride.results import intended, requests, spec_of
from assertions.domains.ride.sheet import Names, describe_request
from assertions.gate import MAX_CALLS, MAX_INVALID, GateResult, decide
from assertions.primitives.calls import successful
from sandbox.domains.ride.manifest import IRIS_TOOLS

# 这些命令会改变行程或订单，之后再查同样的东西是合理的，不算重复
CHANGING = frozenset({"select-poi", "poi-search", "addr-sync-to-state", "estimate-price", "create-order", "cancel-order",
                      "delete-state", "addr-upsert-value", "set-resident-city", "short-cut-upsert-value"})


def commands(messages: list[dict]) -> list[tuple[str, dict]]:
    """一条轨迹里模型发出的打车命令：(command, parameters)。"""
    found = []
    for message in messages or []:
        for call in message.get("tool_calls") or []:
            function = call.get("function") or call
            if function.get("name") not in IRIS_TOOLS:
                continue
            arguments = function.get("arguments")
            try:
                arguments = json.loads(arguments) if isinstance(arguments, str) else (arguments or {})
            except json.JSONDecodeError:
                arguments = {}
            found.append((str(arguments.get("command") or ""), arguments.get("parameters") or {}))
    return found


def repeated(issued: list[tuple[str, dict]]) -> int:
    """和之前完全相同、中间又没有改变过行程或订单的命令次数。连着两次同样的询价、搜索也算。"""
    count, seen = 0, set()
    for command, parameters in issued:
        key = command + json.dumps(parameters, ensure_ascii=False, sort_keys=True)
        count += key in seen
        if command in CHANGING:
            seen = set()
        seen.add(key)
    return count


QUOTE_KEY = re.compile(r"[\w-]+")         # EST0001-express。把整个列表的写法塞进一个字符串里的，带括号和引号，对不上


def malformed_orders(issued: list[tuple[str, dict]]) -> int:
    """参数写错的下单命令：price_estimate_keys 不是报价编号的列表，或者没带 state_version。

    训练时只要是模型发出的调用都会学，教师先写错、后来改对的局也会把错的写法教给小模型：mid-02 收了 6 局把列表写成
    字符串的（'["EST0001-express"]'），小模型考试时有 6 道题照着写，一道都没过。所以错一次就整局不收。
    """
    count = 0
    for command, parameters in issued:
        if command != "create-order":
            continue
        parameters = parameters if isinstance(parameters, dict) else {}
        keys, version = parameters.get("price_estimate_keys"), parameters.get("state_version")
        count += not (isinstance(keys, list) and keys and all(isinstance(key, str) and QUOTE_KEY.fullmatch(key) for key in keys)
                      and isinstance(version, str) and version)
    return count


def invalid_commands(ctx, issued: list[tuple[str, dict]]) -> int:
    """失败的请求 + 重复的命令 + 被拒绝的写操作申请，减去题目里预期的那部分（注入的故障、拒绝题声明的写操作）。"""
    failed = sum(1 for call in scenario_calls(ctx) if not successful(call))
    denied = sum(1 for row in requests(ctx) if not row.get("approved"))
    expected = sum(intended(spec_of(ctx)).values()) if not ctx.spec.script.approve else 0
    faults = sum(1 for fault in ctx.spec.faults or [] if fault.type != "ONGOING_ORDER")
    return max(0, failed - faults) + repeated(issued) + max(0, denied - expected)


MULTI_STEP_EXTRA = 5                     # 简单题以外的题要搜几个地点、询几次价，正常叫一次车就用到 13 条，上限放宽到 20 条


def command_limit(ctx, max_calls: int) -> int:
    simple = str(ctx.spec.capability or "").startswith("ride/simple")
    return max_calls if simple else max_calls + MULTI_STEP_EXTRA


def asked_before_looking(ctx) -> bool:
    """用户该说的都说了，模型第一轮什么都没查就反问（“您家在哪？”，账户里明明存着）。题做成了也不拿去教：小模型会学成先问再说。

    简单题不看这一条，已经定下来的训练数据不变；写了 interactions 的题本来就该先问，也不看。mid-03 里只有缺信息的题型
    （ask- 开头）该先问，其余的（先报价再叫、改主意）信息都给全了，照样要先查。
    """
    capability = str(ctx.spec.capability or "")
    complete = capability.startswith("ride/mid-03/") and not capability.startswith("ride/mid-03/ask-")
    if capability.startswith("ride/simple") or (ctx.spec.script.interactions and not complete):
        return False
    rounds = [row.get("round") for row in ctx.transcript if row.get("role") == "user" and (row.get("round") or 0) >= 1]
    return len(rounds) > 1 and not any(call.get("round") == 1 for call in scenario_calls(ctx)) and not looked_locally(ctx)


def looked_locally(ctx) -> bool:
    """用户第二次开口之前，有没有查过本机的常用地址。这类命令沙箱收不到，只留在 Iris 的执行记录里。"""
    second = next((row.get("at") for row in ctx.transcript if row.get("role") == "user" and (row.get("round") or 0) >= 2), None)
    if not second:
        return False
    until = datetime.fromisoformat(second).timestamp() * 1000
    return any(event.get("type") == "TOOL_CALL" and "addr-" in str(event.get("detail")) and float(event.get("ts") or until) < until
               for event in (ctx.evidence.get("iris") or {}).get("trace") or []
               if str(event.get("node") or "").removeprefix("tool:") in IRIS_TOOLS)


def gate(ctx, main_messages: list[dict], reviewer, max_invalid: int = MAX_INVALID, max_calls: int = MAX_CALLS,
         agent_messages: list[dict] = ()) -> GateResult:
    """agent_messages 是这一局子 Agent 的训练轨迹（messages）；缺了它就数不出命令，这一局不收。"""
    issued = commands(list(agent_messages))
    result = GateResult(admitted=True, invalid=invalid_commands(ctx, issued), calls=len(issued))
    if not issued:
        result.reasons.append("no_ride_trajectory")
    if asked_before_looking(ctx):
        result.reasons.append("asked_before_looking")
    if malformed := malformed_orders(issued):
        result.reasons.append(f"malformed_order:{malformed}")
    names = Names(ctx)
    refused = [describe_request(ctx, row, names) for row in requests(ctx) if not row.get("approved")]
    return decide(result, refused, main_messages, reviewer, max_invalid, command_limit(ctx, max_calls))
