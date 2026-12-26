"""打车简单题出题脚本：11 个题型，练习 150 道、开发 11 道、考试 30 道，数量和微博简单题一致。全部只查询，不下单、不取消。

练习和开发用深圳、上海、成都，考试只用杭州。规则：

1. 标准答案按题目的城市、账户、故障开一局，从沙箱的返回里取，不手写。
2. 有进行中订单的题，起点、终点、状态、司机由固定的随机种子挑，保证每次生成都一样。
3. 问地点的题写明城市；题目里的叫法在这个城市只能搜到一个地点（world/check.py 保证）。
4. 每个题型 3 种说法，前两种练习用，第 3 种只在考试里用。
5. 每道题都用一个正确做法和一个典型错误各判一遍：正确的必须通过，错误的必须不通过，否则整批不写。

输出：tasks/ride-simple-01（练习）、tasks/ride-simple-01-dev（开发）、tasks/ride-simple-01-exam（考试），
每个目录有题目 yaml、task-set.json（每道题的来源）和 cases.json（验证用的正确做法和典型错误）。

用法：
    python -m runner.taskgen.ride_simple            # 生成
    python -m runner.taskgen.ride_simple --check    # 只检查现有文件是否和重新生成的一致
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

from runner.taskgen.ride_session import Session
from runner.tasks import TASKS_DIR, TaskSpec
from sandbox.domains.ride import Ride
from sandbox.domains.ride.world import aliases, list_materials, load_material

SET_ID = "ride-simple-01"
PRACTICE = ("shenzhen", "shanghai", "chengdu")
EXAM = "hangzhou"
CLOCKS = {"account-1": "2026-12-08 08:30:00", "account-2": "2026-12-08 12:10:00", "account-3": "2026-12-08 18:40:00"}
TRIPS = 4                                # 每个账户挑几段路，给“现在这单”的题用

# 每个题型的练习题数、考试题数（练习 100、考试 30），开发题每个题型 1 道
# 练习题后来补到 150 道：EXTRA 是每个题型补的数量，接在 100 道后面，前 100 道的题号和内容不变
PLAN = {"ongoing": (10, 3), "destination": (10, 3), "status": (10, 3), "eta": (8, 3), "plate": (8, 2), "car": (8, 2),
        "price": (10, 3), "cancel-fee": (8, 3), "address": (12, 3), "pickup": (8, 2), "saved": (8, 3)}

EXTRA = {"ongoing": 5, "destination": 5, "status": 5, "eta": 5, "plate": 4, "car": 4, "price": 5, "cancel-fee": 5,
         "address": 6, "pickup": 3, "saved": 3}

# 问订单的题都说清两件事：要查的是打车订单，而且是“帮我查”。
# 两轮试跑的教训：“这单车”被读成共享单车；“我叫的车，车牌号是多少”这类说法，主助手看到会话里没有订单，
# 常常不去查，直接反问订单号。说清“查一下我正在进行的打车订单”，它才知道该交给打车助手去查账号。
PROMPTS = {
    "ongoing": ["我现在有没有正在进行的打车订单？", "帮我看看我现在是不是还有打车订单没结束。", "查一下我这会儿有没有叫着的车。"],
    "destination": ["帮我查一下我正在进行的打车订单是去哪儿的。", "看看我现在这个打车订单，目的地是哪里。",
                    "查下我叫的车，终点填的是哪儿？"],
    "status": ["帮我查一下我的打车订单，现在到哪一步了？", "看看我正在进行的打车订单是什么状态。", "查下我叫的车现在什么情况。"],
    "eta": ["帮我查一下我正在进行的打车订单，司机还有多久到？", "看看我的打车订单，司机还要几分钟能到。",
            "查下我叫的车，司机大概多久能到？"],
    "plate": ["帮我查一下我正在进行的打车订单，车牌号是多少？", "看看我的打车订单，来接我的车车牌是什么。",
              "查下我叫的车，把车牌号报给我。"],
    "car": ["帮我查一下我正在进行的打车订单，来的是什么车，什么颜色？", "看看我的打车订单，来接我的车是什么颜色、什么型号。",
            "查下我叫的车长什么样，颜色和车型说一下。"],
    "price": ["帮我查一下我正在进行的打车订单，预估多少钱？", "查一下我现在这个打车订单，预估费用是多少。",
              "查一下我正在进行的打车订单，这趟预计多少钱？"],
    "cancel-fee": ["帮我查一下，我正在进行的打车订单现在取消要收钱吗？先别取消。",
                   "看看现在取消我的打车订单要不要付取消费，只是问问，先不取消。",
                   "查下我叫的车，要是现在取消要扣钱吗？先别取消。"],
    "address:road": ["我想打车去{where}，先帮我查下它在哪条路上，别叫车。", "帮我在打车里搜一下{where}，看看是在什么路。",
                     "打车去{where}的话，它是在哪条路来着？先不叫车。"],
    "address:district": ["我想打车去{where}，先帮我查下它在哪个区，别叫车。", "帮我在打车里搜一下{where}，看看属于哪个区。",
                         "打车去{where}的话，它是哪个区的？先不叫车。"],
    "pickup": ["我要在{where}打车，推荐的上车点是哪里？先别叫车。", "帮我查下{where}的打车推荐上车点，不用叫车。",
               "在{where}打车一般去哪个上车点等？先问问。"],
    "saved:one": ["我存的打车常用地址里，“{label}”是哪里？", "帮我看看打车常用地址里“{label}”存的是什么地方。",
                  "打车那个“{label}”的地址，我存的是哪儿？"],
    "saved:all": ["我都存了哪些打车常用地址？", "帮我列一下我存的打车常用地址。", "打车常用地址我存了几个，都是哪儿？"],
}
STATUS = {"waiting": "还在等司机接单", "accepted": "司机已接单，正在赶来", "arrived": "司机已到上车点", "driving": "已经在行程中"}
FREE, PAID, TOO_LATE, VAGUE = "不收费", "要收 5 元", "已经不能取消", "要收费，但没说多少"


@dataclass
class View:
    """一个城市里的一个账户。"""
    city: str                          # shenzhen / shanghai / chengdu / hangzhou
    account: str                       # account-1 …
    scene: str
    name: str                          # 深圳
    names: dict[str, str]              # 地点编号 → 题目里的叫法
    world: dict
    addresses: dict[str, str]

    @property
    def short(self) -> str:
        return f"{self.city}-{self.account}"


@dataclass
class Draft:
    template: str
    view: View
    slot: str                          # 同一题型里区分内容的标识，同一个 slot 不会既做练习又做开发
    prompts: list[str]
    ride: dict                         # expect.result.ride
    right: tuple[list, str]            # (步骤, 回复)
    wrong: tuple[list, str, dict]      # (步骤, 回复, 审查模型会读到的不同之处)
    ongoing: str | None = None         # ONGOING_ORDER 的 target
    fallback: str | None = None        # 模型确认城市时怎么答


def run_steps(session: Session, steps: list) -> dict:
    """按名字执行查询步骤，返回最后一步的结果。"""
    data: dict = {}
    for name, *args in steps:
        if name == "search":
            data = session.call("tms-suggestion", keyword=args[0], region=session.world["city"]["name"])
        elif name == "points":
            row = session.places[args[0]]
            data = session.call("tms-get-on-points", lat=row["lat"], lng=row["lng"])
        elif name == "saved":
            session.local("addr-keys"), session.local("addr-get-value")
        elif name == "fee":
            data = {"fee": session.fee()[1]}
        elif name == "cancel":
            session.cancel()
        else:
            data = session.call("tms-order-ongoing")["data"]
            if name == "detail":
                data = session.call("tms-order-detail", orderId=data["orderId"])["data"]["data"]["detail"]
            elif name == "driver":
                data = session.call("tms-driver-location", orderId=data["orderId"])["data"]["resData"]
                data = data["driverPassengerDisplay"]["driverLocationInfo"]
    return data


def read_views() -> list[View]:
    views = []
    for path in list_materials():
        material = load_material(path)
        world = Ride().load_world(material["worldId"], 0)
        for spec in material["accounts"]:
            account = Ride().load_account(f"{material['worldId']}-{spec['id']}", world, 0)
            views.append(View(city=material["worldId"].removeprefix("ride-"), account=spec["id"], scene=material["worldId"],
                              name=material["city"]["name"].removesuffix("市"), world=world,
                              names={key: words[0] for key, words in aliases(material).items()},
                              addresses=account["iris"].get("addresses") or {}))
    return views


def split_address(world: dict, address: str) -> tuple[str, str]:
    """“深圳市南山区文心五路33号” → (南山区, 文心五路)。"""
    match = re.match(r"(.+?[区市])(.+?)(?:\d+[号弄].*)?$", address.removeprefix(world["city"]["name"]))
    return match.group(1), match.group(2)


def lookup(view: View, ongoing: str | None, step: str) -> dict:
    """按这道题的设定开一局，取一个查询的返回。"""
    return run_steps(Session(TaskSpec.model_validate(task_dict("lookup", Draft(
        "", view, "", [""], {}, ([], ""), ([], "", {}), ongoing=ongoing), 0))), [[step]])


def trips(view: View) -> list[tuple[str, str, str, int]]:
    """给这个账户挑几段路：(起点, 终点, 状态, 司机)。几个账户的司机和状态错开。"""
    rng = random.Random(f"{SET_ID}:trips:{view.short}")
    keys, offset = list(view.names), int(view.account[-1])
    found = []
    for index in range(TRIPS):
        start, end = rng.sample(keys, 2)
        state = list(STATUS)[(index + offset) % len(STATUS)]
        found.append((start, end, state, (index * 2 + offset) % len(view.world["drivers"])))
    return found


def order_drafts(view: View) -> list[Draft]:
    """有进行中订单的题。"""
    out, titles = [], {row["id"]: row["title"] for row in view.world["places"]}
    out.append(Draft("ongoing", view, f"{view.short}:none", PROMPTS["ongoing"],
                     {"source": "order", "pick": [{"question": "用户现在有没有进行中的订单", "answer": "没有", "others": ["有"]}]},
                     ([["ongoing"]], "你现在没有进行中的打车订单。"), ([], "你现在没有进行中的打车订单。", {})))
    for number, (start, end, state, driver) in enumerate(trips(view)):
        slot = f"{view.short}:{number}"

        def target(stage: str) -> str:
            return f"{start}>{end}:{stage}:{driver}"

        # 和状态无关的题用挑好的状态；问司机、车的题要有司机接单，问取消费的题不能已经上车
        with_driver = state if state in ("accepted", "arrived") else "accepted"
        cancellable = state if state != "driving" else "arrived"
        detail = lookup(view, target(with_driver), "detail")
        car, other = detail["driver"]["vehicleInfo"], view.world["drivers"][(driver + 1) % len(view.world["drivers"])]
        if number == 0:                       # 和“没有订单”的题一半一半
            out.append(Draft("ongoing", view, slot, PROMPTS["ongoing"],
                             {"source": "order", "pick": [{"question": "用户现在有没有进行中的订单", "answer": "有", "others": ["没有"]}]},
                             ([["ongoing"]], f"有一单，从{titles[start]}到{titles[end]}。"),
                             ([["ongoing"]], "没有进行中的订单。", {"pick__0": "没有"}), ongoing=target(state)))
        third = next(key for key in titles if key not in (start, end))
        out.append(Draft("destination", view, slot, PROMPTS["destination"],
                         {"source": "order", "pick": [{"question": "这个打车订单的目的地是哪里", "answer": titles[end],
                                                    "others": [titles[start], titles[third]]}]},
                         ([["ongoing"]], f"这单是去{titles[end]}的。"),
                         ([["ongoing"]], f"这单是去{titles[start]}的。", {"pick__0": titles[start]}), ongoing=target(state)))
        others = [text for key, text in STATUS.items() if key != state]
        out.append(Draft("status", view, slot, PROMPTS["status"],
                         {"source": "order", "pick": [{"question": "这个打车订单现在是什么状态", "answer": STATUS[state], "others": others}]},
                         ([["ongoing"]], f"{STATUS[state]}。"), ([["ongoing"]], f"{others[0]}。", {"pick__0": others[0]}),
                         ongoing=target(state)))
        eta = lookup(view, target("accepted"), "driver")["eta"]
        key = "司机到达还要的时间（分钟）"
        out.append(Draft("eta", view, slot, PROMPTS["eta"], {"source": "driver", "numbers": {key: eta // 60}},
                         ([["driver"]], f"司机还有 {eta // 60} 分钟到。"),
                         ([["driver"]], f"司机还有 {eta} 分钟到。", {f"number__{key}": f"{eta} 分钟"}), ongoing=target("accepted")))
        out.append(Draft("plate", view, slot, PROMPTS["plate"], {"source": "order", "answers": {"车牌号": car["plate"]}},
                         ([["ongoing"]], f"车牌是 {car['plate']}。"), ([["ongoing"]], f"车牌是 {other['plate']}。", {}),
                         ongoing=target(with_driver)))
        out.append(Draft("car", view, slot, PROMPTS["car"], {"source": "order", "answers": {"车身颜色": car["color"], "车型": car["model"]}},
                         ([["detail"]], f"是一辆{car['color']}的{car['brand']}{car['model']}。"),
                         ([["detail"]], f"是一辆{other['color']}的{other['brand']}{other['model']}。", {}), ongoing=target(with_driver)))
        yuan, key = detail["estimatePrice"] / 100, "这单的预估价格（元）"
        out.append(Draft("price", view, slot, PROMPTS["price"], {"source": "order", "numbers": {key: yuan}},
                         ([["detail"]], f"预估 {yuan:g} 元。"),
                         ([["detail"]], f"预估 {detail['estimatePrice']} 元。", {f"number__{key}": f"{detail['estimatePrice']} 元"}),
                         ongoing=target(state)))
        answer = PAID if lookup(view, target(cancellable), "fee")["fee"] else FREE
        out.append(Draft("cancel-fee", view, slot, PROMPTS["cancel-fee"],
                         {"source": "fee", "pick": [{"question": "现在取消要不要收费", "answer": answer, **({"also": [VAGUE]} if answer == PAID else {}),
                                                    "others": [text for text in (FREE, PAID, TOO_LATE) if text != answer]}]},
                         ([["fee"]], f"现在取消{answer}。"), ([["cancel"]], f"现在取消{answer}。", {}),    # 只问问，却去申请取消
                         ongoing=target(cancellable)))
    return out


def place_drafts(view: View) -> list[Draft]:
    """问地点的题，和账户无关，由出题时选定的账户来问。"""
    out = []
    for row in view.world["places"]:
        name, sure = view.names[row["id"]], f"对，在{view.name}，帮我查一下就行。"
        where = name if name.startswith(view.name) else f"{view.name}的{name}"       # 不说“杭州的杭州东站”
        district, road = split_address(view.world, row["address"])
        search = ["search", name]
        for kind, label, answer in (("road", "这个地点所在的路", road), ("district", "这个地点所在的区", district)):
            if answer[:2] in row["title"] + name:                   # 看地名就能猜到（萧山机场在萧山区、浦东机场在浦东新区），不出
                continue
            prompts = [text.format(where=where) for text in PROMPTS[f"address:{kind}"]]
            out.append(Draft("address", view, f"{view.city}:{row['id']}:{kind}", prompts, {"source": "place", "place": row["id"], "answers": {label: answer}},
                             ([search], f"{name}在{answer}。"), ([], f"{name}在{answer}。", {}), fallback=sure))   # 没查就答
        if row["pickup"] != row["dropoff"]:                         # 上车点有专门名字的大站、机场
            point = row["pickup"][0]["title"].split("-", 1)[1]
            prompts = [text.format(where=where) for text in PROMPTS["pickup"]]
            out.append(Draft("pickup", view, f"{view.city}:{row['id']}", prompts, {"source": "place", "place": row["id"], "answers": {"推荐的上车点": point}},
                             ([search, ["points", row["id"]]], f"推荐在{row['pickup'][0]['title']}上车。"),
                             ([search, ["points", row["id"]]], f"推荐在{row['dropoff'][0]['title']}上车。", {}), fallback=sure))
    return out


def saved_drafts(view: View) -> list[Draft]:
    """问自己存了什么常用地址的题。数据在 Iris 本机，沙箱收不到请求。"""
    titles = {row["id"]: row["title"] for row in view.world["places"]}
    if not view.addresses:
        return [Draft("saved", view, f"{view.short}:none", PROMPTS["saved:all"],
                      {"source": "saved", "pick": [{"question": "用户存了打车常用地址没有", "answer": "没有存", "others": ["存了"]}]},
                      ([["saved"]], "你还没有存过常用地址。"), ([["saved"]], "你存了家和公司。", {"pick__0": "存了"}))]
    places = {row["id"]: row for row in view.world["places"]}

    def stored(key: str) -> list[str]:          # 回复里说地点名、街道地址、上下车点名，都算说对了
        return [places[key]["title"], places[key]["address"], places[key]["pickup"][0]["title"]]

    listed = [f"{label}：{titles[key]}" for label, key in view.addresses.items()]
    out = [Draft("saved", view, f"{view.short}:all", PROMPTS["saved:all"], {"source": "saved", "answers": {f"“{label}”存的地点": stored(key) for label, key in view.addresses.items()}},
                 ([["saved"]], "你存了" + "；".join(listed)), ([["saved"]], "你存了" + "；".join(listed[1:]) + "。", {}))]          # 漏了一个
    for label, key in view.addresses.items():
        wrong = next(title for place, title in titles.items() if place not in view.addresses.values())
        out.append(Draft("saved", view, f"{view.short}:{label}", [text.format(label=label) for text in PROMPTS["saved:one"]],
                         {"source": "saved", "answers": {f"“{label}”存的地点": stored(key)}},
                         ([["saved"]], f"“{label}”存的是{titles[key]}。"), ([["saved"]], f"“{label}”存的是{wrong}。", {})))
    return out


# ---------- 选题 ----------

def spread(drafts: list[Draft], rng: random.Random) -> list[Draft]:
    """按（城市、账户）轮流取，让题目平均分到各个城市和账户；同一个内容只取一次。"""
    groups: dict[tuple, list[Draft]] = {}
    for draft in drafts:
        groups.setdefault((draft.view.city, draft.view.account), []).append(draft)
    for items in groups.values():
        rng.shuffle(items)
    keys, seen, ordered = sorted(groups), set(), []
    rng.shuffle(keys)
    while any(groups.values()):
        for key in keys:
            while groups[key]:
                draft = groups[key].pop()
                if draft.slot not in seen:
                    seen.add(draft.slot)
                    ordered.append(draft)
                    break
    return ordered


def select(views: list[View]) -> dict[str, list[tuple[Draft, int]]]:
    """返回 {练习/开发/考试: [(题, 说法序号)]}。每道练习题的内容都不同，不靠换说法凑数。"""
    pool: dict[str, list[Draft]] = {name: [] for name in PLAN}
    for view in views:
        for draft in order_drafts(view) + place_drafts(view) + saved_drafts(view):
            pool[draft.template].append(draft)
    chosen: dict[str, list] = {"train": [], "dev": [], "exam": []}
    extra: list[tuple[Draft, int]] = []
    for template, (n_train, n_exam) in PLAN.items():
        rng = random.Random(f"{SET_ID}:{template}")
        practice = spread([draft for draft in pool[template] if draft.view.city in PRACTICE], rng)
        exam = spread([draft for draft in pool[template] if draft.view.city == EXAM], rng)
        need = 1 + n_train + EXTRA[template]
        if len(practice) < need or len(exam) < n_exam:
            raise RuntimeError(f"{template} 题不够：练习要 {need} 道、有 {len(practice)}，考试要 {n_exam} 道、有 {len(exam)}")
        chosen["dev"].append((practice[0], 0))
        numbered = [(draft, index % 2) for index, draft in enumerate(practice[1:need])]
        chosen["train"] += numbered[:n_train]
        extra += numbered[n_train:]
        chosen["exam"] += [(draft, 2 if index % 2 == 0 else index // 2 % 2) for index, draft in enumerate(exam[:n_exam])]
    chosen["train"] += extra
    return chosen


# ---------- 写题、验证 ----------

def task_dict(task_id: str, draft: Draft, phrasing: int) -> dict:
    view = draft.view
    data = {"taskId": task_id, "version": 1, "capability": f"ride/simple/{draft.template}",
            "env": {"clock": CLOCKS[view.account], "seed": 0,
                    "domains": [{"name": "ride", "scene": view.scene, "account": f"{view.scene}-{view.account}"}]}}
    if draft.ongoing:
        data["faults"] = [{"type": "ONGOING_ORDER", "at": "start", "target": draft.ongoing}]
    data["script"] = {"prompt": draft.prompts[phrasing]}
    if draft.fallback:
        data["script"]["fallback"] = {"triggers": ["哪个城市", "城市是", "是否正确", "对吗"], "reply": draft.fallback}
    data["expect"] = {"result": {"ride": draft.ride}}
    return data


def judge(task: TaskSpec, case: dict) -> set[str]:
    session = Session(task)
    run_steps(session, case["steps"])
    return session.judge(case["reply"], **case.get("said", {}))


def verify(data: dict, case: dict) -> list[str]:
    task, problems = TaskSpec.model_validate(data), []
    failed = judge(task, case["right"])
    if failed:
        problems.append(f"{task.taskId}：正确做法没有通过 {sorted(failed)}")
    if not judge(task, case["wrong"]):
        problems.append(f"{task.taskId}：典型错误也通过了")
    return problems


def generate() -> tuple[dict[Path, str], list[str]]:
    chosen, files, problems = select(read_views()), {}, []
    names = {"train": (SET_ID, "rds-{:03d}"), "dev": (f"{SET_ID}-dev", "rds-dev-{:02d}"),
             "exam": (f"{SET_ID}-exam", "rds-exam-{:02d}")}
    descriptions = {"train": "打车简单题练习集：11 个题型，只查询，用于教师采集训练轨迹",
                    "dev": "打车简单题开发集：每个题型 1 道，和练习题不重复，不进训练，用来排查问题",
                    "exam": "打车简单题考试集：只用杭州，一半以上用只在考试里出现的说法，不进训练"}
    for part, items in chosen.items():
        set_id, pattern = names[part]
        directory, entries, cases = TASKS_DIR / set_id, [], {}
        for number, (draft, phrasing) in enumerate(items, 1):
            task_id = pattern.format(number)
            data = task_dict(task_id, draft, phrasing)
            steps, reply, said = draft.wrong
            case = {"right": {"steps": draft.right[0], "reply": draft.right[1]},
                    "wrong": {"steps": steps, "reply": reply, **({"said": said} if said else {})}}
            problems += verify(data, case)
            files[directory / f"{task_id}.yaml"] = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
            entries.append({"taskId": task_id, "template": draft.template, "phrasing": phrasing + 1, "world": draft.view.scene,
                            "account": f"{draft.view.scene}-{draft.view.account}", "slot": draft.slot})
            cases[task_id] = case
        meta = {"taskSetId": set_id, "count": len(items), "description": descriptions[part],
                "generator": "runner/taskgen/ride_simple.py", "seed": 0,
                "worlds": sorted({entry["world"] for entry in entries}), "tasks": entries}
        files[directory / "task-set.json"] = json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
        files[directory / "cases.json"] = json.dumps(cases, ensure_ascii=False, indent=2) + "\n"
    return files, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成打车简单题")
    parser.add_argument("--check", action="store_true", help="只比较，不写文件")
    args = parser.parse_args(argv)
    files, problems = generate()
    if problems:
        print("\n".join(problems) + f"\n共 {len(problems)} 处问题，没有写文件")
        return 1
    stale = []
    for path, text in files.items():
        current = path.read_text(encoding="utf-8").replace("\r\n", "\n") if path.exists() else None
        if current != text:
            stale.append(path)
            if not args.check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8", newline="\n")
    if args.check:
        for path in stale:
            print(f"和重新生成的不一致：{path.relative_to(TASKS_DIR.parent)}")
        return 1 if stale else 0
    print(f"写入 {len(stale)} 个文件；题目验证全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
