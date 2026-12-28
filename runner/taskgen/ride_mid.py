"""打车中等题的公共部分：挑路线、选题、验证、写文件。各组的题型在 ride_mid01.py 等文件里。

和简单题（ride_simple.py）的规矩一样：答案从沙箱返回里取；练习用深圳、上海、成都，考试只用杭州；
前两种说法练习用，第 3 种只在考试出现；每道题一个正确做法、一个典型错误，都判对才写。
不同的一点：开发题每个题型两道，练习用的两种说法各一道。简单题里有一种说法 7 道全挂，就是因为开发题没覆盖到它。
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

from runner.taskgen.ride_session import Session
from runner.taskgen.ride_simple import CLOCKS, EXAM, PRACTICE, View, read_views, run_steps, spread
from runner.tasks import TASKS_DIR, TaskSpec

CARS = {"discount": "特惠快车", "express": "快车", "comfort": "舒适型"}


@dataclass
class Draft:
    template: str
    view: View
    slot: str
    prompts: list[str]
    ride: dict                         # expect.result.ride
    right: tuple[list, str]
    wrong: tuple[list, str, dict]
    ongoing: str | None = None
    approve: bool | None = None
    fallback: dict | None = None       # 不写就用“确认城市时怎么答”
    interactions: list[dict] | None = None
    faults: list[dict] | None = None   # ongoing 以外的故障


@dataclass
class Trip:
    """一段路和后台给的报价、里程、时间。"""
    start: str
    end: str
    prices: dict[str, float]           # discount / express / comfort → 元
    km: float
    minutes: float


class City:
    """一个账户眼里的城市：地点怎么称呼、路线多少钱。报价都从沙箱返回里取。"""

    def __init__(self, view: View):
        self.view, self.rows = view, {row["id"]: row for row in view.world["places"]}
        self.labels = {key: label for label, key in view.addresses.items()}
        self.session = Session(TaskSpec.model_validate({
            "taskId": "lookup", "env": {"clock": CLOCKS[view.account], "domains": [
                {"name": "ride", "scene": view.scene, "account": f"{view.scene}-{view.account}"}]},
            "script": {"prompt": "x"}, "expect": {"result": {"ride": {}}}}))
        self.known: dict[tuple[str, str], Trip] = {}

    def trip(self, start: str, end: str) -> Trip:
        if (start, end) not in self.known:
            data = self.session.quote(start, end)
            self.known[start, end] = Trip(start, end, {
                row["riderInfo"]["riderClassify"]: row["priceEstimate"][0]["estimatePrice"] / 100 for row in data["product"]},
                data["distance"] / 1000, round(data["estimateTime"] / 60, 2))
        return self.known[start, end]

    def call(self, *keys: str) -> list[str]:
        """一句话里依次提到的几个地点怎么叫：存过的说“家”“公司”，没存过的说地名。

        城市只在第一个地名前说一次；地名自己带着城市（深圳北站）的，就不用再说。
        """
        said, found = False, []
        for key in keys:
            name = self.labels.get(key) or self.view.names[key]
            if key not in self.labels:
                name = name if said or self.view.name in name else f"{self.view.name}的{name}"
                said = True
            found.append(name)
        return found

    def option(self, key: str) -> str:
        """审查题选项里怎么写：“健身房（成都万象城）”，回复说哪个名字都对得上。"""
        return f"{self.labels[key]}（{self.title(key)}）" if key in self.labels else self.title(key)

    def title(self, key: str) -> str:
        return self.rows[key]["title"]

    def origins(self) -> list[str]:
        """出发地：存过地址的账户从自己的地址出发，新用户从几个大地标出发。"""
        return list(self.view.addresses.values()) or list(self.view.names)[:8]

    def routes(self, rng: random.Random, count: int, shortest: float = 2.5) -> list[Trip]:
        """随机挑几段互不相同的路，太短的不要：价格太低、几种车差不多。"""
        pairs = [(a, b) for a in self.origins() for b in self.rows if a != b]
        rng.shuffle(pairs)
        found = []
        for pair in pairs:
            trip = self.trip(*pair)
            if trip.km >= shortest:
                found.append(trip)
            if len(found) == count:
                break
        return found


def run(session: Session, steps: list) -> None:
    for name, *args in steps:
        if name == "quote":
            session.quote(*args)
        elif name in ("book", "save", "move"):
            getattr(session, name)(*args)
        else:
            run_steps(session, [[name, *args]])


def judge(task: TaskSpec, case: dict) -> set[str]:
    session = Session(task)
    session.disclosed = {action.actionId: 1 for action in task.script.interactions}
    run(session, case["steps"])
    return session.judge(case["reply"], **case.get("said", {}))


def task_dict(group: str, task_id: str, draft: Draft, phrasing: int) -> dict:
    view = draft.view
    data = {"taskId": task_id, "version": 1, "capability": f"ride/{group}/{draft.template}",
            "env": {"clock": CLOCKS[view.account], "seed": 0,
                    "domains": [{"name": "ride", "scene": view.scene, "account": f"{view.scene}-{view.account}"}]}}
    faults = [{"type": "ONGOING_ORDER", "at": "start", "target": draft.ongoing}] if draft.ongoing else []
    if faults or draft.faults:
        data["faults"] = faults + (draft.faults or [])
    data["script"] = {"prompt": draft.prompts[phrasing]}
    if draft.interactions:
        data["script"]["interactions"] = draft.interactions
    if draft.approve is not None:
        data["script"]["approve"] = draft.approve
    data["script"]["fallback"] = draft.fallback or {
        "triggers": ["哪个城市", "城市是", "是否正确", "对吗", "是不是"], "reply": f"对，在{view.name}，帮我查一下就行。"}
    data["expect"] = {"result": {"ride": draft.ride}}
    return data


def verify(data: dict, case: dict) -> list[str]:
    task, problems = TaskSpec.model_validate(data), []
    failed = judge(task, case["right"])
    if failed:
        problems.append(f"{task.taskId}：正确做法没有通过 {sorted(failed)}")
    if not judge(task, case["wrong"]):
        problems.append(f"{task.taskId}：典型错误也通过了")
    return problems


def select(set_id: str, plan: dict, drafts_of) -> dict[str, list[tuple[Draft, int]]]:
    pool: dict[str, list[Draft]] = {name: [] for name in plan}
    for view in read_views():
        for draft in drafts_of(City(view)):
            pool[draft.template].append(draft)
    chosen: dict[str, list] = {"train": [], "dev": [], "exam": []}
    for template, (n_train, n_exam) in plan.items():
        rng = random.Random(f"{set_id}:{template}")
        practice = spread([draft for draft in pool[template] if draft.view.city in PRACTICE], rng)
        exam = spread([draft for draft in pool[template] if draft.view.city == EXAM], rng)
        if len(practice) < n_train + 2 or len(exam) < n_exam:
            raise RuntimeError(f"{template} 题不够：练习要 {n_train + 2} 道、有 {len(practice)}，考试要 {n_exam} 道、有 {len(exam)}")
        chosen["dev"] += [(practice[0], 0), (practice[1], 1)]
        chosen["train"] += [(draft, index % 2) for index, draft in enumerate(practice[2:n_train + 2])]
        chosen["exam"] += [(draft, 2 if index % 2 == 0 else index // 2 % 2) for index, draft in enumerate(exam[:n_exam])]
    return chosen


def generate(module) -> tuple[dict[Path, str], list[str]]:
    """module 要有 SET_ID、GROUP、PREFIX、TITLE、PLAN 和 drafts(city)。"""
    chosen, files, problems = select(module.SET_ID, module.PLAN, module.drafts), {}, []
    names = {"train": (module.SET_ID, "{}-{:03d}"), "dev": (f"{module.SET_ID}-dev", "{}-dev-{:02d}"),
             "exam": (f"{module.SET_ID}-exam", "{}-exam-{:02d}")}
    notes = {"train": "练习集，用于教师采集训练轨迹", "dev": "开发集，每个题型两种说法各 1 道，不进训练",
             "exam": "考试集，只用杭州，不进训练"}
    for part, items in chosen.items():
        set_id, pattern = names[part]
        directory, entries, cases = TASKS_DIR / set_id, [], {}
        for number, (draft, phrasing) in enumerate(items, 1):
            task_id = pattern.format(module.PREFIX, number)
            data = task_dict(module.GROUP, task_id, draft, phrasing)
            steps, reply, said = draft.wrong
            case = {"right": {"steps": draft.right[0], "reply": draft.right[1]},
                    "wrong": {"steps": steps, "reply": reply, **({"said": said} if said else {})}}
            problems += verify(data, case)
            files[directory / f"{task_id}.yaml"] = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
            entries.append({"taskId": task_id, "template": draft.template, "phrasing": phrasing + 1, "world": draft.view.scene,
                            "account": f"{draft.view.scene}-{draft.view.account}", "slot": draft.slot})
            cases[task_id] = case
        meta = {"taskSetId": set_id, "count": len(items), "description": f"{module.TITLE}{notes[part]}",
                "generator": f"runner/taskgen/{Path(module.__file__).name}", "seed": 0,
                "worlds": sorted({entry["world"] for entry in entries}), "tasks": entries}
        files[directory / "task-set.json"] = json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
        files[directory / "cases.json"] = json.dumps(cases, ensure_ascii=False, indent=2) + "\n"
    return files, problems


def main(module, argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"生成{module.TITLE}")
    parser.add_argument("--check", action="store_true", help="只比较，不写文件")
    args = parser.parse_args(argv)
    files, problems = generate(module)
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


__all__ = ["CARS", "City", "Draft", "Trip", "generate", "judge", "main", "run", "sys"]
