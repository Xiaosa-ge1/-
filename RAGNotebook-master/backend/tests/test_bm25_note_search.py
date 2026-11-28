"""BM25 混合检索（笔记侧）的契约测试

只测**纯函数**部分：l2 距离、**距离准入**、RRF 融合定序。
IO 部分（Chroma / BM25Retriever）由集成冒烟单独覆盖 —— 单测不碰真库。

其中 `_admit_by_distance` 是本次改动的**安全红线**：
它保证 BM25 引入的新条目必须过「与向量侧同一把尺子」，
否则拒答机制（无相关内容 → 返回空列表）会被 BM25 的噪声破坏。
"""

import asyncio
import math

import pytest
from langchain_community.retrievers import BM25Retriever
from langchain_community.retrievers.bm25 import default_preprocessing_func
from langchain_core.documents import Document

from app.rag.knowledge_search import (
    _admit_by_distance,
    _l2_distance,
    _rrf_order,
)
from app.rag.retrievers.hybrid_retriever import CHROMA_ID_KEY, HybridRetriever
from app.rag.retrievers.zh_tokenizer import tokenize_zh


class TestL2Distance:
    """口契约：平方 L2，与 Chroma 返回的 score 同量纲（2026-11-28 修）"""

    def test_identical_vectors_are_zero(self):
        assert _l2_distance([1.0, 2.0], [1.0, 2.0]) == 0.0

    def test_known_value_is_squared(self):
        """3² + 4² = 25，**不开根号** —— 开方会让 BM25 准入比向量侧松一档"""
        assert _l2_distance([0.0, 0.0], [3.0, 4.0]) == pytest.approx(25.0)

    def test_matches_chroma_score_scale(self):
        """归一化向量的平方 L2 必须等于 `2 - 2cos`

        阈值 1.155 就是按这个量纲标定的：等价于 cos ≥ 0.42。
        若这里开方，同一个 1.155 会变成 cos ≥ 0.33，多放一档噪声进来。
        """
        angle = math.pi / 3  # cos = 0.5
        vec_a = [1.0, 0.0]
        vec_b = [math.cos(angle), math.sin(angle)]
        assert _l2_distance(vec_a, vec_b) == pytest.approx(2 - 2 * 0.5)


class TestAdmitByDistance:
    """C1 红线：BM25 独有条目必须过与向量侧同一把尺子"""

    def test_keeps_close_candidate(self):
        admitted = _admit_by_distance([("n1", [0.5, 0.0])], [0.0, 0.0], 1.1)
        assert admitted == pytest.approx({"n1": 0.25})

    def test_drops_far_candidate(self):
        """距离 > 阈值 → 不准入（保住拒答机制的关键）"""
        assert _admit_by_distance([("n1", [2.0, 0.0])], [0.0, 0.0], 1.1) == {}

    def test_boundary_is_inclusive(self):
        """边界用例按平方口径取：sqrt(1.1)² = 1.1"""
        admitted = _admit_by_distance([("n1", [math.sqrt(1.1), 0.0])], [0.0, 0.0], 1.1)
        assert admitted == pytest.approx({"n1": 1.1})

    def test_mixed_candidates(self):
        admitted = _admit_by_distance(
            [("n1", [0.3, 0.0]), ("n2", [5.0, 0.0]), ("n3", [0.9, 0.0])],
            [0.0, 0.0],
            1.1,
        )
        assert set(admitted) == {"n1", "n3"}

    def test_empty_candidates(self):
        assert _admit_by_distance([], [0.0, 0.0], 1.1) == {}


class TestRrfOrder:
    def test_single_list_keeps_input_order(self):
        hits = {"a": (0.1, None), "b": (0.2, None)}
        assert _rrf_order(hits, {}) == ["a", "b"]

    def test_hit_by_both_lists_outranks_hit_by_one(self):
        """两路都命中 → RRF 分更高，排在单路命中之前"""
        vector_hits = {"a": (0.1, None), "b": (0.2, None)}
        bm25_hits = {"b": (0.3, None), "c": (0.4, None)}
        assert _rrf_order(vector_hits, bm25_hits)[0] == "b"

    def test_all_candidates_present(self):
        order = _rrf_order({"a": (0.1, None)}, {"b": (0.2, None)})
        assert set(order) == {"a", "b"}

    def test_both_empty(self):
        assert _rrf_order({}, {}) == []

    def test_bm25_only_candidates_are_included(self):
        order = _rrf_order({}, {"x": (0.5, None), "y": (0.6, None)})
        assert order == ["x", "y"]


class TestZhTokenizerActuallyFixesBm25:
    """离线对照：证明「换分词器」带来的是**真实差异**，不是换个地方摆

    不依赖 embedding、不依赖网络 —— 纯 BM25 计算。
    """

    QUERY = "水箱容量"
    DOC = "扫拖一体机器人的水箱容量怎么选"

    def test_default_tokenizer_has_zero_overlap_on_chinese(self):
        """🔴 根因证据：默认分词下查询与文档**没有任何共同 token**"""
        overlap = set(default_preprocessing_func(self.QUERY)) & set(
            default_preprocessing_func(self.DOC)
        )
        assert overlap == set()

    def test_zh_tokenizer_has_real_overlap(self):
        """修好后：查询与文档共享 bigram → BM25 能算分"""
        overlap = set(tokenize_zh(self.QUERY)) & set(tokenize_zh(self.DOC))
        assert overlap == {"水箱", "箱容", "容量"}

    def test_bm25_ranks_matching_doc_first_with_zh_tokenizer(self):
        docs = [
            Document(page_content="缓存没清，脑子也满，先清理再思考。"),
            Document(page_content="消息队列选型要考虑吞吐与顺序性。"),
            Document(page_content=self.DOC),
        ]
        retriever = BM25Retriever.from_documents(
            documents=docs, k=3, preprocess_func=tokenize_zh
        )
        assert retriever.invoke(self.QUERY)[0].page_content == self.DOC


class _FakeChromaStore:
    """只实现 HybridRetriever 用到的那一点接口（不碰真库、不联网）"""

    def __init__(self, items: list[tuple[str, str, dict]]):
        self.items = items

    def get(self, include=None, where=None):  # noqa: ARG002 - 签名对齐 Chroma
        return {
            "ids": [item[0] for item in self.items],
            "documents": [item[1] for item in self.items],
            "metadatas": [item[2] for item in self.items],
        }


class TestHybridRetrieverBackwardCompat:
    """长文链路零影响的契约：新参数默认关闭"""

    def _store(self):
        return _FakeChromaStore(
            [("c1", "扫拖一体机器人的水箱容量怎么选", {"note_id": "n1", "user_id": "u"})]
        )

    def test_default_preprocess_func_is_none(self):
        assert HybridRetriever(self._store()).preprocess_func is None

    def test_chroma_id_not_written_by_default(self):
        retriever = HybridRetriever(self._store(), preprocess_func=tokenize_zh)
        bm25 = asyncio.run(retriever.get_bm25_retriever("u"))
        assert CHROMA_ID_KEY not in bm25.invoke("水箱容量")[0].metadata

    def test_chroma_id_written_when_requested(self):
        retriever = HybridRetriever(self._store(), preprocess_func=tokenize_zh)
        bm25 = asyncio.run(retriever.get_bm25_retriever("u", include_ids=True))
        assert bm25.invoke("水箱容量")[0].metadata[CHROMA_ID_KEY] == "c1"

    def test_missing_user_id_returns_none(self):
        retriever = HybridRetriever(self._store(), preprocess_func=tokenize_zh)
        assert asyncio.run(retriever.get_bm25_retriever(None)) is None
