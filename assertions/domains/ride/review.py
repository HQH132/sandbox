"""ride 领域的汇报审查：ride.reportReview。只用于只写结果的题（expect.result.ride）。

分工和微博一样：后台发生了什么由代码写成事实清单（sheet.py），回复怎么说的由审查模型读，对不对由代码比对。
和微博不同的一点：打车的结果题没有正则可以兜底，所以没开审查（SANDBOX_REVIEW=off）时直接判不通过，
检查项叫 ride.review.enabled。这样忘了开审查时整批都会失败，一眼就能看出来，不会把没核对过的回复收进训练集。
"""
from __future__ import annotations

from assertions import review as RV
from assertions.domains.ride.results import same_quantity, spec_of
from assertions.domains.ride.sheet import build_sheet
from assertions.review_client import mode, record_for
from assertions.types import Result


def report_review(ctx) -> Result:
    if spec_of(ctx) is None:
        return Result(True)
    if mode() == "off":
        return Result(False, "set SANDBOX_REVIEW=on for ride result tasks", {"ride.review.enabled": False})
    sheet = build_sheet(ctx)
    record = record_for(sheet, same_quantity, ctx.evidence.get("runId"))
    if record is None or record.unavailable:
        return Result(False, "review unavailable", {"ride.review.unavailable": False})
    # 用记录里审查模型的原始回答重新比对，不直接取当时的结论：比对规则以后改了，重算旧批次不用再花钱调用
    verdicts = RV.validate(sheet, RV.parse(record.raw), same_quantity)
    children = {f"ride.review.{name}": verdict.ok for name, verdict in verdicts.items()}
    return Result(all(children.values()), f"review:{record.key}", children)
