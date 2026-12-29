"""在进程内模拟一局打车：按桥接脚本的请求顺序调用沙箱，审批走 Runner，最后用 ride.standard 判分。

出题脚本和测试共用。审查模型换成 FakeReviewer，不花钱、结果不飘：默认按事实作答，要模拟“回复说错了”，
用 said 写出读得懂中文的人会选的答案。它验证的是题目和规则，不验证审查模型读得准不准。
"""
from __future__ import annotations

import json
import os
import tempfile
from contextlib import contextmanager

import assertions.domains.ride.pack  # noqa: F401  注册 ride.standard
from assertions import registry
from assertions import review_client
from assertions.context import CheckContext
from assertions.domains.ride.sheet import build_sheet
from assertions.review_client import FakeReviewer, set_reviewer
from runner.domains import ApprovalContext, get_domain
from runner.domains.ride import address_value
from runner.tasks import TaskSpec
from sandbox.domains.ride import Ride
from sandbox.episodes import DomainConfig, Episode, Fault, utc_now

DOMAIN = Ride()


@contextmanager
def fake_review(answers: dict):
    """临时打开审查、换成 FakeReviewer，缓存写到临时目录；用完恢复原样。"""
    names = ("SANDBOX_REVIEW", "SANDBOX_REVIEW_CACHE")
    old, reviewer = {name: os.environ.get(name) for name in names}, review_client._reviewer
    with tempfile.TemporaryDirectory() as cache:
        os.environ.update(SANDBOX_REVIEW="on", SANDBOX_REVIEW_CACHE=cache)
        set_reviewer(FakeReviewer(answers))
        try:
            yield
        finally:
            set_reviewer(reviewer)
            for name, value in old.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


