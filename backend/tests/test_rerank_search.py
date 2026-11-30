"""
统一检索重排（2026-09-30 批次 2 · 3b）

原检索是「纯向量 + 距离阈值」，无重排。接入 reranker 时有两条约束必须守住：

1. 「有没有结果」仍由 `merge_sources` 的**距离阈值**判定 —— 放大召回不能把
   拒答根基（无相关内容 → 空列表）带坏。
2. reranker **只改顺序、不改 `score`** —— `score` 是供前端展示的 0-1 相似度，
   而 reranker 输出的是可负、无量纲的 logits。
"""

import asyncio

from app.rag import knowledge_search as ks


def test_recall_k_is_larger_than_return_count():
    """候选池必须显著大于返回条数，否则「接重排」等于没接"""
    assert ks._recall_k(5) > 5
    assert ks._recall_k(5) == ks.RERANK_MIN_RECALL


def test_recall_k_scales_with_top_k():
    """top_k 变大时召回要跟着变大，不能被固定值反截断"""
    assert ks._recall_k(20) >= 20 * ks.RERANK_RECALL_MULTIPLIER


def test_rerank_enabled_by_default(monkeypatch):
    monkeypatch.delenv("RERANK_ENABLED", raising=False)
    assert ks._rerank_enabled() is True


def test_rerank_can_be_disabled_by_env(monkeypatch):
    """必须能一键关掉 —— 出问题时可回滚，也可做 A/B 对照"""
    for value in ("0", "false", "no", "FALSE"):
        monkeypatch.setenv("RERANK_ENABLED", value)
        assert ks._rerank_enabled() is False


def test_rerank_text_uses_title_and_snippet():
    """全文已被 build_source_item 截成 snippet，重排只能拿标题 + 摘要"""
    text = ks._rerank_text({"title": "MySQL 索引", "snippet": "回表带来额外 IO"})
    assert "MySQL 索引" in text
    assert "回表带来额外 IO" in text


def test_rerank_items_degrades_when_service_missing(monkeypatch):
    """reranker 未就绪要降级为原顺序，绝不能让检索整体失败"""
    from app.core.background_init import init_manager

    monkeypatch.setattr(init_manager, "reorder_service", None, raising=False)
    items = [{"title": "a", "score": 0.9}, {"title": "b", "score": 0.8}]
    assert asyncio.run(ks._rerank_items("q", items)) == items


class _FakeRerankService:
    """假 reranker：分数与原 score 相反，确保重排真的改变顺序"""

    class _Model:
        def predict(self, pairs, batch_size=1):
            # 越靠后的候选分越高 → 重排必须把顺序反过来
            return [float(index) for index in range(len(pairs))]

    @property
    async def model(self):
        return self._Model()


def test_rerank_items_changes_order_but_keeps_score(monkeypatch):
    """核心约束：只改顺序、不改 score —— 否则前端「相似度」展示口径失真"""
    from app.core.background_init import init_manager

    monkeypatch.setattr(init_manager, "reorder_service", _FakeRerankService(), raising=False)
    items = [
        {"title": "a", "score": 0.9},
        {"title": "b", "score": 0.5},
        {"title": "c", "score": 0.1},
    ]
    out = asyncio.run(ks._rerank_items("q", items))

    assert [item["title"] for item in out] != ["a", "b", "c"]  # 顺序确实变了
    assert {item["title"]: item["score"] for item in out} == {"a": 0.9, "b": 0.5, "c": 0.1}
    assert all("rerank_score" in item for item in out)


def _stub_search(items):
    async def _fake(user_id, query, top_k):
        return list(items)

    return _fake


def test_search_unified_still_returns_empty_when_nothing_relevant(monkeypatch):
    """放大召回后，「库里确实没有」仍必须返回空列表 —— 拒答的根基不能坏"""
    irrelevant = [{
        "source_id": "note:x", "source_type": "note", "title": "无关",
        "snippet": "s", "score": 1.5,  # 距离 1.5 > 阈值 1.1 → 判为不相关
    }]
    monkeypatch.setattr(ks, "_search_notes", _stub_search(irrelevant))
    monkeypatch.setattr(ks, "_search_knowledge_base", _stub_search(irrelevant))

    assert asyncio.run(ks.search_unified("u1", "q", 5)) == []


def test_search_unified_enlarges_recall(monkeypatch):
    """确认真的放大了召回 k —— 否则候选池仍是 5 条、重排无从发挥"""
    seen: list[int] = []

    async def _record(user_id, query, top_k):
        seen.append(top_k)
        return []

    monkeypatch.setattr(ks, "_search_notes", _record)
    monkeypatch.setattr(ks, "_search_knowledge_base", _record)

    asyncio.run(ks.search_unified("u1", "q", 5))
    assert seen == [ks._recall_k(5), ks._recall_k(5)]
