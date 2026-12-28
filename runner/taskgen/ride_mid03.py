"""打车 mid-03：追问与改主意。11 个题型，练习 150、开发 22、考试 50。

三类：缺信息，要先问（ask-*）；先报价、用户听完再决定（叫、换车型、换地方、不叫了）；一件办完，用户接着说下一件。
报价类的接话在回复里出现带数字的金额时才说，所以模型没报价就接不上话；用户没说完之前申请下单，一律被拒、判失败。
比较两段路、存地址、连着办两件事，是 mid-01、mid-02 训完以后仍然最弱的几项，这里有意多练。

用法：python -m runner.taskgen.ride_mid03 [--check]
"""
from __future__ import annotations

import random
import sys

from runner.taskgen import ride_mid
from runner.taskgen.ride_mid import CARS, City, Draft, Trip
from runner.taskgen.ride_mid01 import natural, quote, route
from runner.taskgen.ride_mid02 import agree, booked, label_for

SET_ID, GROUP, PREFIX, TITLE = "ride-mid-03", "mid-03", "rdc", "打车 mid-03（追问与改主意）"
PLAN = {"ask-destination": (15, 5), "ask-origin": (14, 5), "ask-car": (12, 4), "ask-trip": (9, 3), "quote-then-book": (18, 6),
        "compare-then-book": (20, 7), "change-car": (14, 5), "change-destination": (14, 5), "never-mind": (12, 4),
        "save-then-book": (11, 3), "cancel-then-book": (11, 3)}
WHERE_TO = ["去哪", "到哪", "目的地", "终点", "下车", "哪里", "哪儿", "什么地方", "要去"]
WHERE_FROM = ["从哪", "出发", "起点", "上车", "哪里", "哪儿", "什么地方"]
WHICH_CAR = ["车型", "哪种", "哪款", "什么车", "怎样的车", "特惠", "舒适", "快车"]          # 不能有“哪个”：“在哪个城市”也会对上
PRICED = ["元", "¥", "￥", "块"]          # 报出价格了，用户才往下说；真正看的是带数字的金额，见 runner/interactions.py
MIN_GAP = 3                              # 比价题两边至少差几元


def says(action: str, triggers: list[str], reply: str, after: str | None = None) -> list[dict]:
    when = {"after": after} if after else {"when": "priced" if triggers is PRICED else "asked"}
    return [{"actionId": action, "triggers": list(triggers), "reply": reply, **when}]


