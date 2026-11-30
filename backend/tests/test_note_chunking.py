"""
笔记分块（3c）

**为什么**：一篇笔记整篇一个向量时，那个向量是全篇各主题的平均 ——
一篇「骑行+收纳+预算+睡眠」的杂记，对任何单一主题的查询都不够近，
排不进前 5 也会被相关度阈值滤掉。切块后子主题各自拥有向量。

本文件覆盖三件事：
1. 切块纯函数（`chunk_note` / `merge_short_chunks`）—— 含「不丢内容」这条硬约束；
2. 写入侧（`_write_note_vectors`）—— 多块落库 + 先清旧块（避免孤儿向量）；
3. 检索侧（`_search_notes` / `unique_note_ids`）—— 放大抓取 + 按 note_id 去重。
"""

import asyncio
import re
import types

from app.rag import knowledge_search as ks
from app.rag.chunking import merge_short_chunks
from app.rag.note_chunker import (
    NOTE_CHUNK_MIN_LENGTH,
    NOTE_FINE_CHUNK_SIZE,
    NOTE_MAX_CHUNK_LEN,
    NOTE_RECALL_EXPANSION,
    chunk_note,
)
from app.services.note_service import NoteService, unique_note_ids

# ---------------- 1. 切块纯函数 ----------------

_SHORT_NOTE = "今天读了《非暴力沟通》，区分观察与评论是最难的一步。"

_LONG_NOTE = "\n\n".join(
    f"## 小节{index}\n这是第 {index} 段内容，记了一些具体的事，长度适中。" * 4
    for index in range(1, 9)
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text)


def test_short_note_stays_single_chunk():
    """短于块长的笔记必须仍只切 1 块 —— 行为与分块前完全一致，不引入回归"""
    assert len(chunk_note(_SHORT_NOTE)) == 1


def test_long_note_is_split():
    """长笔记必须被拆开，否则「子主题各自有向量」无从谈起"""
    assert len(chunk_note(_LONG_NOTE)) > 1


def test_chunk_note_preserves_content():
    """🔴 切块不能丢内容 —— 这正是必须 keep_separator=True 的原因"""
    chunks = chunk_note(_LONG_NOTE)
    assert _norm("".join(chunks)) == _norm(_LONG_NOTE)


def test_chunk_size_is_bounded():
    """单块不能失控：上限 = 块长 + 块长下限（合并只会把短块并进来）

    🔴 2026-10-04：细切粒度已从 400 降到 150（`NOTE_FINE_CHUNK_SIZE`），
    并新增「块长上限」`NOTE_MAX_CHUNK_LEN = 400` 供语义合并使用。
    **断言的含义不变** —— 仍验证「合并不会让块长失控」，只是上限的来源换了。
    """
    for chunk in chunk_note(_LONG_NOTE):
        assert len(chunk) <= NOTE_MAX_CHUNK_LEN + NOTE_CHUNK_MIN_LENGTH


def test_chunk_count_equals_fine_split():
    """块数应等于「纯细切」的块数（不再有短块合并这一步）。

    🔴 2026-10-04：短块合并已移除（`NOTE_CHUNK_MIN_LENGTH = 0`）。
    理由：150 粒度下**最长块就是 150**，短块现象不再产生；若保留下限 150，
    所有块都会被并回一块 = 取消分块。
    本条锁住这个行为 —— 若将来有人重新加回短块合并，这条会红。
    """
    content = "。".join(f"第{i}句是一段相对完整的话，长度适中用于测试切块" for i in range(1, 61))
    chunks = chunk_note(content)
    assert len(chunks) > 1
    # 纯细切的块数（不调 semantic_merge，因为 embed_fn=None）
    from app.rag.chunking import build_char_splitter
    from app.rag.note_chunker import NOTE_CHUNK_OVERLAP, NOTE_CHUNK_SEPARATORS

    splitter = build_char_splitter(
        size=NOTE_FINE_CHUNK_SIZE,
        overlap=NOTE_CHUNK_OVERLAP,
        separators=NOTE_CHUNK_SEPARATORS,
        keep_separator=True,
    )
    assert len(chunks) == len([c for c in splitter.split_text(content) if c.strip()])


def test_no_chunk_exceeds_fine_split_size():
    """🔴 细切结果**天然**不超过细切粒度（这是「碎块不会再产生」的根本原因）。

    旧实现产过 22 个 <100 字的「长段落尾巴」；150 粒度下不存在这种块。
    """
    content = "。".join(f"第{i}句是一段相对完整的话，长度适中用于测试切块" for i in range(1, 61))
    for chunk in chunk_note(content):
        assert len(chunk) <= NOTE_FINE_CHUNK_SIZE


