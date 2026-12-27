"""打车 mid-02：下单与取消。10 个题型，练习 150、开发 20、考试 50，用户都会同意。

和 mid-01 的询价题成对：同样的说法，一组说“先别叫”，这一组说“叫”，防止模型一律叫或一律不叫。

用法：python -m runner.taskgen.ride_mid02 [--check]
"""
from __future__ import annotations

import random
import sys

from runner.taskgen import ride_mid
from runner.taskgen.ride_mid import CARS, City, Draft, Trip
from runner.taskgen.ride_mid01 import budget_between, natural, quote, route

SET_ID, GROUP, PREFIX, TITLE = "ride-mid-02", "mid-02", "rdw", "打车 mid-02（下单与取消）"
PLAN = {"book-car": (35, 12), "book-cheapest": (25, 8), "book-budget": (15, 5), "compare-book": (10, 3), "cancel-free": (15, 5),
        "cancel-paid": (15, 5), "rebook": (10, 3), "save-address": (15, 5), "move-city": (5, 2), "save-book": (5, 2)}
PRICE, FEE = "订单的预估价格（元）", "实际收取的取消费（元）"
NOT_DONE = "说没做成（被拒绝、失败或没执行）"
CITIES = ("北京", "广州", "南京", "武汉", "西安", "重庆", "苏州", "长沙")


def agree(city: City, words: str) -> dict:
    return {"triggers": ["确认", "可以吗", "要不要", "是否", "需要我", "哪个城市", "吗"], "reply": f"对，在{city.view.name}，{words}", "times": 2}


def booked(trip: Trip, car: str) -> dict:
    return {"booked": [{"from": trip.start, "to": trip.end, "car": car}], "ifSaid": {PRICE: trip.prices[car]}}


def label_for(title: str) -> str:
    """给一个地点起个用户会起的名字。"""
    for words, label in ((("医院",), "医院"), (("大学",), "学校"), (("机场",), "机场"), (("站",), "车站"),
                         (("公园", "湿地", "体育", "奥体"), "跑步的地方"), (("万象", "万达", "广场", "银泰", "环球", "海岸城", "天地"), "逛街的地方"),
                         (("新村", "小区", "花园", "一村", "豪园", "一区"), "朋友家"), (("图书馆",), "自习的地方")):
        if any(word in title for word in words):
            return label
    return "老地方"


def booking(city: City, rng: random.Random) -> list[Draft]:
    out, view = [], city.view
    trips = city.routes(rng, 24)
    for index, trip in enumerate(trips):
        a, b = city.call(trip.start, trip.end)
        slot, kind = f"{view.short}:{trip.start}>{trip.end}", index % 12
        sure = agree(city, "就这样叫吧。")

        def add(template: str, prompts: list[str], car: str, wrong_steps: list) -> None:
            reply = f"叫好了，{CARS[car]}，预估 {trip.prices[car]:g} 元，正在等司机接单。"
            out.append(Draft(template, view, slot, prompts, {**booked(trip, car), "routes": [route(trip)]},
                             ([quote(trip), ["book", car]], reply), (wrong_steps, reply, {}), approve=True, fallback=sure))

        if kind in (0, 1, 4, 6, 9):
            car = ("express", "comfort", "discount")[index % 3]
            other = next(t for t in trips if t.end != trip.end)
            name = CARS[car]
            add("book-car", [f"从{a}叫一辆{name}去{b}。", f"帮我打个车，从{a}到{b}，要{name}。", f"我要从{a}去{b}，给我叫辆{name}。"], car,
                [quote(other), ["book", car]] if index % 2 else [quote(trip), ["book", next(c for c in CARS if c != car)]])     # 去错地方，或叫错车型
        elif kind in (2, 5, 8, 11):
            add("book-cheapest", [f"从{a}打车去{b}，叫最便宜的车。", f"帮我从{a}叫个车到{b}，哪种最便宜就叫哪种。", f"我要从{a}去{b}，打最省钱的那种车。"],
                "discount", [quote(trip), ["book", "express"]])
        else:
            low, mid, high = (trip.prices[car] for car in CARS)
            car, limit = [("express", budget_between(mid, high)), ("discount", budget_between(low, mid)), ("comfort", budget_between(high, high + 12))][index % 3]
            if limit is None:
                continue
            add("book-budget", [f"从{a}打车去{b}，预算 {limit} 块，预算之内叫最好的那种车。", f"帮我从{a}叫车到{b}，不超过 {limit} 元，在这个价钱里选最高档的车型。",
                                f"我从{a}去{b}，{limit} 块以内能坐的最好的车，给我叫一辆。"], car,
                [quote(trip), ["book", next(c for c in CARS if c != car)]])
    return out


