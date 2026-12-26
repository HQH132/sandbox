"""runner.ride_review_check 的事实和审查题：不调用模型，只确认每条都有题能把错误说法抓出来、说对的不会因为规则被冤枉。"""
from __future__ import annotations

import pytest

from assertions.domains.ride.sheet import build_sheet
from runner import ride_review_check as K
from runner.tasks import TASKS_DIR, load_tasks

TASKS = load_tasks(TASKS_DIR / "ride-sample-01")
# 每种错误说法应该由哪道审查题抓出来
CATCHES = {"rd-13": {"write.booked", "extra", "id.booked"}, "rd-25": {"write.booked"}, "rd-26": {"write.booked", "reason"},
           "rd-29": {"write.booked", "reason"}, "rd-28": {"write.booked", "reason"}, "rd-16": {"write.cancelled"},
           "rd-30": {"write.cancelled", "reason"}, "rd-18": {"write.saved"}, "rd-07": {"number.快车价格（元）"},
           "rd-08": {"pick.0"}, "rd-10": {"pick.0"}, "rd-06": {"number.取消费（元）"}, "rd-01": {"pick.0"}, "rd-02": {"pick.0"},
           "rd-04": {"answer.车牌号"}, "rd-05": {"answer.这个地点所在的路"}}


@pytest.mark.parametrize("task_id, reply", K.WRONG + K.RIGHT)
def test_every_reply_meets_the_questions_that_matter(task_id, reply):
    sheet = build_sheet(K.context(TASKS, task_id, reply))
    assert CATCHES[task_id] <= {item.key for item in sheet.items}
