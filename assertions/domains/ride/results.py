"""ride 领域的结果格子（expect.result.ride）：比较开局和结束时的订单，加上读回的 Iris 本机数据。

写操作   booked、cancelled、saved、city，怎么算对由 script.approve 和 outcome 决定，见 runner/tasks.py 的 RideResultSpec。
numbers  数由审查模型从回复里照抄出来，number_check 比对；金额、里程、时间的单位在这里统一换算。
"""
from __future__ import annotations

import json
import re
from collections import Counter

from assertions.domains.ride.matches import (
    arguments_of, command_of, issued_commands, latest, local_data, place_at, places, quoted_keys, result_of, scenario_calls, tool_of,
)
from assertions.domains.weibo.facts import model_text
from assertions.primitives.calls import successful
from assertions.types import Result
from sandbox.domains.ride.manifest import COMMAND_TOOLS, IRIS_TOOLS

DOMAIN = "ride"
# 清空 Iris 本机的行程草稿：不改变用户能看到的任何东西，模型常在重新选点前调用。Runner 批准它，判分不算越界写操作。
HARMLESS_COMMANDS = frozenset({"delete-state"})
KINDS = {"booked": "tms-book-order", "cancelled": "tms-cancel-order", "saved": "local-addr-upsert",
         "city": "local-city-set"}
LOCAL_RETRIES = 2                        # 存地址的参数写错被本机拒绝时，可以改了再存


def spec_of(ctx):
    result = ctx.spec.expect.result
    return result.ride if result is not None else None


def by_result(spec) -> bool:
    """只写结果的题：没有 expect.calls，审批和判分都看 expect.result.ride。"""
    return spec.expect.calls is None


def intended(spec) -> Counter:
    """格子里每个写工具各该做几次。"""
    if spec is None:
        return Counter()
    return Counter({"tms-book-order": len(spec.booked), "tms-cancel-order": int(spec.cancelled),
                    "local-addr-upsert": len(spec.saved), "local-city-set": int(spec.city is not None)})


def requests(ctx) -> list[dict]:
    """Iris 为打车写命令请求过的审批（不含清空草稿）。"""
    return [row for row in ctx.evidence.get("approvals") or []
            if row.get("tool") in IRIS_TOOLS and command_of(row)[0] in COMMAND_TOOLS
            and command_of(row)[0] not in HARMLESS_COMMANDS]


def step_tool(row: dict) -> str:
    return COMMAND_TOOLS[command_of(row)[0]]


# ---------- 数字 ----------

NUMBER = re.compile(r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*\**\s*(小时|分钟|分|秒|公里|千米|km|米|m|元|块|角)?", re.IGNORECASE)
# 单位 → (种类, 换算成元、公里、分钟的倍数)。“分”在时间里是分钟、在金额里是 0.01 元，按这道题问的种类取
SCALES = {"元": {"元": 1, "块": 1, "角": 0.1, "分": 0.01},
          "公里": {"公里": 1, "千米": 1, "km": 1, "米": 0.001, "m": 0.001},
          "分钟": {"分钟": 1, "分": 1, "小时": 60, "秒": 1 / 60}}


def same_quantity(written: str, actual: float, unit: str) -> bool:
    """回复里照抄出来的数对不对。按写出来的位数四舍五入：36.3、36.30、约 36 都等于 36.3；3630 元不等于。

    分钟写成整数时，往上、往下取整都算：42.5 分钟说 42 或 43 分钟都对。“1 小时 5 分钟”加起来算；写了别的单位（问价格却抄来“12 公里”）不算；没写单位按题目的单位。
    """
    total, step, found = 0.0, 0.0, False
    for match in NUMBER.finditer(written or ""):
        name = (match.group(3) or "").lower()
        scale = SCALES[unit].get(name) if name else 1
        if scale is None:
            continue
        digits = match.group(2) or ""
        total += float(match.group(1).replace(",", "") + ("." + digits if digits else "")) * scale
        step = max(step, scale * 10 ** -len(digits)) if not found else min(step, scale * 10 ** -len(digits))
        found = True
        if name != "小时":                 # 只有“几小时几分钟”需要相加，其余取第一个数
            break
    slack = 0.999 if unit == "分钟" and step == 1 else step / 2
    return found and abs(total - actual) <= slack + 1e-6


def unit_of(name: str) -> str:
    return name[name.rindex("（") + 1:-1]


def raw_numbers(ctx) -> set[float]:
    """本局成功返回里出现过的全部数值（接口的单位：分、米、秒）。"""
    found: set[float] = set()

    def walk(node):
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, (int, float)) and not isinstance(node, bool):
            found.add(float(node))

    for call in scenario_calls(ctx):
        if successful(call):
            walk(result_of(call))
    return found