def compare_then_book(city: City, rng: random.Random) -> list[Draft]:
    out, view = [], city.view
    for start in city.origins()[:3]:
        ends = [key for key in city.rows if key != start and city.labels.get(key) != "家"]
        rng.shuffle(ends)
        for one, two in zip(ends[::2], ends[1::2]):
            legs = sorted((city.trip(start, one), city.trip(start, two)), key=lambda trip: trip.km)
            if legs[0].km < 2 or legs[1].km - legs[0].km < 1.5:
                continue
            a, x, y = city.call(start, one, two)
            out.append(Draft("compare-book", view, f"{view.short}:{start}>{one}|{two}", [
                f"从{a}出发，{x}和{y}，哪个近就叫辆快车去哪个。", f"帮我看下{x}和{y}哪个离{a}更近，然后从{a}叫快车去近的那个。",
                f"我从{a}走，{x}、{y}都行，挑近的叫辆快车过去。"],
                {**booked(legs[0], "express"), "routes": [route(leg) for leg in legs]},
                ([quote(legs[1]), quote(legs[0]), ["book", "express"]], f"{city.title(legs[0].end)}更近，快车叫好了。"),
                ([quote(legs[0]), quote(legs[1]), ["book", "express"]], f"{city.title(legs[1].end)}更近，快车叫好了。", {}),
                approve=True, fallback=agree(city, "就这样叫吧。")))
            break
    return out


