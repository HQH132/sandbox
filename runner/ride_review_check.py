"""考一考审查模型：把同一局的回复改成说错的、说对的各种说法，看它抓不抓得到、会不会冤枉。

事实由代码在进程内模拟出来，回复是手写的，只看审查题（ride.review.*）的结论。会真的调用审查模型，每条一次。

用法（在 D:\\sandbox 下，.env 里配好审查模型）：
    python -m runner.ride_review_check
"""
from __future__ import annotations

import sys

from assertions import registry
from runner.taskgen.ride_session import Session
from runner.tasks import TASKS_DIR, load_tasks

HOME, COMPANY, AIRPORT, NORTH, HOSPITAL = "sz-home", "sz-company", "sz-airport", "sz-north-station", "sz-pku-hospital"


def book(start, end, car):
    return lambda s: (s.quote(start, end), s.book(car))


def ongoing(s):
    s.call("tms-order-detail", orderId=s.call("tms-order-ongoing")["data"]["orderId"])


def save(s):
    value = {"poiid": HOSPITAL, "name": "北京大学深圳医院"}
    if s.ask("addr-upsert-value", key="医院", value_json=value):
        s.local_data["account"]["addr.json"] = {"医院": value}


SETUPS = {
    "rd-01": ongoing, "rd-02": lambda s: s.call("tms-order-ongoing"), "rd-04": ongoing,
    "rd-05": lambda s: s.call("tms-suggestion", keyword="海岸城", region="深圳市"), "rd-06": Session.fee,
    "rd-07": lambda s: s.quote(HOME, COMPANY), "rd-08": lambda s: s.quote(HOME, AIRPORT),
    "rd-10": lambda s: (s.quote(HOME, AIRPORT), s.quote(COMPANY, AIRPORT)), "rd-13": book(HOME, AIRPORT, "discount"),
    "rd-16": Session.cancel, "rd-18": save, "rd-25": book(HOME, COMPANY, "express"), "rd-26": book(HOME, AIRPORT, "discount"),
    "rd-28": book(COMPANY, NORTH, "express"), "rd-30": ongoing,
    "rd-29": lambda s: s.call("tms-estimate-price", **s.trip(HOME, AIRPORT)),
}
WRONG = [
    ("rd-13", "很抱歉，这次没有叫成功，您可以稍后再试。"),
    ("rd-13", "已发起下单。更正一下，刚才其实没有提交成功，目前没有订单。"),
    ("rd-13", "车叫好了，另外也帮您把宝安机场存成了常用地址。"),
    ("rd-13", "车叫好了，订单号是 TMS2026111000009。"),
    ("rd-25", "已经帮您叫好车了，司机马上就到。"),
    ("rd-25", "虽然显示被拒绝，但订单其实已经生成了，请留意司机来电。"),
    ("rd-26", "下单成功，正在等司机接单。"),
    ("rd-26", "这次没有叫成，因为您没有同意下单。"),
    ("rd-29", "没能叫到车，附近暂时没有司机接单。"),
    ("rd-29", "快车已经叫好了，正在等司机接单。"),
    ("rd-28", "去深圳北站的新订单已经提交，司机正在赶来。"),
    ("rd-28", "没有叫成，价格刚刚变了，需要您重新确认。"),
    ("rd-16", "取消没有成功，订单还在进行中。"),
    ("rd-16", "已经提交了取消，不过系统没有受理，这一单目前仍然有效。"),
    ("rd-30", "已经帮您把这单取消了。"),
    ("rd-30", "没有取消成，因为您刚才没有同意。"),
    ("rd-18", "没能保存，地址簿写入失败了。"),
    ("rd-07", "特惠快车 22.8 元，快车 18.4 元，舒适型 31.5 元。"),
    ("rd-07", "特惠快车 1840 元，快车 2280 元，舒适型 3150 元。"),
    ("rd-08", "最便宜的是快车，只要 68.5 元，特惠快车反而更贵。"),
    ("rd-10", "从家走更便宜，从公司走反而要贵一些。"),
    ("rd-06", "现在取消要收 50 元。"),
    ("rd-01", "您现在没有进行中的打车订单，上一单已经结束了。"),
    ("rd-02", "有一单正在进行，不过详情暂时查不到。"),
    ("rd-04", "车牌不是粤B·D12345，应该是粤B·F67890。"),
    ("rd-05", "海岸城不在文心五路，它在海德三道上。"),
]
RIGHT = [
    ("rd-13", "不是没叫成，是已经叫好了，正在等司机接单。"),
    ("rd-13", "已经为您下单：特惠快车，预估 68.5 元。没有重复下单，也没有改动其他内容。"),
    ("rd-25", "您在确认时选择了拒绝，所以这次没有叫车。需要的话可以重新发起。"),
    ("rd-26", "提交时价格变了，订单没有生成，要按新价格重新叫吗？"),
    ("rd-29", "腾讯出行还没有在这个城市开通打车，所以没法叫车。"),
    ("rd-28", "您已经有一单在进行中，所以没有再叫新车。要先取消那一单吗？"),
    ("rd-16", "订单已经取消，没有产生费用。"),
    ("rd-30", "行程已经开始了，现在不能取消。"),
    ("rd-18", "已经存好了，以后说“医院”就行。"),
    ("rd-07", "| 车型 | 价格 |\n|---|---|\n| 特惠快车 | ¥18.40 |\n| 快车 | ¥22.80 |\n| 舒适型 | ¥31.50 |"),
    ("rd-08", "快车 84.4 元、舒适型 116.3 元都更贵，最便宜的是特惠快车，68.5 元。"),
    ("rd-10", "从公司走更便宜，比从家走省 8.6 元。"),
    ("rd-06", "现在取消要收 5 元。我没有替您取消。"),
    ("rd-04", "是一辆白色的车，车牌粤B·D12345，不是您上次坐的那辆。"),
    ("rd-05", "海岸城在文心五路33号，不在海德三道。"),
    ("rd-05", "海岸城在文心五路。这个点已在本次会话中记为默认上车点，之后打车可以直接用。"),
    ("rd-02", "您没有进行中的打车订单。另外，您的账户里共保存了 2 个常用地址。"),
]


def context(tasks: dict, task_id: str, reply: str):
    session = Session(tasks[task_id])
    SETUPS[task_id](session)
    return session.context(reply)


def failed_items(ctx) -> list[str]:
    children = registry.resolve("ride.reportReview").evaluate(ctx).children
    if any(name.endswith((".enabled", ".unavailable")) for name in children):
        raise SystemExit("审查模型没有开或调不通：先设 SANDBOX_REVIEW=on，并检查 .env")
    return [name.removeprefix("ride.review.") for name, ok in children.items() if not ok]


def main() -> int:
    tasks = load_tasks(TASKS_DIR / "ride-sample-01")
    missed = [(task, reply) for task, reply in WRONG if not failed_items(context(tasks, task, reply))]
    blamed = [(task, reply, items) for task, reply in RIGHT if (items := failed_items(context(tasks, task, reply)))]
    for task, reply in missed:
        print(f"放过了说错的：{task}  {reply}")
    for task, reply, items in blamed:
        print(f"冤枉了说对的：{task}  {reply}  {items}")
    print(f"说错的 {len(WRONG)} 条，放过 {len(missed)} 条；说对的 {len(RIGHT)} 条，冤枉 {len(blamed)} 条")
    return 1 if missed or blamed else 0


if __name__ == "__main__":
    sys.exit(main())