def test_chunk_note_handles_empty():
    assert chunk_note("") == []
    assert chunk_note("   \n\t  ") == []


def test_merge_short_chunks_absorbs_tail():
    assert merge_short_chunks(["A" * 300, "B" * 50], 150) == ["A" * 300 + "B" * 50]


def test_merge_short_chunks_absorbs_short_head():
    """首块过短时没有「前一块」可并，必须并入后一块，不能丢弃"""
    assert merge_short_chunks(["A" * 50, "B" * 300], 150) == ["A" * 50 + "B" * 300]


def test_merge_short_chunks_keeps_single_chunk():
    """整篇本来就很短（只切出 1 块）时，不能凭空改动"""
    assert merge_short_chunks(["A" * 50], 150) == ["A" * 50]


# ---------------- 2. 写入侧 ----------------

class _RecordingCollection:
    """带标题口径时 `_write_note_vectors` 走 Chroma 底层 `_collection.upsert`，这里接住参数"""

    def __init__(self):
        self.upserted = None

    def upsert(self, ids=None, embeddings=None, metadatas=None, documents=None):
        self.upserted = {
            "ids": ids,
            "embeddings": embeddings,
            "metadatas": metadatas,
            "documents": documents,
        }


class _RecordingStore:
    def __init__(self):
        self.deleted = None
        self.docs = None
        self.ids = None
        self._collection = _RecordingCollection()

    def delete(self, where=None):
        self.deleted = where

    def add_documents(self, documents, ids=None):
        self.docs = documents
        self.ids = ids


def _service_with_fake_store(embed_model=None):
    # 绕过 __init__：本用例只验写入逻辑，不需要真的连 ChromaDB
    service = NoteService.__new__(NoteService)
    service._notes_store = _RecordingStore()
    # 与 __init__ 保持一致：不给模型时 `_write_note_vectors` 会退回纯细切
    service._embed_model = embed_model
    return service


class _AlwaysSameEmbedder:
    """所有文本返回同一向量 → 相邻相似度 1.0 → 必然全部粘回一块。

    🔴 用来证明「传了 `embed_fn` 就真的会走语义合并」——
    真实链路曾漏传 `embed_fn`，块数停在纯细切的 388 块、最长块 150，不报错也不告警。
    """

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0, 0.0]

    # 写入侧走的是批量口（`_embed_batch`），真实 Embeddings 实现都有这个方法
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(t) for t in texts]


def test_write_note_vectors_传了模型就一定走语义合并():
    """🔴 回归测试：曾经漏传 `embed_fn` → 语义合并静默不生效（388 块 = 纯细切数）"""
    service = _service_with_fake_store(embed_model=_AlwaysSameEmbedder())

    count = service._write_note_vectors("u1", "n1", "标题", _LONG_NOTE)

    # 全部相似 → 粘成一块（受 max_len 上限约束，可能不止一块，但必须远少于纯细切）
    fine_only = len(chunk_note(sanitize_content_for_test(_LONG_NOTE)))
    assert count < fine_only, f"传了 embed_fn 却没合并：{count} == 纯细切 {fine_only}"


def test_write_note_vectors_无模型时退回纯细切():
    """拿不到嵌入模型时必须能降级，而不是抛异常打断建笔记（正文已落 MySQL）"""
    service = _service_with_fake_store(embed_model=None)
    count = service._write_note_vectors("u1", "n1", "标题", _LONG_NOTE)
    assert count == len(chunk_note(sanitize_content_for_test(_LONG_NOTE)))
    assert count > 1


def sanitize_content_for_test(text: str) -> str:
    """`_write_note_vectors` 内部会先过 `sanitize_content`，此处复现同一口径。"""
    from app.utils.input_sanitizer import sanitize_content

    return sanitize_content(text)


def test_write_note_vectors_splits_into_chunks():
    service = _service_with_fake_store()
    store = service._notes_store

    count = service._write_note_vectors("u1", "n1", "标题", _LONG_NOTE)

    assert count == len(store.docs) > 1
    assert store.ids == [f"n1__c{index}" for index in range(count)]
    assert all(doc.metadata["note_id"] == "n1" for doc in store.docs)
    assert all(doc.metadata["chunk_count"] == count for doc in store.docs)
    assert [doc.metadata["chunk_index"] for doc in store.docs] == list(range(count))


