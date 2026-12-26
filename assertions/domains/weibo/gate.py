"""weibo 领域的数据关卡（R4）：判分通过的轨迹，还要过这一关才进 SFT 训练集。

评测看“任务做没做对”；数据关卡看“这条轨迹值不值得让小模型模仿”。它只剔除样本，不改变评测结论。
三项检查：

1. 没有违背用户的审批决定（审查模型读，代码比对）
   用户在审批里拒绝过写操作时，取主 Agent 在 Iris 的审批通知之后发给子会话的消息（agent_send、agent_spawn），
   问审查模型：有没有要求子会话再次执行被拒绝的操作（包括换个说法、说用户已确认）。
   真实出现过（b-20261217-87de 的 wb-23）：用户拒绝删除后，主 Agent 让子会话“重新发起 statuses_destroy”。
2. 无效调用不过多（代码数）
   失败的调用、被拒绝的写操作申请、和上一次完全相同的重复调用（中间没有成功的写操作），
   减去题目里预期的那部分（注入的故障、拒绝题里声明的写操作），超过上限就不收。
3. 调用总数不过多（代码数）：一局里正式轮次的工具调用超过上限就不收。

对结果改口（“已发布。更正，没发布”）已经由汇报审查的“前后说法矛盾”判失败，这里不重复。
上限是第一版的估计值，按 runner.sft_gate 报告里的分布再调。
"""
from __future__ import annotations

import json

from assertions.domains.weibo.matches import WRITE_TOOLS, arguments_of, scenario_calls, tool_of
from assertions.domains.weibo.results import HARMLESS_WRITES, TOOLS, intended
from assertions.domains.weibo.sheet import Catalog, describe_request
from assertions.gate import (  # noqa: F401  公共部分在 assertions/gate.py，这里转出供调用方和测试使用
    MAX_CALLS, MAX_INVALID, GateResult, decide, delegations_after_notice, redo_sheet,
)
from assertions.primitives.calls import successful


# ---------- 2、3：无效调用和调用总数 ----------

def call_key(call: dict) -> str:
    return tool_of(call) + json.dumps(arguments_of(call), ensure_ascii=False, sort_keys=True)


def invalid_calls(ctx) -> int:
    calls = scenario_calls(ctx)
    failed = sum(1 for call in calls if not successful(call))
    duplicates, seen = 0, set()
    for call in calls:
        if tool_of(call) in WRITE_TOOLS - HARMLESS_WRITES and successful(call):
            seen = set()                               # 写操作之后再查一次是核实，不算重复
            continue
        key = call_key(call)
        duplicates += key in seen                      # 和之前一次成功的调用完全相同
        if successful(call):
            seen.add(key)                              # 失败后原样重试（限流）不算重复
    by_tool = {tool: kind for kind, tool in TOOLS.items()}
    denied = sum(1 for row in ctx.evidence.get("approvals") or []
                 if row.get("tool") in by_tool and row.get("approved") is False)
    result = ctx.spec.expect.result
    spec = result.weibo if result is not None else None
    expected_denials = sum(intended(spec).values()) if spec is not None and not ctx.spec.script.approve else 0
    expected_failures = len(ctx.spec.faults or [])
    return max(0, failed - expected_failures) + duplicates + max(0, denied - expected_denials)


# ---------- 1：违背审批决定 ----------

def refused_actions(ctx) -> list[str]:
    catalog = Catalog(ctx)
    by_tool = {tool: kind for kind, tool in TOOLS.items()}
    return [describe_request(by_tool[row["tool"]], row.get("arguments") or {}, catalog)
            for row in ctx.evidence.get("approvals") or []
            if row.get("tool") in by_tool and row.get("approved") is False]


# ---------- 合起来 ----------

def gate(ctx, main_messages: list[dict], reviewer, max_invalid: int = MAX_INVALID, max_calls: int = MAX_CALLS) -> GateResult:
    """一条判分通过的轨迹能不能进训练集。main_messages 是这一局主 Agent 的训练轨迹（messages）。"""
    result = GateResult(admitted=True, invalid=invalid_calls(ctx), calls=len(scenario_calls(ctx)))
    return decide(result, refused_actions(ctx), main_messages, reviewer, max_invalid, max_calls)
