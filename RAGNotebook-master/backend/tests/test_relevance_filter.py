"""
相关度截断与「有无结果」判定的测试

背景（实测数据，2026-09-25 探针）：
两源检索返回的 score 是**距离**（越小越相似），量纲随查询浮动：
- 真实命中：最相关那条 0.35 ~ 1.00
- 空白区话题（库里确无该主题）：最相关那条 1.18 ~ 1.32
分界在 1.1 附近。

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
    """用实测数据回归：真实命中通过、空白区话题被挡住"""
    real_hits = [0.35, 0.53, 0.64, 0.70, 0.80, 1.00]
    blank_zone = [1.18, 1.22, 1.24, 1.29, 1.30, 1.32]
    assert has_relevant_hit([_item(s) for s in real_hits], ceild=RELEVANCE_DISTANCE_CEILING) is True
    assert has_relevant_hit([_item(s) for s in blank_zone], ceild=RELEVANCE_DISTANCE_CEILING) is False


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