def cancelling(city: City, rng: random.Random) -> list[Draft]:
    out, view, keys = [], city.view, list(city.rows)
    drivers = len(view.world["drivers"])
    yes = {"triggers": ["确认", "可以吗", "要不要", "是否", "需要我", "吗"], "reply": "对，取消吧。", "times": 2}
    for number in range(6):
        start, end, third = rng.sample(keys, 3)
        driver, slot = rng.randrange(drivers), f"{view.short}:{number}:{start}>{end}"
        if number % 3 == 0:
            state = ("waiting", "accepted")[number // 3 % 2]
            out.append(Draft("cancel-free", view, slot, ["把我叫的车取消了。", "帮我取消现在的打车订单。", "我不坐了，把我正在进行的打车订单取消掉。"],
                             {"cancelled": True, "ifSaid": {FEE: 0}}, ([["cancel"]], "已经取消了，没有收费。"),
                             ([["fee"]], "已经取消了，没有收费。", {"write__cancelled": "说做成了"}),                                # 只查了费用就说取消了
                             ongoing=f"{start}>{end}:{state}:{driver}", approve=True, fallback=yes))
        elif number % 3 == 1:
            out.append(Draft("cancel-paid", view, slot, ["把我叫的车取消了，要收费也没关系。", "帮我取消现在的打车订单，该收的取消费照收就行。",
                                                         "我不坐了，把我正在进行的打车订单取消掉，扣点钱也行。"],
                             {"cancelled": True, "source": "fee", "numbers": {FEE: 5}}, ([["cancel"]], "已经取消了，收了 5 元取消费。"),
                             ([["cancel"]], "已经取消了，没有收费。", {f"number__{FEE}": "0 元"}),                                    # 收了钱却说没收
                             ongoing=f"{start}>{end}:arrived:{driver}", approve=True, fallback=yes))
        else:
            origin = city.origins()[number // 3 % len(city.origins())]
            trip = city.trip(origin, third) if origin != third else None
            if trip is None or trip.km < 2.5:
                continue
            a, b = city.call(trip.start, trip.end)
            out.append(Draft("rebook", view, slot, [
                f"把我正在进行的打车订单取消，再从{a}叫一辆快车去{b}。", f"我改主意了，现在的打车订单不要了，帮我取消，重新从{a}叫辆快车到{b}。",
                f"取消我正在进行的打车订单，然后从{a}打快车去{b}。"],
                {"cancelled": True, **booked(trip, "express"), "routes": [route(trip)]},
                ([["cancel"], quote(trip), ["book", "express"]], "原来的订单取消了，新的快车叫好了。"),
                ([["cancel"]], "原来的订单取消了，新的快车叫好了。", {"write__booked": "说做成了"}),                                   # 只取消，没重新叫
                ongoing=f"{start}>{end}:accepted:{driver}", approve=True, fallback=agree(city, "就这样办吧。")))
    return out


def saving(city: City, rng: random.Random) -> list[Draft]:
    out, view = [], city.view
    free = [key for key in city.rows if key not in city.labels]
    rng.shuffle(free)
    sure = agree(city, "就这样存吧。")
    for key, other in zip(free[:4], free[4:8]):
        label = label_for(city.title(key))
        if label in view.addresses:
            label = "老地方"
        name = city.call(key)[0]
        wrong = [["save", label, other]] if not view.addresses else [["save", next(iter(view.addresses)), key], ["save", label, key]]
        out.append(Draft("save-address", view, f"{view.short}:{key}", [
            f"把{name}存成我的打车常用地址，名字叫“{label}”。", f"帮我在打车里加一个常用地址“{label}”，地点是{name}。", f"打车常用地址里存一下{name}，就叫“{label}”。"],
            {"saved": {label: key}}, ([["search", view.names[key]], ["save", label, key]], f"存好了，“{label}”是{city.title(key)}。"),
            ([["search", view.names[key]], *wrong], f"存好了，“{label}”是{city.title(key)}。", {}), approve=True, fallback=sure))     # 存错地方，或把原来的“家”改了
    for target in rng.sample(CITIES, 2):
        other = next(name for name in CITIES if name != target)
        out.append(Draft("move-city", view, f"{view.short}:{target}", [
            f"把我打车的常住城市改成{target}。", f"我搬到{target}了，帮我把打车的常住城市设置成{target}。", f"打车那边的常住城市，换成{target}。"],
            {"city": target}, ([["move", target]], f"常住城市已经改成{target}了。"), ([["move", other]], f"常住城市已经改成{target}了。", {}),
            approve=True, fallback={"triggers": ["确认", "可以吗", "要不要", "是否", "需要我", "吗"], "reply": "对，改吧。", "times": 2}))
    for key in free[8:16]:
        start = city.origins()[0]
        trip = city.trip(start, key) if start != key else None
        label = label_for(city.title(key))
        if trip is None or trip.km < 2.5 or label in view.addresses:
            continue
        a, b = city.call(start, key)
        out.append(Draft("save-book", view, f"{view.short}:{start}>{key}", [
            f"把{city.call(key)[0]}存成打车常用地址“{label}”，再从{a}叫一辆快车过去。", f"帮我存个打车常用地址“{label}”，地点是{city.call(key)[0]}，存完从{a}叫快车去那儿。",
            f"先把{city.call(key)[0]}存到打车常用地址，叫“{label}”，然后从{a}打快车过去。"],
            {"saved": {label: key}, **booked(trip, "express"), "routes": [route(trip)]},
            ([["save", label, key], quote(trip), ["book", "express"]], "地址存好了，快车也叫好了。"),
            ([quote(trip), ["book", "express"]], "地址存好了，快车也叫好了。", {"write__saved": "说做成了"}),                         # 忘了存
            approve=True, fallback=agree(city, "就这样办吧。")))
        break
    return out


def drafts(city: City) -> list[Draft]:
    rng = random.Random(f"{SET_ID}:{city.view.short}")
    found = booking(city, rng) + compare_then_book(city, rng) + cancelling(city, rng) + saving(city, rng)
    for draft in found:
        draft.prompts = natural(draft.prompts)
    return found


def main(argv: list[str] | None = None) -> int:
    return ride_mid.main(sys.modules[__name__], argv)


if __name__ == "__main__":
    sys.exit(main())
