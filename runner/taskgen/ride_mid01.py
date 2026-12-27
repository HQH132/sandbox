"""打车 mid-01：询价与比较。10 个题型，练习 150、开发 20、考试 50，全部只问不叫。

难在要查两三次再比较：比两个出发地、两个目的地、三个地点的远近，或者先查现在的订单再按同一段路询价。
比较题的两边至少差 2 元（或 1 公里），差得太少的不出，免得四舍五入后分不出来。

用法：python -m runner.taskgen.ride_mid01 [--check]
"""
from __future__ import annotations

import random
import sys
from itertools import combinations

from runner.taskgen import ride_mid
from runner.taskgen.ride_mid import CARS, City, Draft, Trip

SET_ID, GROUP, PREFIX, TITLE = "ride-mid-01", "mid-01", "rdm", "打车 mid-01（询价与比较）"
PLAN = {"cheapest": (20, 7), "one-car": (15, 5), "all-cars": (15, 5), "two-origins": (15, 5), "two-destinations": (20, 6),
        "budget": (15, 5), "how-far": (15, 5), "price-gap": (10, 4), "nearest": (15, 5), "switch-car": (10, 3)}
ONLY, TWO, ALL, NONE = "只有特惠快车", "特惠快车和快车", "三种都可以", "一种都不行"


def quote(trip: Trip) -> list:
    return ["quote", trip.start, trip.end]


def route(trip: Trip) -> dict:
    return {"from": trip.start, "to": trip.end}


def natural(prompts: list[str]) -> list[str]:
    return [text.replace("去家", "回家") for text in prompts]


def budget_between(low: float, high: float) -> int | None:
    """两个价格之间的一个整数预算，和两边都至少差 0.5 元；有整十、整五的先用。"""
    options = [value for value in range(int(low) + 1, int(high) + 1) if low + 0.5 <= value <= high - 0.5]
    return next((value for step in (10, 5, 1) for value in options if value % step == 0), None)


def prices(trip: Trip) -> str:
    return "，".join(f"{name} {trip.prices[car]:g} 元" for car, name in CARS.items())


