"""
相关度截断与「有无结果」判定的测试

背景（实测数据，**2026-10-04 重新标定**，脚本 `eval/calibrate_threshold.py`）：
两源检索返回的 score 是**距离**（越小越相似）。块结构为「细切 150 → 语义合并 0.65 → 上限 400/1000」：
- 正例（有标准来源，标准来源那一块）：0.310 ~ 1.075，中位 0.680
- 负例（`should_refuse`，最小距离）：1.009 ~ 1.421，中位 1.171
阈值 1.1 落在两组之间（**两组重叠 0.066**，见 `source_formatter` 注释里的具体重叠样本）。

⚠️ 旧数据（2026-09-25，400 粒度）是「正例 0.35~1.00 / 负例 1.18~1.32」的**完全分离**，
细切使分布压缩、**已不成立**。本文件的数据已随之更新。

因此「库里有没有」不能用「返回条数是否 > 0」判断（向量检索永远返回 top-k），
而要用「有没有任何一条足够相关」。这批测试把这个口径锁死。
"""

from app.rag.source_formatter import (
    RELEVANCE_DISTANCE_CEILING,
    filter_relevant,
    has_relevant_hit,
    normalize_distances,
)


def _item(score: float, source_id: str = "x") -> dict:
    return {"source_id": source_id, "score": score}


# ---------- 有无关结果判定 ----------

def test_has_relevant_hit_true_for_close_distance():
    """距离明显小（很相似）→ 算有结果"""
    assert has_relevant_hit([_item(0.35), _item(1.6)], ceild=RELEVANCE_DISTANCE_CEILING) is True


def test_has_relevant_hit_false_when_all_far():
    """全部距离都大（都不沾边）→ 算无结果，这是拒答的前提"""
    assert has_relevant_hit([_item(1.2), _item(1.5)], ceild=RELEVANCE_DISTANCE_CEILING) is False


def test_has_relevant_hit_false_for_empty():
    """空列表自然无结果"""
    assert has_relevant_hit([], ceild=RELEVANCE_DISTANCE_CEILING) is False


def test_has_relevant_hit_boundary_is_inclusive():
    """恰好等于阈值算命中，边界不能含糊"""
    ceiling = 1.1
    assert has_relevant_hit([_item(1.1)], ceild=ceiling) is True
    assert has_relevant_hit([_item(1.100001)], ceild=ceiling) is False


def test_ceiling_separates_real_hits_from_blank_zone():
    """用 2026-10-04 重标定的实测数据回归。

    🔴 **新数据是「重叠」而非「完全分离」** —— 旧版测试用 1.18~1.32 的空白区数据，
    在新分布下已不成立（细切使距离压缩，负例最小值降到 1.009）。
    本测试如实反映新分布：**典型值**必须分开，同时把重叠边界也显式断言出来，
    避免「哪天分布又变了但测试照过」。
    """
    real_hits = [0.310, 0.553, 0.680, 0.882, 1.075]      # 正例分位 + 实测最大值
    blank_zone = [1.161, 1.171, 1.194, 1.282, 1.421]     # 负例中位 ~ 最大值
    assert has_relevant_hit([_item(s) for s in real_hits], ceild=RELEVANCE_DISTANCE_CEILING) is True
    assert has_relevant_hit([_item(s) for s in blank_zone], ceild=RELEVANCE_DISTANCE_CEILING) is False


def test_ceiling_overlap_boundary_is_known():
    """🔴 显式锁住**已知的重叠**：负例 q_076/q_080 最小距 1.009 < 1.1 → 会被误判「有结果」。

    这不是 bug 而是**已知的语料设计缺陷**（留白区主题「微前端」离语料里的
    「前端缓存」语义太近）。真解法是改语料让留白区更远，不是调阈值。
    本测试的作用是：**哪天分布变了，第一时间发现**。
    """
    assert has_relevant_hit([_item(1.009)], ceild=RELEVANCE_DISTANCE_CEILING) is True
    # 同一主题的另两条负例则正常被挡住
    assert has_relevant_hit([_item(1.161)], ceild=RELEVANCE_DISTANCE_CEILING) is False


# ---------- 长尾截断 ----------

def test_filter_relevant_drops_unrelated_tail():
    """高分前缀里混进长尾无关项时，长尾必须被截掉

    实测场景：「消息队列选型」知识库前三条 0.35/0.54/0.65（真相关），
    第 4 条突然跳到 1.41（无关）——这就是污染来源列表的长尾。
    """
    items = [_item(0.35, "a"), _item(0.54, "b"), _item(0.65, "c"), _item(1.41, "d"), _item(1.58, "e")]
    kept = filter_relevant(items, ceild=RELEVANCE_DISTANCE_CEILING)
    assert [i["source_id"] for i in kept] == ["a", "b", "c"]


def test_filter_relevant_keeps_distance_order():
    """截断后必须保持原本的距离升序（越相关越靠前）"""
    items = [_item(0.4, "a"), _item(0.9, "b"), _item(1.5, "c")]
    kept = filter_relevant(items, ceild=RELEVANCE_DISTANCE_CEILING)
    assert [i["score"] for i in kept] == [0.4, 0.9]


def test_filter_relevant_returns_empty_when_nothing_close():
    """全都不相关时返回空列表，调用方据此如实告知「没找到」"""
    assert filter_relevant([_item(1.3), _item(1.5)], ceild=RELEVANCE_DISTANCE_CEILING) == []


def test_filter_relevant_handles_empty_and_missing_score():
    """空列表与缺 score 字段都不能崩，缺分视为不可判定并剔除"""
    assert filter_relevant([], ceild=RELEVANCE_DISTANCE_CEILING) == []
    assert filter_relevant([{"source_id": "x"}], ceild=RELEVANCE_DISTANCE_CEILING) == []


def test_filter_relevant_ignores_input_order():
    """输入顺序被打乱也要按距离排序后截断，不能依赖调用方保证有序"""
    items = [_item(1.5, "c"), _item(0.4, "a"), _item(0.9, "b")]
    kept = filter_relevant(items, ceild=RELEVANCE_DISTANCE_CEILING)
    assert [i["source_id"] for i in kept] == ["a", "b"]


# ---------- 归一化：距离 → 相似度（供展示与合并排序） ----------

def test_normalize_distance_zero_gives_top_similarity():
    """距离为 0（完全相同）应得最高相似度，且该值有绝对意义（不随查询浮动）"""
    assert normalize_distances([0.0])[0] == 1.0


def test_normalize_distance_grows_as_distance_increases():
    """距离越大相似度越低，且单调"""
    result = normalize_distances([0.0, 0.5, 1.0])
    assert result[0] > result[1] > result[2]


def test_normalize_similarity_stays_non_negative_for_far_distance():
    """距离很远时相似度压到 0 而不是负值，避免负数排序诡异"""
    assert normalize_distances([5.0])[0] == 0.0
    assert all(v >= 0.0 for v in normalize_distances([0.0, 2.0, 9.0]))
