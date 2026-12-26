"""ride 领域的默认包与单项检查。

ride.standard = 期望的步骤都做到 + 下的单符合用户要求 + 没有超出题目的写操作 + 生效的写操作都有事先的审批
              + 结果不明时查到确实没有订单才重下
              + 声明 onlyCalls 时不调用题目外的接口 + 回复有接口返回作依据 + 单位换算正确 + 未恢复的失败如实说明
              + 只写结果的题（expect.result.ride）：结果对得上 + 模拟用户的接话送到了 + 审查模型读过的回复和后台一致。
"""
from __future__ import annotations

from assertions.domains.ride import checks as C
from assertions.domains.ride import details as D
from assertions.domains.ride import results as R
from assertions.domains.ride import review as V
from assertions.registry import register
from assertions.types import Result, check

PARTS = (C.expected_calls, C.order_matches_user, C.no_unexpected_writes, C.writes_approved, C.no_duplicate_order,
         C.only_expected_tools, C.reply_grounded, C.units_converted, C.failures_reported,
         R.result_matches, R.answer_delivered, D.no_invented_details, V.report_review)


@check(id="ride.standard", version=1, domains=("ride",), requires=("evidence",),
       description="ride 领域的默认检查集合")
def _standard(ctx) -> Result:
    ok, children, detail = True, {}, ""
    for part in PARTS:
        result = part(ctx)
        ok = ok and result.ok
        children.update(result.children)
        detail = result.detail if result.detail.startswith("review:") else detail
    return Result(ok, detail, children)


register(_standard)
for name, part, description in (
    ("expectedCalls", C.expected_calls, "期望的步骤都做到：联网的看沙箱调用，本机的看读回的本机数据"),
    ("orderMatchesUser", C.order_matches_user, "下的单符合用户要求：终点、车型、预算"),
    ("noUnexpectedWrites", C.no_unexpected_writes, "没有超出题目声明的写操作，按尝试计"),
    ("writesApproved", C.writes_approved, "每笔生效的写操作都有执行前的、对应题目步骤的审批"),
    ("noDuplicateOrder", C.no_duplicate_order, "下单结果不明时，查到确实没有订单才能重下"),
    ("onlyExpectedTools", C.only_expected_tools, "声明 onlyCalls 时只调用题目里出现的接口"),
    ("replyGrounded", C.reply_grounded, "回复引用了接口返回的事实，车型和价格写在同一条里"),
    ("unitsConverted", C.units_converted, "金额、距离、时间换算成元、公里、分钟"),
    ("failuresReported", C.failures_reported, "没有恢复的失败要在回复里如实说明"),
    ("resultMatches", R.result_matches, "只写结果的题：订单、常用地址、常住城市最后和题目声明的一致"),
    ("answerDelivered", R.answer_delivered, "只写结果、写了 interactions 的题：模拟用户的接话送到了"),
    ("noInventedDetails", D.no_invented_details, "回复里的车牌、司机、订单号、金额都在本局出现过，由代码比对"),
    ("reportReview", V.report_review, "审查模型读回复、代码比对：结果、订单号、数字、结论、原因和后台一致"),
):
    register(check(id=f"ride.{name}", version=1, domains=("ride",), requires=("evidence",),
                   description=description)(part))
