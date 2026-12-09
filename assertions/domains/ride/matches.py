"""ride 领域的步骤匹配：一次审批请求对应题目的哪一步。

Iris 审批里的工具是 tencent_ride，具体操作在 arguments.command，参数在 arguments.parameters。
写命令按 manifest.COMMAND_TOOLS 对应到题目步骤的工具：下单对应 tms-book-order，取消对应 tms-cancel-order，
只改本机文件的命令对应 local-* 工具。Runner 的审批和判分共用这里的规则。

除了题目声明的参数，联网的写命令还要核对参数的来源（请求还没执行，用审批时间作为“发出时间”）：
- 下单：price_estimate_keys 必须全部来自审批之前、本局最近一次成功的询价；
- 取消：orderId 和 amountFen 必须和审批之前最近一次成功的取消费试算一致。
写操作的每一步只对应一次审批（之前审批过的步骤不再匹配）。
"""
from __future__ import annotations

from assertions.primitives.calls import completed_by, successful
from sandbox.domains.ride.manifest import COMMAND_TOOLS, IRIS_TOOLS

DOMAIN = "ride"


def tool_of(call: dict) -> str | None:
    return (call.get("request") or {}).get("tool")


def arguments_of(call: dict) -> dict:
    return (call.get("request") or {}).get("arguments") or {}


def result_of(call: dict) -> dict:
    return (call.get("business") or {}).get("result") or {}


def command_of(row: dict) -> tuple[str | None, dict]:
    """审批请求里的命令和参数。"""
    arguments = row.get("arguments") if isinstance(row.get("arguments"), dict) else {}
    parameters = arguments.get("parameters")
    return arguments.get("command"), parameters if isinstance(parameters, dict) else {}


def latest(calls: list[dict], tool: str, at: str | None) -> dict | None:
    """审批之前已经返回、而且成功的最近一次某工具调用（正式轮次、本领域）。"""
    found = [call for call in calls if call.get("round", 0) >= 1 and call.get("domain", DOMAIN) == DOMAIN
             and tool_of(call) == tool and successful(call) and completed_by(call, at)]
    return found[-1] if found else None


def quoted_keys(call: dict | None) -> dict[str, str]:
    """一次询价给出的报价编号 → 车型。"""
    products = ((result_of(call).get("data") or {}).get("product") or []) if call else []
    return {price.get("priceEstimateKey"): product.get("riderInfo", {}).get("riderClassify")
            for product in products for price in product.get("priceEstimate") or []}


def sources_ok(command: str, parameters: dict, calls: list[dict], at: str | None) -> bool:
    if command == "create-order":
        keys = parameters.get("price_estimate_keys")
        offered = quoted_keys(latest(calls, "tms-estimate-price", at))
        return isinstance(keys, list) and bool(keys) and all(key in offered for key in keys)
    if command == "cancel-order":
        fee = latest(calls, "tms-cancel-fee", at)
        if fee is None:
            return False
        data = result_of(fee).get("data") or {}
        amount = 0 if data.get("waiverFee") else data.get("amount")
        return (str(parameters.get("orderId")) == str(arguments_of(fee).get("orderId"))
                and parameters.get("amountFen") == amount and not isinstance(parameters.get("amountFen"), bool))
    return True                                   # 只改本机文件的命令没有沙箱里的来源


def arguments_match(step, command: str, parameters: dict, calls: list[dict], at: str | None) -> bool:
    """题目声明的参数。下单可以声明 riderClassify（选中的都必须是这个车型）；其他命令按参数名逐字比较。"""
    for key, value in step.args.items():
        if command == "create-order" and key == "riderClassify":
            offered = quoted_keys(latest(calls, "tms-estimate-price", at))
            keys = parameters.get("price_estimate_keys") or []
            if not keys or any(offered.get(item) != str(value) for item in keys):
                return False
        elif str(parameters.get(key)) != str(value):
            return False
    return True


def approval_step(spec, calls: list[dict], row: dict, prior: list[dict]) -> str | None:
    if row.get("tool") not in IRIS_TOOLS:
        return None
    command, parameters = command_of(row)
    tool = COMMAND_TOOLS.get(command)
    if tool is None:
        return None
    used = {item.get("step") for item in prior}       # 和微博一致：审批过（批或拒）的写步骤不再匹配
    for step in spec.expect.calls or []:
        if step.tool != tool or step.id in used:
            continue
        if (arguments_match(step, command, parameters, calls, row.get("at"))
                and sources_ok(command, parameters, calls, row.get("at"))):
            return step.id
    return None