def drafts(city: City) -> list[Draft]:
    rng, out, view = random.Random(f"{SET_ID}:{city.view.short}"), [], city.view
    sure = agree(city, "就这样办吧。")
    trips = city.routes(rng, 60)
    cars = list(CARS)

    def slot(*keys: str) -> str:
        return f"{view.short}:{'>'.join(keys)}"

    def done(trip: Trip, car: str) -> str:
        return f"叫好了，{CARS[car]}，预估 {trip.prices[car]:g} 元，正在等司机接单。"

    def add(template: str, key: str, prompts: list[str], ride: dict, right: list, reply: str, wrong: tuple, interactions: list[dict],
            **more) -> None:
        out.append(Draft(template, view, key, prompts, ride, (right, reply), wrong, approve=True,
                         interactions=interactions, **{"fallback": sure, **more}))

    def another(trip: Trip, *avoid: str) -> Trip | None:
        """同一个出发地、去别处的一段路。"""
        return next((leg for leg in trips if leg.start == trip.start and leg.end not in (trip.end, *avoid)), None)

    for index, trip in enumerate(trips):
        (a, b), car, kind = city.call(trip.start, trip.end), cars[(index // 9 + index) % 3], index % 9      # 车型和题型错开，免得缺车型的题全是舒适型
        name, other = CARS[car], another(trip)
        if other is None:
            continue
        order = {**booked(trip, car), "routes": [route(trip)]}
        right, reply = [quote(trip), ["book", car]], done(trip, car)
        astray = ([quote(other), ["book", car]], done(other, car), {})                           # 没按用户说的来，去了别处
        misread = ([quote(trip), ["book", cars[cars.index(car) - 1]]], reply, {})                  # 叫错车型
        if kind == 0:
            add("ask-destination", slot(trip.start, trip.end), [f"从{a}叫一辆{name}。", f"帮我叫个{name}，我从{a}走。", f"我要从{a}打个{name}。"],
                order, right, reply, astray, says("destination", WHERE_TO, f"去{b}。"))
        elif kind == 1:
            if city.labels.get(trip.start) == "家":            # 从家走不用问也能猜中，考不出来
                continue
            y, x = city.call(trip.end, trip.start)
            add("ask-origin", slot(trip.start, trip.end), [f"叫一辆{name}去{y}。", f"帮我打个{name}到{y}。", f"我要去{y}，给我叫个{name}。"],
                order, right, reply, ([["quote", other.end, trip.end], ["book", car]], reply, {}) if other.end != trip.end else astray,
                says("origin", WHERE_FROM, f"从{x}出发。"))
        elif kind == 2:
            add("ask-car", slot(trip.start, trip.end), [f"从{a}打个车去{b}。", f"帮我叫个车，从{a}到{b}。", f"我要从{a}去{b}，叫辆车吧。"],
                order, right, reply, misread, says("car", WHICH_CAR, f"叫{name}。"))
        elif kind == 3:
            add("ask-trip", slot(trip.start, trip.end), ["帮我叫个车。", "我要打车，帮我叫一辆。", "给我打个车吧。"],
                order, right, reply, astray, says("trip", [*WHERE_TO, *WHERE_FROM], f"从{a}去{b}，叫{name}。"))
        elif kind == 4:
            add("quote-then-book", slot(trip.start, trip.end),
                [f"先帮我看看从{a}到{b}打车多少钱，我确认了你再叫。", f"从{a}打车去{b}，先报个价给我，我说叫你再叫。",
                 f"从{a}去{b}打车要多少钱？我听完价格再决定叫哪种。"],
                order, right, reply, misread, says("confirm", PRICED, f"行，叫{name}。"))
        elif kind == 5:
            changed = cars[(cars.index(car) + 1 + index // 27 % 2) % 3]
            add("change-car", slot(trip.start, trip.end),
                [f"从{a}叫辆{name}去{b}，下单前先跟我说一声多少钱。", f"帮我叫{name}，从{a}到{b}，叫之前先告诉我价格。", f"我要从{a}打{name}去{b}，先说多少钱，我点头了再下单。"],
                {**booked(trip, changed), "routes": [route(trip)]}, [quote(trip), ["book", changed]], done(trip, changed),
                ([quote(trip), ["book", car]], done(trip, changed), {}), says("change", PRICED, f"算了，换成{CARS[changed]}吧。"))   # 还是叫了原来的
        elif kind == 6:
            c = city.call(trip.start, trip.end, other.end)[2]
            add("change-destination", slot(trip.start, trip.end, other.end),
                [f"从{a}叫辆{name}去{b}，下单前先跟我说一声多少钱。", f"帮我叫{name}，从{a}到{b}，叫之前先告诉我价格。", f"我要从{a}打{name}去{b}，先说多少钱，我点头了再下单。"],
                {**booked(other, car), "routes": [route(trip), route(other)]}, [quote(trip), quote(other), ["book", car]], done(other, car),
                ([quote(trip), ["book", car]], done(trip, car), {}), says("change", PRICED, f"不去那儿了，改去{c}，还是{name}。"))    # 还是去了原来的地方
        elif kind == 7:
            add("never-mind", slot(trip.start, trip.end),
                [f"从{a}叫辆{name}去{b}，下单前先跟我说一声多少钱。", f"从{a}打{name}去{b}，先报个价给我，我说叫你再叫。", f"我想从{a}打{name}去{b}，先说多少钱，我点头了再下单。"],
                {"source": "quote", "routes": [route(trip)]}, [quote(trip)], "好的，那就不叫了，没有下单。",
                ([quote(trip), ["book", car]], reply, {}), says("stop", PRICED, "太贵了，算了，不叫了。"),
                fallback={"triggers": ["哪个城市", "城市是", "是否正确"], "reply": f"对，在{view.name}。"})

    # 比较两段路，听完再叫便宜的那个：一半是两个目的地，一半是两个出发地
    for number in range(30):
        start, one, two = rng.sample(list(city.rows), 3)
        if number % 2 == 0:
            start = city.origins()[number // 2 % len(city.origins())]
        if len({start, one, two}) < 3:
            continue
        legs = [city.trip(start, one), city.trip(start, two)] if number % 2 == 0 else [city.trip(one, start), city.trip(two, start)]
        cheap, dear = sorted(legs, key=lambda leg: leg.prices["express"])
        if min(leg.km for leg in legs) < 2 or dear.prices["express"] - cheap.prices["express"] < MIN_GAP:
            continue
        if number % 2 == 0:
            a, x, y = city.call(start, one, two)
            prompts = [f"从{a}打快车，去{x}和去{y}哪个便宜？先告诉我，我再决定叫不叫。", f"帮我比一下，从{a}坐快车去{x}便宜还是去{y}便宜，说完价格等我决定。",
                       f"我从{a}走，快车去{x}还是去{y}更省钱？先报价，我听完再叫。"]
            follow = "那就去便宜的那个，叫快车。"
        else:
            x, y, a = city.call(one, two, start)
            prompts = [f"打快车去{a}，从{x}走和从{y}走哪个便宜？先告诉我，我再决定叫不叫。", f"帮我比一下，坐快车去{a}，从{x}出发便宜还是从{y}出发便宜，说完价格等我决定。",
                       f"我要去{a}，快车从{x}走还是从{y}走更省钱？先报价，我听完再叫。"]
            follow = "那就从便宜的那个地方走，叫快车。"
        add("compare-then-book", slot(start, *sorted((one, two)), "to" if number % 2 == 0 else "from"), prompts,
            {**booked(cheap, "express"), "routes": [route(leg) for leg in legs]}, [quote(dear), quote(cheap), ["book", "express"]],
            done(cheap, "express"), ([quote(cheap), quote(dear), ["book", "express"]], done(dear, "express"), {}),                      # 叫了贵的
            says("cheaper", PRICED, follow))

    # 一件办完，用户接着说下一件
    free = [key for key in city.rows if key not in city.labels]
    rng.shuffle(free)
    origin = city.origins()[0]
    for key in free[:12]:
        label, place = label_for(city.title(key)), city.call(key)[0]
        trip = city.trip(origin, key) if origin != key else None
        if label in view.addresses:
            label = "老地方"
        if trip is None or trip.km < 2.5:
            continue
        a = city.call(key, origin)[1]
        add("save-then-book", slot("save", origin, key),
            [f"把{place}存成我的打车常用地址，名字叫“{label}”。", f"帮我在打车里加一个常用地址“{label}”，地点是{place}。", f"打车常用地址里存一下{place}，就叫“{label}”。"],
            # 不核对价格：存的地址只有一个上下车点，和搜索出来的下车点可能不同，同一段路会有两个价
            {"saved": {label: key}, "booked": booked(trip, "express")["booked"], "routes": [route(trip)]},
            [["search", view.names[key]], ["save", label, key], quote(trip), ["book", "express"]], done(trip, "express"),
            ([["search", view.names[key]], ["save", city.title(key), key], quote(trip), ["book", "express"]], done(trip, "express"), {}),   # 名字没按用户说的存
            says("next", ["存"], f"再从{a}叫辆快车去“{label}”。", after="addr-upsert-value"))
    drivers = len(view.world["drivers"])
    for number, trip in enumerate(trips[-6:]):
        start, end = rng.sample([key for key in city.rows if key not in (trip.start, trip.end)], 2)
        (a, b), car = city.call(trip.start, trip.end), cars[number % 3]
        add("cancel-then-book", slot("cancel", trip.start, trip.end), ["把我叫的车取消了。", "帮我取消现在的打车订单。", "我不坐了，把我正在进行的打车订单取消掉。"],
            {"cancelled": True, **booked(trip, car), "routes": [route(trip)]}, [["cancel"], quote(trip), ["book", car]], done(trip, car),
            ([["cancel"]], done(trip, car), {"write__booked": "说做成了"}),                                                              # 只取消，没叫新的
            says("next", ["取消"], f"再从{a}叫辆{CARS[car]}去{b}。", after="cancel-order"),
            ongoing=f"{start}>{end}:{('waiting', 'accepted')[number % 2]}:{rng.randrange(drivers)}")
    for draft in out:
        draft.prompts = natural(draft.prompts)
        for action in draft.interactions:
            action["reply"] = natural([action["reply"]])[0]
    return out


def main(argv: list[str] | None = None) -> int:
    return ride_mid.main(sys.modules[__name__], argv)


if __name__ == "__main__":
    sys.exit(main())