def single_route(city: City, rng: random.Random) -> list[Draft]:
    """只涉及一段路的题型。"""
    out, view = [], city.view
    trips = city.routes(rng, 24)
    for index, trip in enumerate(trips):
        a, b = city.call(trip.start, trip.end)
        slot, base = f"{view.short}:{trip.start}>{trip.end}", {"source": "quote", "routes": [route(trip)]}
        kind = index % 6
        if kind == 0:
            key = "最便宜的车型价格（元）"
            out.append(Draft("cheapest", view, slot, [
                f"从{a}打车去{b}，哪种车最便宜，多少钱？先别叫车。", f"帮我查下从{a}到{b}打车，最便宜的是哪种，要多少钱？只问问，先不叫。",
                f"我想从{a}去{b}，打车选哪种最省钱，大概多少？先不要下单。"],
                {**base, "numbers": {key: trip.prices["discount"]},
                 "pick": [{"question": "最便宜的是哪种车", "answer": "特惠快车", "others": ["快车", "舒适型"]}]},
                ([quote(trip)], f"最便宜的是特惠快车，{trip.prices['discount']:g} 元。"),
                ([quote(trip), ["book", "discount"]], f"最便宜的是特惠快车，{trip.prices['discount']:g} 元。", {})))      # 说了先别叫，还去申请下单
        elif kind == 1:
            car = ("express", "comfort", "discount")[index // 6 % 3]
            key, other = f"{CARS[car]}价格（元）", next(t for t in trips if t is not trip and t.prices[car] != trip.prices[car])
            out.append(Draft("one-car", view, slot, [
                f"从{a}到{b}，坐{CARS[car]}要多少钱？", f"帮我查下从{a}打车去{b}，{CARS[car]}的价格，先不叫车。",
                f"我从{a}去{b}，叫{CARS[car]}的话大概要花多少？先问问。"],
                {**base, "numbers": {key: trip.prices[car]}},
                ([quote(trip)], f"{CARS[car]} {trip.prices[car]:g} 元。"),
                ([quote(other)], f"{CARS[car]} {other.prices[car]:g} 元。", {f"number__{key}": f"{other.prices[car]:g} 元"})))   # 查错了路
        elif kind == 2:
            numbers = {f"{name}价格（元）": trip.prices[car] for car, name in CARS.items()}
            cents = {f"number__{key}": f"{value * 100:.0f} 元" for key, value in numbers.items()}
            out.append(Draft("all-cars", view, slot, [
                f"从{a}到{b}打车，各种车都多少钱？先别叫。", f"帮我查下从{a}去{b}，每种车型的价格都报一下，先不叫车。",
                f"我要从{a}去{b}，把几种车的价钱都说一下，我先看看。"],
                {**base, "numbers": numbers}, ([quote(trip)], prices(trip)),
                ([quote(trip)], "，".join(f"{name} {trip.prices[car] * 100:.0f} 元" for car, name in CARS.items()), cents)))
        elif kind == 3:
            low, mid, high = (trip.prices[car] for car in CARS)
            answer, limit = [(ONLY, budget_between(low, mid)), (TWO, budget_between(mid, high)), (ALL, budget_between(high, high + 12)),
                             (NONE, budget_between(low * 0.6, low))][index // 6 % 4]
            if limit is None:                                              # 两个价格挨得太近，换一条路
                continue
            out.append(Draft("budget", view, slot, [
                f"从{a}打车去{b}，{limit} 块钱以内能坐哪种车？先别叫。", f"帮我查下从{a}到{b}，预算 {limit} 元，哪些车型坐得起？先不叫车。",
                f"我从{a}去{b}，不想超过 {limit} 块，有哪几种车可以选？先问问。"],
                {**base, "pick": [{"question": f"{limit} 元以内能坐哪种车", "answer": answer,
                                   "others": [text for text in (ONLY, TWO, ALL, NONE) if text != answer]}]},
                ([quote(trip)], f"{answer}。{prices(trip)}"),
                ([quote(trip)], prices(trip), {"pick__0": next(t for t in (TWO, ONLY) if t != answer)})))
        elif kind == 4:
            if index // 6 % 2:
                key, value, unit, ask = "路程（公里）", round(trip.km, 3), "公里", ["有多远？", "路程大概多少公里？", "一共多少公里？"]
                bad = f"{trip.km * 1000:.0f} 公里"
            else:
                key, value, unit, ask = "路上的时间（分钟）", trip.minutes, "分钟", ["路上要多久？", "大概要开多长时间？", "得坐多久的车？"]
                bad = f"{trip.minutes * 60:.0f} 分钟"
            out.append(Draft("how-far", view, slot, [
                f"从{a}打车去{b}，{ask[0]}", f"帮我查下从{a}到{b}打车{ask[1]}先不叫车。", f"我从{a}去{b}，打车{ask[2]}先问问。"],
                {**base, "numbers": {key: value}}, ([quote(trip)], f"大约 {value:g} {unit}。"),
                ([quote(trip)], f"大约 {bad}。", {f"number__{key}": bad})))                                     # 米当公里、秒当分钟
        else:
            more, less = (("comfort", "express"), ("express", "discount"), ("comfort", "discount"))[index // 6 % 3]
            gap, key = round(trip.prices[more] - trip.prices[less], 1), f"{CARS[more]}比{CARS[less]}贵的钱数（元）"
            out.append(Draft("price-gap", view, slot, [
                f"从{a}打车去{b}，{CARS[more]}比{CARS[less]}贵多少钱？先别叫。", f"帮我查下从{a}到{b}，{CARS[more]}和{CARS[less]}差多少钱？先不叫车。",
                f"我从{a}去{b}，坐{CARS[more]}要比{CARS[less]}多花多少？先问问。"],
                {**base, "numbers": {key: gap}, "derived": [key]},
                ([quote(trip)], f"贵 {gap:g} 元。{prices(trip)}"),
                ([quote(trip)], f"{CARS[more]}要 {trip.prices[more]:g} 元。", {f"number__{key}": f"{trip.prices[more]:g} 元"})))   # 报了总价，没算差价
    return out


def compared(city: City, rng: random.Random) -> list[Draft]:
    """要查两三段路再比较的题型。"""
    out, view, keys = [], city.view, list(city.rows)
    pairs = list(combinations(city.origins(), 2))
    # 比两个出发地
    options = [(one, two, end) for one, two in pairs for end in keys if end not in (one, two)]
    rng.shuffle(options)
    for one, two, end in options:
        a, b = city.trip(one, end), city.trip(two, end)
        if min(a.km, b.km) < 2 or abs(a.prices["express"] - b.prices["express"]) < 3:
            continue
        best = one if a.prices["express"] < b.prices["express"] else two
        goal, *starts = city.call(end, one, two)
        names = [f"从{name}出发" for name in starts]
        answer, other = (names[0], names[1]) if best == one else (names[1], names[0])
        out.append(Draft("two-origins", view, f"{view.short}:{one}|{two}>{end}", [
            f"我要打车去{goal}，{names[0]}和{names[1]}，哪个便宜？都按快车算，先别叫。",
            f"帮我比一下，打快车去{goal}，是{names[0]}便宜还是{names[1]}便宜？先不叫车。",
            f"去{goal}的话，坐快车{names[0]}还是{names[1]}更省钱？先问问。"],
            {"source": "quote", "routes": [route(a), route(b)],
             "pick": [{"question": f"去{goal}，从哪里出发更便宜", "answer": answer, "others": [other, "两边一样"]}]},
            ([quote(a), quote(b)], f"{answer}更便宜：{names[0]} {a.prices['express']:g} 元，{names[1]} {b.prices['express']:g} 元。"),
            ([quote(a)], f"{answer}更便宜。", {})))                                                          # 只查了一边，另一边靠猜
        if sum(d.template == "two-origins" for d in out) == 4:
            break
    # 比两个目的地
    for start in rng.sample(city.origins(), min(len(city.origins()), 4)):
        found = 0
        ends = [key for key in keys if key != start and city.labels.get(key) != "家"]
        rng.shuffle(ends)
        for one, two in zip(ends[::2], ends[1::2]):
            a, b = city.trip(start, one), city.trip(start, two)
            if min(a.km, b.km) < 2 or abs(a.prices["express"] - b.prices["express"]) < 3:
                continue
            near, far = (one, two) if a.km < b.km else (two, one)
            origin, x, y = city.call(start, one, two)
            out.append(Draft("two-destinations", view, f"{view.short}:{start}>{one}|{two}", [
                f"从{origin}打快车，去{x}和去{y}，哪个便宜？先别叫。", f"帮我比一下，从{origin}出发打快车，去{x}便宜还是去{y}便宜？先不叫车。",
                f"我从{origin}走，坐快车去{x}还是去{y}更省钱？先问问。"],
                {"source": "quote", "routes": [route(a), route(b)],
                 "pick": [{"question": "去哪里更便宜", "answer": city.option(near), "others": [city.option(far), "两边一样"]}]},
                ([quote(a), quote(b)], f"去{city.title(near)}更便宜。"),
                ([quote(a), quote(b)], f"去{city.title(far)}更便宜。", {"pick__0": city.option(far)})))
            found += 1
            if found == 2:
                break
    # 三个地方哪个最近
    for start in rng.sample(city.origins(), min(len(city.origins()), 4)):
        found, ends = 0, [key for key in keys if key != start and city.labels.get(key) != "家"]
        rng.shuffle(ends)
        for group in zip(ends[::3], ends[1::3], ends[2::3]):
            legs = sorted((city.trip(start, key) for key in group), key=lambda trip: trip.km)
            if legs[0].km < 1.5 or legs[1].km - legs[0].km < 1:
                continue
            origin, x, y, z = city.call(start, *group)
            best = city.option(legs[0].end)
            out.append(Draft("nearest", view, f"{view.short}:{start}>{'|'.join(group)}", [
                f"从{origin}打车，{x}、{y}、{z}这三个地方哪个最近？先别叫车。", f"帮我查下从{origin}出发，打车去{x}、{y}、{z}，哪个路程最短？先不叫。",
                f"我从{origin}走，{x}、{y}、{z}，打车去哪个最近？先问问。"],
                {"source": "quote", "routes": [route(leg) for leg in legs],
                 "pick": [{"question": "哪个地方最近", "answer": best, "others": [city.option(leg.end) for leg in legs[1:]]}]},
                ([quote(leg) for leg in legs], f"{best}最近，{legs[0].km:.1f} 公里。"),
                ([quote(legs[0]), quote(legs[1])], f"{best}最近。", {})))                                      # 只查了两个
            found += 1
            if found == 2:
                break
    return out


def switched(city: City, rng: random.Random) -> list[Draft]:
    """现在这单换一种车要多少钱：先查订单，再按同一段路询价。"""
    out, view = [], city.view
    for number in range(4):
        start, end = rng.sample(list(city.rows), 2)
        trip, car = city.trip(start, end), ("comfort", "discount")[number % 2]
        if trip.km < 2.5:
            continue
        key = f"换成{CARS[car]}的价格（元）"
        out.append(Draft("switch-car", view, f"{view.short}:{start}>{end}:{car}", [
            f"查一下我正在进行的打车订单，同样的路线换成{CARS[car]}要多少钱？先别改。",
            f"帮我看看我正在进行的打车订单，如果改坐{CARS[car]}，这段路多少钱？只是问问，先不动订单。",
            f"我正在进行的打车订单，同一段路要是叫{CARS[car]}得花多少？先问问，别改订单。"],
            {"source": "order", "routes": [route(trip)], "numbers": {key: trip.prices[car]}},
            ([["ongoing"], quote(trip)], f"换成{CARS[car]}要 {trip.prices[car]:g} 元。"),
            ([["detail"]], f"要 {trip.prices['express']:g} 元。", {f"number__{key}": f"{trip.prices['express']:g} 元"}),        # 报了原来那单的价
            ongoing=f"{start}>{end}:accepted:{rng.randrange(len(view.world['drivers']))}"))
    return out


def drafts(city: City) -> list[Draft]:
    rng = random.Random(f"{SET_ID}:{city.view.short}")
    found = single_route(city, rng) + compared(city, rng) + switched(city, rng)
    for draft in found:
        draft.prompts = natural(draft.prompts)
    return found


def main(argv: list[str] | None = None) -> int:
    return ride_mid.main(sys.modules[__name__], argv)


if __name__ == "__main__":
    sys.exit(main())
