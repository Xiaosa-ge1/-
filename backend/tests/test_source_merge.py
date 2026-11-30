from app.rag.source_formatter import merge_sources, normalize_distances


def test_normalize_smaller_distance_gets_higher_score():
    """距离越小，归一化后的相似度必须越高"""
    result = normalize_distances([0.2, 0.8])
    assert result[0] > result[1]


def test_normalize_result_in_unit_range():
    """归一化结果必须落在 0-1；距离越小相似度越高"""
    result = normalize_distances([0.1, 0.5, 0.9])
    assert all(0.0 <= r <= 1.0 for r in result)
    assert result[0] > result[1] > result[2]


def test_normalize_is_absolute_not_batch_relative():
    """⚠️ 关键回归：归一化必须是绝对的，不能随批内最大值浮动。

    旧实现用批内 min-max，导致「全都不相关」的一批里最不相关的那条也拿满分，
    分数失去绝对意义 → 无法判断「有没有结果」→ 拒答失效、无关来源挂在回答下。
    """
    far = [1.3, 1.5, 1.7]        # 一批全都不相关的距离
    result = normalize_distances(far)
    # 批内归一化会把 1.3 抬到 1.0；绝对口径下它必须仍是低分
    assert max(result) < 0.5


def test_normalize_same_distance_gives_same_score_in_any_batch():
    """同一个距离在任何批次里都得到同一个相似度，否则跨查询不可比"""
    alone = normalize_distances([0.5])[0]
    in_batch = normalize_distances([0.2, 0.5, 1.4])[1]
    assert alone == in_batch


def test_normalize_empty_input():
    assert normalize_distances([]) == []


def test_merge_sources_sorts_by_relevance():
    """合并后必须按相似度降序，否则 top-k 取不到真正相关的"""
    notes = [{"source_id": "note:a", "score": 0.2}, {"source_id": "note:b", "score": 1.0}]
    kb = [{"source_id": "kb:c", "score": 0.5}]
    merged = merge_sources(notes, kb)
    scores = [m["score"] for m in merged]
    assert scores == sorted(scores, reverse=True)


def test_merge_sources_ranks_closer_document_higher():
    """跨源比较必须按真实接近程度，笔记里更近的应排在知识库之后/之前都合理，
    但同一源内部距离更小的必须更靠前"""
    notes = [{"source_id": "note:a", "score": 0.2}, {"source_id": "note:b", "score": 0.9}]
    kb = [{"source_id": "kb:c", "score": 0.5}]
    merged = merge_sources(notes, kb)
    by_id = {m["source_id"]: m["score"] for m in merged}
    assert by_id["note:a"] > by_id["note:b"]
    assert by_id["kb:c"] > by_id["note:b"]


def test_merge_sources_drops_unrelated_items():
    """⚠️ 关键回归：长尾无关项必须被截掉，否则会出现「问 A 挂 B」的来源污染"""
    notes = [{"source_id": "note:a", "score": 0.3}]
    kb = [
        {"source_id": "kb:good", "score": 0.6},
        {"source_id": "kb:junk", "score": 1.45},   # 长尾，实测常见于知识库结果第 4 条
    ]
    merged = merge_sources(notes, kb)
    assert {m["source_id"] for m in merged} == {"note:a", "kb:good"}


def test_merge_sources_returns_empty_when_nothing_relevant():
    """两源全都不相关时必须返回空列表，让上层能如实告知「没找到」"""
    notes = [{"source_id": "note:a", "score": 1.3}]
    kb = [{"source_id": "kb:c", "score": 1.5}]
    assert merge_sources(notes, kb) == []


def test_merge_sources_keeps_both_source_types():
    """双源合并后，笔记与知识库都必须保留，不能被吃掉"""
    notes = [{"source_id": "note:a", "source_type": "note", "score": 0.2}]
    kb = [{"source_id": "kb:c", "source_type": "knowledge_base", "score": 0.4}]
    merged = merge_sources(notes, kb)
    assert {m["source_type"] for m in merged} == {"note", "knowledge_base"}