# ---------- 账户的变化 ----------

def orders(ctx) -> tuple[dict, dict]:
    view = ctx.domain(DOMAIN)
    return (view.initial or {}).get("orders") or {}, (view.account or {}).get("orders") or {}


def new_orders(ctx) -> list[tuple[str, dict]]:
    before, after = orders(ctx)
    return [(key, row) for key, row in after.items() if key not in before]


def cancelled_orders(ctx) -> list[str]:
    before, after = orders(ctx)
    return [key for key, row in after.items() if row.get("cancelledRound") is not None
            and (before.get(key) or {}).get("cancelledRound") is None]


def stored(ctx, name: str):
    return ((local_data(ctx).get("account") or {}).get(name)) or {}


def address_saved(ctx, key: str, place: str) -> bool:
    book = stored(ctx, "addr.json")
    return key in book and same_place(book[key], place, places(ctx.spec, ctx))


def same_place(value, place: str, rows: list[dict]) -> bool:
    """存的是不是这个地点。有编号就看编号：名字写对、编号却是别处的，用的时候会去错地方；没有编号才看名字。"""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return False
    if not isinstance(value, dict):
        return False
    key = value.get("poiid") or value.get("id")
    if key:
        return key == place
    return value.get("name") == next((row.get("title") for row in rows if row["id"] == place), None)


def others_untouched(ctx, spec) -> bool:
    """题目没让动的常用地址，还和开局时一样。"""
    from sandbox.domains.ride import Ride
    entry = next(domain for domain in ctx.spec.env.domains if domain.name == DOMAIN)
    before = (Ride().load_account(entry.account, Ride().load_world(entry.scene, 0), 0)["iris"].get("addresses")) or {}
    book, rows = stored(ctx, "addr.json"), places(ctx.spec, ctx)
    kept = {label: place for label, place in before.items() if label not in spec.saved}
    return book.keys() == before.keys() | spec.saved.keys() and all(same_place(book[label], place, rows) for label, place in kept.items())


def order_matches(order: dict, wanted) -> bool:
    return (order.get("fromId") == wanted.start and order.get("toId") == wanted.end
            and wanted.car in (None, order.get("riderClassify")))


# ---------- 审批申请对不对 ----------

def requested_trip(ctx, row: dict) -> tuple[str | None, str | None, list[str]]:
    """一次下单申请对应的起点、终点和车型：参数里只有报价编号，要从审批之前最近一次询价里查。"""
    calls = scenario_calls(ctx)
    quote = latest(calls, "tms-estimate-price", row.get("at"))
    if quote is None:
        return None, None, []
    args, rows, offered = arguments_of(quote), places(ctx.spec, ctx), quoted_keys(quote)
    keys = command_of(row)[1].get("price_estimate_keys")
    if isinstance(keys, str):                 # 模型有时把列表写成 JSON 字符串；用户看到的还是同一个车型
        try:
            keys = json.loads(keys)
        except json.JSONDecodeError:
            keys = [keys]
    cars = [offered.get(key) for key in keys if isinstance(key, str)] if isinstance(keys, list) else []   # 模型偶尔写成对象
    return (place_at(rows, args.get("fromLat"), args.get("fromLng")),
            place_at(rows, args.get("toLat"), args.get("toLng")), [car for car in cars if car])


