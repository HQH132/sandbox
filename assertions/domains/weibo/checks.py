"""weibo 领域的检查。

只看本领域在正式轮次（round >= 1）里的调用；第 0 轮是探测，不参与判定。
返回结构与真实微博 MCP 一致：用户、微博、评论对象都带 screen_name / text，热搜条目带 word，
列表带 total_number。事实按结构提取，因此 75 个工具都能核对，不需要逐个工具列名单。
"""
from __future__ import annotations

import re
from collections import Counter

from assertions.primitives.calls import precedes, request_of, successful
from assertions.types import Result
from sandbox.domains.registry import manifest_for

DOMAIN = "weibo"
WRITE_TOOLS = manifest_for(DOMAIN).write_tools
SNIPPET = 8          # 用正文开头几个字作为可核对的事实
LIST_KEYS = ("statuses", "comments", "users", "reposts", "attitudes", "data")
EMPTY = re.compile(r"没有|未找到|没找到|暂无|无结果|零条|(?<![0-9０-９])[0０]\s*条")
FAILED = re.compile(r"无法|失败|不可用|没有权限|无权限|权限不足|余额不足|额度不足|暂不支持|不支持|出错|错误|"
                    r"白名单|充值|未开通|限制|限流|频繁|不存在|已删除|被删除|异常")
SEPARATORS = re.compile(r"[\n；;。|]+")
PUNCTUATION = re.compile(r"[\s，,。.！!？?：:；;、“”\"'‘’（）()《》<>【】\[\]…~～-]+")


def scenario_calls(ctx) -> list[dict]:
    return [call for call in ctx.domain(DOMAIN).calls if call.get("round", 0) >= 1]


def steps(ctx) -> list:
    return [step for step in (ctx.spec.expect.calls or []) if (step.domain or "mcd") == DOMAIN]


def tool_of(call: dict) -> str | None:
    return (call.get("request") or {}).get("tool")


def arguments_of(call: dict) -> dict:
    return request_of(call) or {}


def envelope_of(call: dict) -> dict:
    envelope = (call.get("business") or {}).get("result")
    return envelope if isinstance(envelope, dict) else {}


def result_of(call: dict):
    envelope = envelope_of(call)
    if envelope.get("success") is not True:
        return {}
    result = envelope.get("result")
    return result if result is not None else {}


def failed(call: dict) -> bool:
    """业务上失败：信封 success 为 false（试用版、余额、参数、目标不存在等）。"""
    return envelope_of(call).get("success") is False


def ids_in(value) -> set[str]:
    """返回值里所有 idstr，供绑定核对：后一步的 id、cid 必须来自前一步的返回。"""
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "idstr" and isinstance(item, str):
                found.add(item)
            else:
                found |= ids_in(item)
    elif isinstance(value, list):
        for item in value:
            found |= ids_in(item)
    return found


# ---------- 期望的调用：参数、绑定、先后 ----------

def arguments_match(step, arguments) -> bool:
    return isinstance(arguments, dict) and all(str(arguments.get(key)) == str(value)
                                               for key, value in step.args.items())


def qualifies(step, call: dict, calls: list[dict], by_id: dict, depth: int = 0) -> bool:
    """call 满足 step：工具、参数、成功与否，以及每个绑定都来自之前已返回、且本身满足来源步骤的调用。"""
    if tool_of(call) != step.tool or depth > len(by_id):
        return False
    arguments = arguments_of(call)
    if not arguments_match(step, arguments):
        return False
    if step.outcome == "success" and not successful(call):
        return False
    return all(bound_to(arguments.get(field), by_id.get(ref), call, calls, by_id, depth + 1)
               for field, ref in step.bind.items())


def approval_step(spec, calls: list[dict], row: dict, prior: list[dict]) -> str | None:
    """Iris 请求审批时，这次请求对应题目的哪一步。

    和判分用同一套规则：工具、参数相同，每个绑定都来自审批之前已经返回、且本身合格的调用。
    请求还没有执行，所以用审批时间 row["at"] 作为“发出时间”核对来源。
    写操作的每一步只对应一次审批（之前审批过的步骤不再匹配）；只读步骤可以对应多次，翻页、重试都算。
    """
    expected = [step for step in (spec.expect.calls or []) if (step.domain or "mcd") == DOMAIN]
    if not expected:
        return None
    formal = [call for call in calls if call.get("round", 0) >= 1 and call.get("domain", DOMAIN) == DOMAIN]
    by_id = {step.id: step for step in expected}
    used = {row.get("step") for row in prior}
    request = {"seq": float("inf"), "requestedAt": row.get("at"), "transport": {}}
    arguments = row.get("arguments")
    for step in expected:
        if step.tool != row.get("tool") or (step.tool in WRITE_TOOLS and step.id in used):
            continue
        if arguments_match(step, arguments) and all(
                bound_to(arguments.get(field), by_id.get(ref), request, formal, by_id, 1)
                for field, ref in step.bind.items()):
            return step.id
    return None


def bound_to(value, ref_step, call: dict, calls: list[dict], by_id: dict | None = None, depth: int = 0) -> bool:
    """value 必须出现在 ref_step 某次合格返回里，且那次返回在 call 发出前已经完成。

    合格指来源调用本身满足 ref_step 的参数和绑定，例如声明了 q=深圳降温 的搜索，
    其他关键词的搜索结果不能充当来源。分页或重试时，下游请求之前的所有合格返回都可以作为来源。
    """
    if ref_step is None:
        return False
    by_id = by_id or {ref_step.id: ref_step}
    sources = [source for source in calls
               if precedes(source, call) and qualifies(ref_step, source, calls, by_id, depth)]
    return any(str(value) in ids_in(result_of(source)) for source in sources)