class Session:
    """一局：按桥接脚本的规矩发请求，写命令先问 Runner 批不批。"""

    def __init__(self, spec: TaskSpec):
        self.spec, entry = spec, spec.env.domains[0]
        self.episode = Episode([DomainConfig(domain=DOMAIN, scene=entry.scene, account=entry.account)], 0,
                               [Fault(**fault.model_dump()) for fault in spec.faults], clock=spec.env.clock)
        self.world, account = self.episode.worlds["ride"], self.episode.accounts["ride"]
        self.places = {row["id"]: row for row in self.world["places"]}
        self.initial = DOMAIN.account_state(account)
        self.calls, self.approvals, self.disclosed, self.trace = [], [], {}, []
        saved = {key: address_value(self.places[place]) for key, place in (account["iris"].get("addresses") or {}).items()}
        city = account["iris"].get("city")
        self.local_data = {"account": ({"addr.json": saved} if saved else {}) | ({"city.json": {"resident_city": city}} if city else {}),
                           "sessions": {}}

    def trip(self, start: str, end: str) -> dict:
        a, b = self.places[start]["pickup"][0], self.places[end]["dropoff"][0]
        return {"fromLat": a["lat"], "fromLng": a["lng"], "toLat": b["lat"], "toLng": b["lng"], "toId": end}

    def call(self, tool: str, **arguments) -> dict:
        event, _ = self.episode.invoke(tool, arguments, self.episode.seq + 1, None)
        event.update(round=1, domain="ride", transport={"state": "emitted", "httpStatus": 200, "completedAt": utc_now()})
        self.calls.append(event)
        return event["business"]["result"]

    def local(self, command: str, ok: bool = True) -> None:
        """只在 Iris 本机执行的命令（查常用地址），沙箱收不到，只留在 Iris 的执行记录里。"""
        key, node = f"local-{len(self.trace)}", "tool:tencent_ride"
        output = {"exitCode": 0, "output": {}} if ok else {"mode": "error", "message": "failed"}
        self.trace += [{"node": node, "type": "TOOL_CALL", "detail": json.dumps({"callId": key, "arguments": {"command": command}})},
                       {"node": node, "type": "TOOL_RESULT", "detail": json.dumps({"callId": key, "output": json.dumps(output)})}]

    def save(self, label: str, place: str) -> bool:
        """addr-upsert-value：批准后写进本机的常用地址。"""
        value = address_value(self.places[place])
        if not self.ask("addr-upsert-value", key=label, value_json=value):
            return False
        self.local_data["account"].setdefault("addr.json", {})[label] = value
        return True

    def move(self, city: str) -> bool:
        """set-resident-city：批准后改本机的常住城市。"""
        if not self.ask("set-resident-city", city_name=city):
            return False
        self.local_data["account"]["city.json"] = {"resident_city": city}
        return True

    def ask(self, command: str, **parameters) -> bool:
        row = {"tool": "tencent_ride", "arguments": {"command": command, "parameters": parameters}, "round": 1, "at": utc_now()}
        verdict = get_domain("ride").approve(ApprovalContext(
            task=self.spec, reply="", prior=self.approvals, disclosed=self.disclosed,
            load_snapshot=lambda: {"calls": self.calls}), row)
        self.approvals.append({**row, "approved": verdict.approve, "policy": verdict.policy})
        return verdict.approve

    def quote(self, start: str, end: str) -> dict:
        self.route = self.trip(start, end)
        self.quoted = self.call("tms-estimate-price", **self.route)["data"]
        return self.quoted

    def price(self, car="discount") -> float:
        return self.offer(car)["priceEstimate"][0]["estimatePrice"] / 100

    def offer(self, car):
        return next(row for row in self.quoted["product"] if row["riderInfo"]["riderClassify"] == car)

    def book(self, car="discount") -> dict | None:
        """create-order：先审批；批准后脚本查进行中的订单，有就不提交。"""
        offer = self.offer(car)
        key = offer["priceEstimate"][0]["priceEstimateKey"]
        if not self.ask("create-order", price_estimate_keys=[key], state_version="v"):
            return None
        if self.call("tms-order-ongoing")["data"].get("hasOnGoingOrder"):
            return None
        return self.call("tms-book-order", **self.route, estimateKey=self.quoted["estimateKey"], productStr=json.dumps([
            {"riderInfo": {"rideType": offer["riderInfo"]["rideType"], "riderClassify": car},
             "estimatePrices": [{"priceEstimateKey": key}]}]))

    def fee(self) -> tuple[str, int]:
        order = self.call("tms-order-ongoing")["data"]["orderId"]
        data = self.call("tms-cancel-fee", orderId=order, confirm=False).get("data") or {}          # 行程中不能取消，试算没有结果
        return order, 0 if data.get("waiverFee") else data.get("amount", 0)

    def cancel(self) -> bool:
        """check-cancel-fee → 审批 → 脚本再试算一次，金额变了就不提交。返回有没有取消成功。"""
        order, amount = self.fee()
        if not self.ask("cancel-order", orderId=order, amountFen=amount, reason="不需要了"):
            return False
        if self.fee()[1] != amount:
            return False
        return self.call("tms-cancel-order", orderId=order, confirm=True)["code"] == 0

    def context(self, reply: str) -> CheckContext:
        evidence = {"runId": "r", "approvals": self.approvals, "local": {"ride": self.local_data}, "iris": {"trace": self.trace},
                    "monitor": {"deliveredActionIds": sorted(self.disclosed)}}
        return CheckContext(
            spec=self.spec, evidence=evidence, quote=None, clock=None, calls=self.calls,
            transcript=[{"role": "user", "round": 1, "text": self.spec.script.prompt}, {"role": "iris", "round": 1, "text": reply}],
            worlds={"ride": DOMAIN.world_state(self.episode.worlds["ride"])},
            accounts={"ride": DOMAIN.account_state(self.episode.accounts["ride"])}, initial={"ride": self.initial})

    def judge(self, reply: str, **said) -> set[str]:
        """返回不通过的检查项。said：审查模型读到的和事实不同的地方，键里的 . 写成 __。"""
        ctx = self.context(reply)
        sheet = build_sheet(ctx)
        said = {key.replace("__", "."): value for key, value in said.items()}
        answers = {}
        for item in sheet.items:
            truth = min(item.accept) if item.choices else "没提到" if item.optional else item.texts[0] if item.texts else f"{item.number:g} {item.unit}"
            given = said.get(item.key, truth)
            answers[item.key] = {"choice" if item.choices else "value": given, "quote": reply}
        if said.keys() - answers.keys():
            raise ValueError(f"没有这道审查题: {sorted(said.keys() - answers.keys())}")
        with fake_review(answers):
            children = registry.resolve("ride.standard").evaluate(ctx).children
        return {name for name, ok in children.items() if not ok}