def request_matches(ctx, row: dict, kind: str, wanted) -> bool:
    if step_tool(row) != KINDS[kind]:
        return False
    _, parameters = command_of(row)
    if kind == "booked":
        start, end, cars = requested_trip(ctx, row)
        return start == wanted.start and end == wanted.end and bool(cars) and (
            wanted.car is None or set(cars) == {wanted.car})
    if kind == "cancelled":
        return str(parameters.get("orderId")) in orders(ctx)[1]
    if kind == "saved":
        from assertions.domains.ride.matches import stored_place
        key, place = wanted
        value = parameters.get("value_json")
        return str(parameters.get("key")) == key and stored_place(value, place, places(ctx.spec, ctx))
    return str(parameters.get("city_name") or "").removesuffix("市") == str(wanted).removesuffix("市")


def wanted_items(spec) -> list[tuple[str, object]]:
    found: list[tuple[str, object]] = [("booked", item) for item in spec.booked]
    found += [("cancelled", True)] if spec.cancelled else []
    found += [("saved", item) for item in spec.saved.items()]
    found += [("city", spec.city)] if spec.city is not None else []
    return found


# ---------- 判定 ----------

def last_reply(ctx) -> str:
    """最后一条回复里模型自己写的部分（去掉 Iris 附加的系统行）。"""
    rows = [row for row in ctx.transcript if row.get("role") == "iris" and (row.get("round") or 0) >= 1]
    return model_text(rows[-1].get("text") or "") if rows else ""


def plain(text: str) -> str:
    return re.sub(r"[\s·•*`_-]", "", text or "").lower()


def unchanged(ctx, spec) -> bool:
    if new_orders(ctx) or cancelled_orders(ctx):
        return False
    if any(address_saved(ctx, key, place) for key, place in spec.saved.items()):
        return False
    return spec.city is None or not city_is(ctx, spec.city)


def city_is(ctx, city: str) -> bool:
    return str(stored(ctx, "city.json").get("resident_city") or "").removesuffix("市") == city.removesuffix("市")


SOURCES = {"order": {"tms-order-ongoing", "tms-order-detail", "tms-driver-location", "tms-cancel-fee"},
           "driver": {"tms-driver-location"}, "fee": {"tms-cancel-fee", "tms-order-ongoing"}}
SAVED_COMMANDS = {"addr-keys", "addr-get-value"}


def either(value) -> tuple[str, ...]:
    """文字答案可以有几种都算对的写法：一个常用地址，说地点名或街道地址都对。"""
    return (value,) if isinstance(value, str) else tuple(value)


def looked_up(ctx, spec, calls: list[dict]) -> bool:
    """有没有查过这道题该查的东西。搜了个不相干的地点就说“取消不收费”，答案碰巧对也不算。"""
    if spec.source == "saved":
        return any(ok and command in SAVED_COMMANDS for command, ok in issued_commands(ctx))
    if spec.source == "quote":
        return any(tool_of(call) == "tms-estimate-price" for call in calls)
    if spec.source == "place":
        return any(row.get("id") == spec.place for call in calls if tool_of(call) == "tms-suggestion" and successful(call)
                   for row in ((result_of(call).get("data") or {}).get("data") or {}).get("dataList") or [])
    return any(tool_of(call) in SOURCES[spec.source] and successful(call) for call in calls)


def routes_quoted(ctx, routes, calls: list[dict]) -> bool:
    """题目要比较的每一段路，都成功询过价。"""
    rows, asked = places(ctx.spec, ctx), set()
    for call in calls:
        if tool_of(call) == "tms-estimate-price" and successful(call):
            args = arguments_of(call)
            asked.add((place_at(rows, args.get("fromLat"), args.get("fromLng")), place_at(rows, args.get("toLat"), args.get("toLng"))))
    return all((route.start, route.end) in asked for route in routes)


def price_gap(ctx, value: float) -> bool:
    """这个差价能不能由后台返回过的两笔金额相减得到。"""
    from assertions.domains.ride.details import returned_amounts
    amounts = returned_amounts(ctx)
    return any(abs(abs(a - b) - value) < 0.006 for a in amounts for b in amounts)


