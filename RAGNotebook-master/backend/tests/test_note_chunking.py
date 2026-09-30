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
from app.rag.note_chunker import (
    NOTE_CHUNK_MIN_LENGTH,
    NOTE_CHUNK_SIZE,
    NOTE_RECALL_EXPANSION,
    chunk_note,
    merge_short_chunks,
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
    """单块不能失控：上限 = 块长 + 块长下限（合并只会把短块并进来）"""
    for chunk in chunk_note(_LONG_NOTE):
        assert len(chunk) <= NOTE_CHUNK_SIZE + NOTE_CHUNK_MIN_LENGTH


def test_no_tiny_fragments():
    """不能产出几十字的碎块 —— 它们的向量信息量低却照样占候选位"""
    content = "。".join(f"第{i}句是一段相对完整的话，长度适中用于测试切块" for i in range(1, 61))
    chunks = chunk_note(content)
    assert len(chunks) > 1
    assert all(len(chunk) >= NOTE_CHUNK_MIN_LENGTH for chunk in chunks)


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

class _RecordingStore:
    def __init__(self):
        self.deleted = None
        self.docs = None
        self.ids = None

    def delete(self, where=None):
        self.deleted = where

    def add_documents(self, documents, ids=None):
        self.docs = documents
        self.ids = ids


def _service_with_fake_store():
    # 绕过 __init__：本用例只验写入逻辑，不需要真的连 ChromaDB
    service = NoteService.__new__(NoteService)
    service._notes_store = _RecordingStore()
    return service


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


def test_search_notes_dedupes_and_keeps_closest_chunk(monkeypatch):
    """同一笔记多块 → 只留一条，且是**距离最小**的那块（snippet 因此更贴题）"""
    pairs = [
        (_doc("n1", "低分块"), 0.9),
        (_doc("n1", "高分块"), 0.3),
        (_doc("n2", "唯一块"), 0.8),
    ]
    _install_fake_store(monkeypatch, pairs)

    items = asyncio.run(ks._search_notes("u1", "q", 5))

    assert [item["source_id"] for item in items] == ["note:n1", "note:n2"]
    assert items[0]["snippet"] == "高分块"
    assert items[0]["score"] == 0.3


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
    """所有块必须映射到同一个 source_id，二级检索才能按它取回整篇"""
    _install_fake_store(monkeypatch, [(_doc("n1", "块A"), 0.4), (_doc("n1", "块B"), 0.5)])
    items = asyncio.run(ks._search_notes("u1", "q", 5))
    assert len(items) == 1
    assert items[0]["source_id"] == "note:n1"


def test_unique_note_ids_keeps_first_appearance():
    docs = [_doc("a", "1"), _doc("b", "2"), _doc("a", "3"), _doc("c", "4")]
    assert unique_note_ids(docs) == ["a", "b", "c"]


def test_unique_note_ids_skips_documents_without_note_id():
    docs = [types.SimpleNamespace(page_content="x", metadata={}), _doc("a", "y")]
    assert unique_note_ids(docs) == ["a"]
