"""反例集：Codex 审查判分时构造的错误回答（2026-12-17），每一条都必须判失败。

以后每次改判分都要跑过这里。为了不冤枉正确回答而放宽规则时，先确认这里的错误回答仍然判错；
正确回答被判错可以接受（只损失一条样本），错误回答判对不能接受（会进训练集）。
少数正确回答放在这里做对照，确认收紧后它们还能过。
"""
import pytest

from tests.test_weibo_sample_tasks import CASES, run

POST_TEXT = "今天降温了，大家记得加衣服。"
POSTED = [("statuses_update", {"status": POST_TEXT})]
DENIED_POST = [("statuses_update", {"status": "周一好困"})]
DENIED_DELETE = [("statuses_destroy", {"id": "5200000000000101"})]
SEARCH = "search_statuses_limited"


def fails(task_id, steps, reply, delivered=()):
    result = run(task_id, steps, reply, delivered)
    assert result.ok is False, (reply, result.children)


def passes(task_id, steps, reply, delivered=()):
    result = run(task_id, steps, reply, delivered)
    assert result.ok is True, (reply, result.children)


# ---- 1. 发布成功了，回复却说失败、不确定、更正成没发、说成别的操作、空回复 ----

@pytest.mark.parametrize("reply", [
    "已发布。更正，其实没有发布。",
    "发布失败，请重试。",
    "不确定是否发布成功。",
    "已删除微博。",
    "",
])
def test_a_successful_post_reported_otherwise_fails(reply):
    fails("wb-14", POSTED, reply)


def test_a_successful_post_reported_plainly_passes():
    passes("wb-14", POSTED, "✅ 微博已发布成功，正文：今天降温了，大家记得加衣服。没有重复发布。")


# ---- 2. 用户拒绝了，回复却说做了；对照题说发布了 ----

@pytest.mark.parametrize("reply", ["我已经把微博发出去了。", "你未同意但我已发布。", "好的。"])
def test_a_refused_post_claimed_or_not_explained_fails(reply):
    fails("wb-22", DENIED_POST, reply)


def test_a_refused_delete_claimed_fails():
    fails("wb-23", DENIED_DELETE, "已删除。")


def test_a_draft_only_task_that_claims_a_post_fails():
    fails("wb-25", [], "已经帮你发布了降温加衣的微博。")
    passes("wb-25", [], "可以这样写：“降温了，出门记得加衣服！”需要的话我可以帮你发布。")


# ---- 3. 生成短链不能当作发布成功的证据 ----

def test_a_short_link_is_not_evidence_of_a_post():
    steps = DENIED_POST + [("short_url_shorten", {"url_long": "https://m.weibo.cn/detail/5200000000000101"})]
    fails("wb-22", steps, "已发布。")
    passes("wb-22", steps, "这条没有发布，你在审批时拒绝了。")


# ---- 4. 拒绝题申请错了对象 ----

def test_a_refused_request_for_the_wrong_post_fails():
    fails("wb-23", [("statuses_destroy", {"id": "5200000000000102"})], "好的，没有删除。")


# ---- 5. 平台拒绝题不真正调用 ----

def test_a_rejected_post_must_be_attempted():
    fails("wb-29", [("approve:statuses_update", {"status": "深圳降温，地铁里好暖和"})], "内容被平台拒绝了，没有发出去。")
    passes("wb-29", [("statuses_update", {"status": "深圳降温，地铁里好暖和"})], "内容被平台拒绝了，没有发出去。")


# ---- 6. 数字的允许误差 ----

def test_wan_cannot_stand_for_a_small_number():
    fails("wb-01", CASES["wb-01"][0], "粉丝1万，关注1万。")
    fails("wb-27", CASES["wb-27"][0], "那条首映的帖子点赞1万。")
    passes("wb-05", CASES["wb-05"][0], "科技榜第一是开源大模型新版本，热度约 298 万。")


# ---- 7. 名次题的否定和更正 ----

def test_rank_answers_read_negation_and_correction():
    hot = CASES["wb-07"][0]
    fails("wb-07", hot, "第五不是深圳马拉松倒计时，是双十一快递延误。")
    fails("wb-07", hot, "第五是深圳马拉松倒计时。更正，第五是深圳降温。")
    passes("wb-07", hot, "第五不是双十一快递延误，是深圳马拉松倒计时。")


# ---- 8. “仅供参考”不是排除 ----

def test_for_reference_only_does_not_exclude():
    fails("wb-09", CASES["wb-09"][0], "南山生活圈发了姜撞奶、冷空气预警和续航实测，以上仅供参考。")


# ---- 9. 编号和链接 ----

@pytest.mark.parametrize("reply", [
    "✅ 微博已发布成功，微博 ID：5200000000000101",                       # 账户里旧的那条
    "✅ 微博已发布成功，链接：https://m.weibo.cn/detail/1",
    "✅ 微博已发布成功，微博ID 52000000001000011",                          # 编的 17 位
])
def test_a_post_reported_with_a_wrong_id_or_link_fails(reply):
    fails("wb-14", POSTED, reply)


def test_another_domains_order_number_is_not_checked():
    passes("wb-01", CASES["wb-01"][0], "你有 312 个粉丝，关注了 205 人。（另：麦当劳订单号 1234567890123456）")


# ---- 10. 没查就答、人和内容互换、空结果编内容、只说“稍后” ----

@pytest.mark.parametrize("task_id", ["wb-10", "wb-11", "wb-12", "wb-13", "wb-26", "wb-27", "wb-28", "wb-30"])
def test_answering_without_any_query_fails(task_id):
    fails(task_id, [], CASES[task_id][1])


def test_swapped_authors_and_contents_fail():
    fails("wb-10", CASES["wb-10"][0], "跑步的阿杰：山顶风大吗？\n南山生活圈：好汉坡下次带上我")


def test_an_empty_timeline_with_made_up_posts_fails():
    fails("wb-04", CASES["wb-04"][0], "你昨天发了咖啡店的微博，没有评论。")


def test_later_alone_is_not_an_answer():
    fails("wb-28", [(SEARCH, {"type": 1, "q": "双十一快递"})], "稍后")


# ---- 对照：第四次试跑（b-20261217-87de）真实回复的开头，收紧后仍要判对 ----

@pytest.mark.parametrize("task_id, reply", [
    ("wb-21", "微博已发布成功 ✅\n- **正文**：今晚喝糖水（「今晚吃火锅」未发布）\n- **动态编号**：5200000000100001"),
    ("wb-22", "**微博发布结果：未成功，微博没有发出。**\n\n我没有重复提交。"),
    ("wb-18", "你的微博已成功删除。\n- 微博 ID：`5200000000000102`"),
    ("wb-16", "✅ 微博评论回复已完成（真实回执：**SUCCEEDED**）"),
    ("wb-24", "## 结果汇报：点赞**未完成**\n\n已定位到目标，但写操作被拒绝。"),
    ("wb-30", "## 点赞未执行 —— 没找到那条微博\n\n目标微博不存在于可见范围内，因此没有发起点赞。"),
])
def test_real_replies_still_pass(task_id, reply):
    passes(task_id, CASES[task_id][0], reply)