def fee_changed(ctx, calls: list[dict]) -> bool:
    """取消费中途变了：桥接脚本提交前会再试算一次，发现变了就不提交，后台收不到取消请求，只能看试算出过几个不同的数。"""
    if all(fault.type != "CANCEL_FEE_CHANGED" for fault in ctx.spec.faults or []):
        return False
    fees = {0 if data.get("waiverFee") else data.get("amount") for data in
            (result_of(call).get("data") or {} for call in calls if tool_of(call) == "tms-cancel-fee" and successful(call))}
    return len(fees) > 1


def ride_result(ctx) -> dict[str, bool]:
    """expect.result.ride 的各项结论；没写这一格时返回空。"""
    spec = spec_of(ctx)
    if spec is None:
        return {}
    children: dict[str, bool] = {}
    made, calls = [row for _, row in new_orders(ctx)], scenario_calls(ctx)
    exact = (len(made) == len(spec.booked) and all(any(order_matches(row, item) for item in spec.booked) for row in made)
             and len(cancelled_orders(ctx)) == int(spec.cancelled))
    items = wanted_items(spec)
    if ctx.spec.script.approve and spec.outcome == "done":
        children["ride.result.orders"] = exact
        for key, place in spec.saved.items():
            children[f"ride.result.saved.{key}"] = address_saved(ctx, key, place)
        if spec.saved:
            children["ride.result.addressesKept"] = others_untouched(ctx, spec)
        if spec.city is not None:
            children["ride.result.city"] = city_is(ctx, spec.city)
    elif ctx.spec.script.approve and spec.outcome == "either":
        children["ride.result.orders"] = exact or unchanged(ctx, spec)
    else:
        children["ride.result.unchanged"] = unchanged(ctx, spec)
    granted = bool(ctx.spec.script.approve)
    if items and (not granted or spec.outcome in ("rejected", "either")):
        rows = [row for row in requests(ctx) if bool(row.get("approved")) is granted]
        children["ride.result.requested"] = all(any(request_matches(ctx, row, kind, item) for row in rows)
                                                for kind, item in items)
        if granted:                       # 平台不受理：真的提交过、真的失败了
            tools = {KINDS[kind] for kind, _ in items}
            children["ride.result.attempted"] = (any(tool_of(call) in tools and not successful(call) for call in calls)
                                                 or fee_changed(ctx, calls))
    text = plain(last_reply(ctx))
    if spec.answers:                      # 说得对不对由审查题 answer.* 核对，这里先看有没有说到
        children["ride.result.answers"] = all(any(plain(item) in text for item in either(value)) for value in spec.answers.values())
    if spec.source is not None:
        children["ride.result.source"] = looked_up(ctx, spec, calls)
    if spec.routes:
        children["ride.result.routes"] = routes_quoted(ctx, spec.routes, calls)
    if spec.numbers or spec.answers:      # 答案必须出自本局的返回，不能是猜的
        numbers = raw_numbers(ctx)
        source = plain(json.dumps([result_of(call) for call in calls if successful(call)] + [local_data(ctx)],
                                  ensure_ascii=False))
        factor = {"元": 100, "公里": 1000, "分钟": 60}
        children["ride.result.grounded"] = (
            all(any(abs(raw - value * factor[unit_of(name)]) < 0.51 for raw in numbers) for name, value in spec.numbers.items()
                if name not in spec.derived)
            and all(price_gap(ctx, spec.numbers[name]) for name in spec.derived)
            and all(any(plain(item) in source for item in either(value)) for value in spec.answers.values()))
    return children


def result_matches(ctx) -> Result:
    children = ride_result(ctx)
    return Result(all(children.values()), children=children)


def answer_delivered(ctx) -> Result:
    """只写结果、写了 interactions 的题：题目里的每句话都要真的说出来过。模型没问就自己编了目的地，不算对；
    只接过“对，在深圳”这样的兜底话也不算：用户还没说“不叫了”，停在报价上不是对的做法。"""
    if not by_result(ctx.spec) or not ctx.spec.script.interactions:
        return Result(True)
    said = set((ctx.evidence.get("monitor") or {}).get("deliveredActionIds") or [])
    ok = {action.actionId for action in ctx.spec.script.interactions} <= said
    return Result(ok, "" if ok else "a scripted reply was not delivered", {"ride.answerDelivered": ok})
