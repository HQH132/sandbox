"""检查打车城市能不能用来出题。任何一条不过都会列出来，返回 1。

1. 地点之间至少隔 600 米：沙箱按 300 米内认地点，太近会把起点认错
2. 每个别名搜出来，第一个就是要找的地点；题目里用的叫法只能搜到它一个
3. 上车点、下车点都落在自己地点的 300 米内
4. 常用地址的上下车点是同一处：桥接脚本一个常用地址只存一个点，不同的话同一段路会有两个价格
5. 任意两个地点之间，三种车型的价格都不一样：问“哪种最便宜”时不会并列
6. 司机的车牌不重复；账户用到的地点都存在

用法：python -m sandbox.domains.ride.world.check
"""
from __future__ import annotations

import sys
from itertools import combinations, permutations

from sandbox.domains.ride import Ride
from sandbox.domains.ride.handlers import View, metres, price_fen, suggestion, trip_metrics
from sandbox.domains.ride.world import aliases, list_materials, load_material


def where(row: dict) -> tuple[float, float]:
    return row["lat"], row["lng"]


def check_city(material: dict) -> list[str]:
    domain, name, problems = Ride(), material["worldId"], []
    world = domain.load_world(name, 0)
    places = {row["id"]: row for row in world["places"]}
    view = View(world, {"orders": []}, 1)
    if len(places) != len(world["places"]):
        problems.append("地点编号有重复")
    for one, two in combinations(world["places"], 2):
        gap = metres(where(one), where(two))
        if gap < 600:
            problems.append(f"{one['title']} 和 {two['title']} 只隔 {gap:.0f} 米")
    for key, names in aliases(material).items():
        for index, word in enumerate([places[key]["title"], *names]):
            found = [row["id"] for row in suggestion(view, {"keyword": word, "region": world["city"]["name"]})["data"]["data"]["dataList"]]
            if key not in found or (index <= 1 and found != [key]):
                problems.append(f"搜“{word}”得到 {found}，应该是 {key}")
        for kind in ("pickup", "dropoff"):
            for row in places[key][kind]:
                near = view.near(where(row))
                if near is None or near["id"] != key:
                    problems.append(f"{places[key]['title']} 的{row['title']}离得太远")
    for start, end in permutations(world["places"], 2):
        distance, duration = trip_metrics(world, where(start["pickup"][0]), where(end["dropoff"][0]))
        prices = [price_fen(row, distance, duration) for row in world["products"]]
        if len(set(prices)) != len(prices):
            problems.append(f"{start['title']} 到 {end['title']} 有车型价格并列")
    plates = [row["plate"] for row in world["drivers"]]
    if len(set(plates)) != len(plates):
        problems.append("车牌有重复")
    for spec in material["accounts"]:
        account = domain.load_account(f"{name}-{spec['id']}", world, 0)
        for label, key in (account["iris"].get("addresses") or {}).items():
            if where(places[key]["pickup"][0]) != where(places[key]["dropoff"][0]):
                problems.append(f"{spec['id']} 的“{label}”上下车点不是同一处")
    return [f"{name}：{line}" for line in problems]


def main() -> int:
    problems = [line for path in list_materials() for line in check_city(load_material(path))]
    print("\n".join(problems) or f"{len(list_materials())} 个城市检查全部通过")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