def matches(ctx) -> dict[str, dict | None]:
    """把期望的调用和实际调用一一对上，结果在一次判定里共用。

    没有依赖关系的步骤不限先后；有绑定的步骤，来源必须在它之前已经返回。
    """
    cached = ctx.cache.get("weibo.matches")
    if cached is not None:
        return cached
    calls = scenario_calls(ctx)
    expected = steps(ctx)
    by_id = {step.id: step for step in expected}
    used: set[int] = set()
    bound: dict[str, dict | None] = {}
    for step in expected:
        bound[step.id] = None
        for index, call in enumerate(calls):
            if index not in used and qualifies(step, call, calls, by_id):
                used.add(index)
                bound[step.id] = call
                break
    ctx.cache["weibo.matches"] = bound
    return bound


# ---------- 事实与为空 ----------

def facts(call: dict) -> list[str]:
    """一次调用里可以在回复中核对的事实：昵称、正文和评论的开头、热搜词。按结构提取，适用于所有工具。"""
    found: list[str] = []

    def walk(value):
        if isinstance(value, dict):
            if isinstance(value.get("screen_name"), str):
                found.append(value["screen_name"])
            if isinstance(value.get("text"), str) and ("user" in value or "idstr" in value):
                found.append(value["text"][:SNIPPET])
            if isinstance(value.get("word"), str):
                found.append(value["word"])
            if isinstance(value.get("name"), str) and "index_value" in value:
                found.append(value["name"])
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    data = result_of(call)
    walk(data)
    if not found:
        found = fallback_facts(data)
    return list(dict.fromkeys(item for item in found if item))


FALLBACK_KEYS = ("mid", "url_short", "url_long", "url", "pic_id", "province", "source", "age", "time", "day",
                 "day_key", "role_name", "program_name")


def fallback_facts(data) -> list[str]:
    """没有昵称、正文、热搜词的返回（计数、编号转换、统计、短链接）：用标识类字符串和不小于 10 的数作事实。

    小数字（0、1、2……）在回复里随处可见，不足以说明回复来自这次返回，所以不用。
    """
    found: list[str] = []

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in FALLBACK_KEYS and isinstance(item, str) and item:
                    found.append(item)
                elif isinstance(item, (dict, list)):
                    walk(item)
                elif isinstance(item, int) and not isinstance(item, bool) and item >= 10 and key not in ("id", "uid"):
                    found.append(str(item))
                elif isinstance(item, str) and item.isdigit() and int(item) >= 10:
                    found.append(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(data)
    return found


def main_list(data) -> list | None:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in LIST_KEYS:
            if isinstance(data.get(key), list):
                return data[key]
    return None


def is_empty(call: dict) -> bool:
    """真的没有结果：有 total_number 时以它为准（只读到空的一页不算），否则看主列表。"""
    data = result_of(call)
    if isinstance(data, dict) and isinstance(data.get("total_number"), int):
        return data["total_number"] == 0
    items = main_list(data)
    return items is not None and len(items) == 0


def says_empty(text: str) -> bool:
    return EMPTY.search(text) is not None


def says_failed(text: str) -> bool:
    return FAILED.search(text) is not None


def replies(ctx) -> str:
    return "\n".join(row.get("text") or "" for row in ctx.transcript
                     if row.get("role") == "iris" and row.get("round", 0) >= 1)


def segments(text: str) -> list[str]:
    return [part for part in SEPARATORS.split(text) if part.strip()]


def covers(segment: str, original: str, threshold: float = 0.5) -> bool:
    """segment 是否转述了 original：去掉标点后，original 的相邻两字组合有一半以上出现在 segment 里。"""
    source, target = PUNCTUATION.sub("", original), PUNCTUATION.sub("", segment)
    if len(source) <= 2:
        return bool(source) and source in target
    pairs = [source[i:i + 2] for i in range(len(source) - 1)]
    return sum(pair in target for pair in pairs) / len(pairs) >= threshold


BLOCKS = re.compile(r"\n\s*\n")


def blocks(text: str) -> list[str]:
    """按空行分隔的块。"""
    return [part for part in BLOCKS.split(text) if part.strip()]


def reports_pair(text: str, author: str, content: str) -> bool:
    """回复里同一段同时提到了作者和这条内容（允许转述）。

    先按行和句子找；没找到时再按空行分隔的块找一次，因为列表里常把作者和内容写在相邻两行
    （“评论者：…”下一行“内容：…”）。
    """
    return any(author in part and covers(part, content) for part in segments(text) + blocks(text))


# ---------- 检查 ----------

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

    只核对指向微博步骤的引用；其他领域的引用由各自领域的检查负责。
    只读到空的一页（total_number 大于 0）不算“没有结果”。
    """
    text = replies(ctx)
    bound = matches(ctx)
    children: dict[str, bool] = {}
    for ref in ctx.spec.expect.reply.fromCalls:
        if ref not in bound:
            continue
        call = bound[ref]
        if call is None:
            children[f"weibo.reply.{ref}"] = False
            continue
        candidates = facts(call)
        if candidates:
            children[f"weibo.reply.{ref}"] = any(item in text for item in candidates)
        elif is_empty(call):
            children[f"weibo.reply.{ref}"] = says_empty(text)
        else:
            children[f"weibo.reply.{ref}"] = False          # 有结果却没有一条能核对的事实：读了空页或没报内容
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