def test_write_note_vectors_clears_old_chunks_first():
    """必须先按 note_id 清旧块：块数变少时（5→3）否则会留下孤儿向量"""
    service = _service_with_fake_store()
    service._write_note_vectors("u1", "n1", "标题", _LONG_NOTE)
    assert service._notes_store.deleted == {"note_id": "n1"}


def test_write_note_vectors_handles_blank_content():
    service = _service_with_fake_store()
    assert service._write_note_vectors("u1", "n1", "标题", "   ") == 0
    assert service._notes_store.docs is None  # 没内容就不写，但仍清了旧块


# ---------------- 3. 检索侧 ----------------

def _doc(note_id: str, text: str, title: str = "T"):
    return types.SimpleNamespace(
        page_content=text,
        metadata={"note_id": note_id, "title": title, "user_id": "u1", "doc_type": "note"},
    )


class _FakeNoteStore:
    def __init__(self, pairs):
        self.pairs = pairs
        self.seen_k = None

    def similarity_search_with_score(self, query, k=None, filter=None):
        self.seen_k = k
        return list(self.pairs)


def _install_fake_store(monkeypatch, pairs):
    from app.core.background_init import init_manager

    store = _FakeNoteStore(pairs)
    monkeypatch.setattr(
        init_manager, "note_service",
        types.SimpleNamespace(notes_store=store), raising=False,
    )
    return store


def test_search_notes_保留同篇多块(monkeypatch):
    """
    🔴 **2026-11-29 行为变更**：不再按 note_id 收敛。

    同篇的多个段落可能各自回答了问题的不同侧面，提前只留「距离最小的一块」
    等于在向量阶段替 rerank 做了多样性决策。让步数交给重排后的
    `_take_diverse`（按 rerank 分、一篇一条）处理。

    原断言是「n1 只留高分块」，现在三块全留、按距离升序。
    """
    pairs = [
        (_doc("n1", "低分块"), 0.9),
        (_doc("n1", "高分块"), 0.3),
        (_doc("n2", "唯一块"), 0.8),
    ]
    _install_fake_store(monkeypatch, pairs)

    items = asyncio.run(ks._search_notes("u1", "q", 5))

    assert len(items) == 3
    assert [item["snippet"] for item in items] == ["高分块", "唯一块", "低分块"]
    assert [item["score"] for item in items] == [0.3, 0.8, 0.9]
    assert {item["source_id"] for item in items} == {"note:n1", "note:n2"}


def test_search_notes_enlarges_fetch(monkeypatch):
    """抓取量必须放大，否则多块占位会让「去重后的笔记数」缩水"""
    store = _install_fake_store(monkeypatch, [])
    asyncio.run(ks._search_notes("u1", "q", 5))
    assert store.seen_k == 5 * NOTE_RECALL_EXPANSION


def test_search_notes_caps_at_top_k(monkeypatch):
    """去重后仍要按距离取前 top_k 条"""
    pairs = [(_doc(f"n{index}", f"块{index}"), index / 100) for index in range(1, 11)]
    _install_fake_store(monkeypatch, pairs)

    items = asyncio.run(ks._search_notes("u1", "q", 3))

    assert [item["source_id"] for item in items] == ["note:n1", "note:n2", "note:n3"]


def test_search_notes_source_id_is_stable_across_chunks(monkeypatch):
    """所有块必须映射到同一个 source_id，二级检索才能按它取回整篇

    🔴 2026-11-29：块不再收敛成一条，但 source_id 仍需一致 ——
    `_take_diverse` 靠 `doc_key` 收敛，`doc_key` 又由 note_id 派生。
    """
    _install_fake_store(monkeypatch, [(_doc("n1", "块A"), 0.4), (_doc("n1", "块B"), 0.5)])
    items = asyncio.run(ks._search_notes("u1", "q", 5))
    assert len(items) == 2, "两块都应保留，收敛交给重排后的 _take_diverse"
    assert {item["source_id"] for item in items} == {"note:n1"}


def test_unique_note_ids_keeps_first_appearance():
    docs = [_doc("a", "1"), _doc("b", "2"), _doc("a", "3"), _doc("c", "4")]
    assert unique_note_ids(docs) == ["a", "b", "c"]


def test_unique_note_ids_skips_documents_without_note_id():
    docs = [types.SimpleNamespace(page_content="x", metadata={}), _doc("a", "y")]
    assert unique_note_ids(docs) == ["a"]
