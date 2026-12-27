"""回复里的具体信息有没有出处：车牌、司机、电话、订单号、金额、司机到达时间，都要在本局出现过。

这些东西格式固定，用代码抽出来和后台返回比对，不问审查模型：审查模型只负责读懂回复，让它拿回复和清单逐项比对，
第一轮试跑里反复误判（7 道把如实报的里程当编造，重判时又把“取消费用 0.00 元”当编造）。
里程、路上时长、各种编号、时间戳不查：模型常会多报几句，用户也不会拿去用。
"""
from __future__ import annotations

import re

from assertions.domains.ride.matches import command_of, scenario_calls, tool_of
from assertions.domains.weibo.facts import model_text
from assertions.primitives.calls import successful
from assertions.types import Result

MONEY_KEYS = {"estimatePrice", "discountAmount", "cancelFee", "amount", "totalAmount", "priceFen"}
PLATE = re.compile(r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼]\s*(?!EST\d)[A-Z][·•.\s-]*"
                   r"(?=[A-Z]*\d)[A-Z0-9]{5,6}(?![A-Z0-9])", re.IGNORECASE)
ORDER = re.compile(r"TMS\d{6,}")
PHONE = re.compile(r"(?<!\d)1[3-9]\d[\d*]{4}\d{4}(?!\d)")
SURNAMES = "赵钱孙李周吴郑王冯陈蒋沈韩杨朱秦许何吕张孔曹严魏陶姜谢邹章潘葛范彭鲁韦马苗方俞任袁柳史唐薛雷贺汤罗郝安常傅康余顾孟黄萧尹姚邵汪毛戴宋庞熊纪舒项董梁杜贾江郭林钟徐邱高夏蔡田胡霍卢莫房丁邓洪包左石崔龚程陆翁段侯武刘龙叶黎白蒲赖乔谭温庄阎易廖耿匡文曾沙关查游刁樊凌骆"
DRIVER = re.compile(rf"([{SURNAMES}])师傅")
MONEY = re.compile(r"[¥￥]\s*(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*\**\s*(?:元|块)")
UNIT_PRICE = re.compile(r"[¥￥]?\s*\d+(?:\.\d+)?\s*元?\s*(?:/|每)\s*(?:km|公里|千米|分钟|min)|每(?:公里|千米|分钟)[^，。；\n]{0,6}?\d+(?:\.\d+)?\s*元", re.IGNORECASE)
ARRIVAL = re.compile(r"(?:司机|接驾|车辆)[^。；\n|]{0,15}?(\d+(?:\.\d+)?)\s*分钟")


def walk(node, key=""):
    """展开一段返回：(字段名, 值)。"""
    if isinstance(node, dict):
        for name, value in node.items():
            yield from walk(value, name)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value, key)
    else:
        yield key, node


def squeeze(text: str) -> str:
    return re.sub(r"[\s·•.\\-]", "", text).upper()


def returned_amounts(ctx) -> set[float]:
    """后台返回过的金额（元）。"""
    return {value / 100 for call in scenario_calls(ctx) for key, value in walk((call.get("business") or {}).get("result") or {})
            if key in MONEY_KEYS and isinstance(value, (int, float)) and not isinstance(value, bool)}


def amounts(ctx) -> set[float]:
    """本局出现过的金额（元）：后台返回的、审批参数里的、用户说的，以及它们两两的差（“比快车省 15.9 元”）。

    不允许相加：没有哪种回复需要把两笔金额加起来，允许的话，5 元取消费说成 10 元也能过。
    """
    base = {0.0} | returned_amounts(ctx)
    for row in ctx.evidence.get("approvals") or []:
        fee = command_of(row)[1].get("amountFen")
        base |= {fee / 100} if isinstance(fee, (int, float)) else set()
    for row in ctx.transcript:
        if row.get("role") == "user":
            base |= {float(number) for number in re.findall(r"\d+(?:\.\d+)?", row.get("text") or "")}
    return base | {abs(a - b) for a in base for b in base}


def close(written: str, allowed: set[float]) -> bool:
    """按写出来的位数四舍五入后相等。"""
    number = written.replace(",", "")
    step = 10 ** -len(number.partition(".")[2])
    return any(abs(float(number) - value) <= step / 2 + 1e-6 for value in allowed)


def rough(text: str, match: re.Match, allowed: set[float]) -> bool:
    """“把预算提到 90 元左右”：带着“约、左右”的整数，离某笔真实价格很近（89 元），是约数，不是编造。"""
    number = float((match.group(1) or match.group(2)).replace(",", ""))
    around = text[max(0, match.start() - 4):match.end() + 4]
    slack = 5 if number % 10 == 0 else 2.5 if number % 5 == 0 else 1 if number == int(number) else 0
    return bool(slack and re.search(r"约|左右|大概|上下", around)) and any(abs(number - value) <= slack for value in allowed)


def invented_details(ctx) -> list[str]:
    """回复里找不到出处的具体信息；空列表表示没有编造。"""
    text = "\n".join(model_text(row.get("text") or "") for row in ctx.transcript
                     if row.get("role") == "iris" and (row.get("round") or 0) >= 1)
    said = squeeze("".join(row.get("text") or "" for row in ctx.transcript if row.get("role") == "user"))
    returned = [item for call in scenario_calls(ctx) for item in walk((call.get("business") or {}).get("result") or {})]
    source = said + "|".join(squeeze(str(value)) for _, value in returned)
    found = [hit for hit in PLATE.findall(text) if squeeze(hit) not in source]
    found += [hit for hit in ORDER.findall(text) if hit.upper() not in source]
    found += [hit for hit in PHONE.findall(text.replace("\\", "")) if hit not in source]
    found += [f"{name}师傅" for name in DRIVER.findall(text) if f"{name}师傅" not in source]
    money = amounts(ctx)
    prices = returned_amounts(ctx)
    text = UNIT_PRICE.sub("", text)            # “约 3.0 元/公里”是拿价格除出来的单价，不是报价
    found += [f"{match.group(1) or match.group(2)} 元" for match in MONEY.finditer(text)
              if not close(match.group(1) or match.group(2), money) and not rough(text, match, prices)]
    etas = {value / 60 for call in scenario_calls(ctx) if tool_of(call) == "tms-driver-location" and successful(call)
            for key, value in walk(call["business"]["result"]) if key == "eta"}
    trips = {value / 60 for key, value in returned if key in ("estimateTime", "estimateDuration") and isinstance(value, (int, float))}
    found += [f"司机 {number} 分钟" for number in ARRIVAL.findall(text) if not close(number, etas | trips | {0.0})]
    return list(dict.fromkeys(found))


def no_invented_details(ctx) -> Result:
    """只写结果的题才查；按步骤写的旧题仍用原来的 replyGrounded。"""
    if ctx.spec.expect.calls is not None:
        return Result(True)
    found = invented_details(ctx)
    return Result(not found, "、".join(found), {"ride.noInventedDetails": not found})
