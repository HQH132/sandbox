"""weibo 领域的回复事实：从工具返回里提取可核对的事实，在回复里查找它们。

返回结构与真实微博 MCP 一致：用户、微博、评论对象都带 screen_name / text，热搜条目带 word，
列表带 total_number。事实按结构提取，因此 75 个工具都能核对，不需要逐个工具列名单。
"""
from __future__ import annotations

import re

from assertions.domains.weibo.matches import result_of

SNIPPET = 8          # 用正文开头几个字作为可核对的事实
LIST_KEYS = ("statuses", "comments", "users", "reposts", "attitudes", "data")
EMPTY = re.compile(r"没有|未找到|没找到|暂无|无结果|零条|(?<![0-9０-９])[0０]\s*条")
FAILED = re.compile(r"无法|失败|不可用|没有权限|无权限|权限不足|余额不足|额度不足|暂不支持|不支持|出错|错误|"
                    r"白名单|充值|未开通|限制|限流|频繁|不存在|已删除|被删除|异常")
SEPARATORS = re.compile(r"[\n；;。|]+")
PUNCTUATION = re.compile(r"[\s，,。.！!？?：:；;、“”\"'‘’（）()《》<>【】\[\]…~～-]+")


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


ITEM_END = re.compile(r"\n\s*\n")
# 作者名前面只有列表符号、编号或“评论者：”这类短标签时，作者名是这一条的开头，内容可以写在下一行
LEAD = re.compile(r"[\s\-*+•·>#|0-9.、)）(（\[\]【】第楼]*(?:[^\s：:，,。；;]{0,6}[：:])?[\s*]*")


def items(text: str, authors) -> list[str]:
    """把回复按单条拆开：每条从一位作者名出现处开始，到下一位作者名之前结束。

    作者名在行首（前面只有列表符号、编号、“评论者：”这类标签）时，这一条可以延续到后面几行，
    直到空行，覆盖“评论者：…”下一行接“内容：…”的写法；作者名在行中或行尾时（“……——南山生活圈”），
    这一条到行末为止。作者名互相包含时（“阿杰”和“跑步的阿杰”），只取较长的那个。
    """
    spans = sorted({(match.start(), match.end()) for name in authors if name
                    for match in re.finditer(re.escape(name), text)})
    starts = [start for start, end in spans
              if not any(other != (start, end) and other[0] <= start and end <= other[1] for other in spans)]
    found = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(text)
        line_start = text.rfind("\n", 0, start) + 1
        if LEAD.fullmatch(text[line_start:start]):
            stop = ITEM_END.search(text, start, end)
            end = stop.start() if stop else end
        else:
            line_end = text.find("\n", start, end)
            end = line_end if line_end >= 0 else end
        found.append(text[start:end])
    return found


def reports_pair(text: str, author: str, content: str, authors=()) -> bool:
    """回复里同一条同时提到了作者和这条内容（允许转述）。

    authors 是同一份结果里的全部作者，用来分出“同一条”：
    - 按行和句子切开的片段，只有其中出现的作者恰好是这一位时才算；
    - 按单条拆开的条目（见 items），以这一位作者开头的才算，覆盖“评论者”“内容”分两行的写法。
    把两位作者的内容互换、或者两位作者写在同一句里，都不算成对报出。
    """
    names = {name for name in authors if name} | {author}
    parts = [part for part in segments(text) if [name for name in names if name in part] == [author]]
    parts += [part for part in items(text, names) if part.startswith(author)]
    return any(covers(part, content) for part in parts)
