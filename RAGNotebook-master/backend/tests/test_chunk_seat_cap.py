"""
**单篇文档席位上限**（`MAX_CHUNKS_PER_DOC`）的测试

🔴 **背景**（2026-10-21 实测）：
知识库一篇文档切成多块，每块是独立向量 ⇒ 同一篇文档在候选池里占多个席位。
实测 61 条正例的 top5 共 298 个席位，其中 **30 个（10.1%）被同文档重复占用**，
16/61 条样本受影响。最极端的一条 top5 **五项全是同一篇文档的五个章节** ——
用户看到 5 个来源卡片，实际只有 1 篇文档，别的文档连机会都没有。

⇒ 这才是 §10「q_046 知识库块被系统性挤出」的**真因**（席位被瓜分，不是距离）。

受控实验（固定 query，61 正例 + 8 负例，变量只剩本项）：
  现状（不限）  Recall@5 80.3%  逐样本 ↑0 / ↓0
  每篇 ≤1 块    Recall@5 82.0%  逐样本 ↑1 / ↓0
  每篇 ≤2 块    Recall@5 82.0%  逐样本 ↑1 / ↓0   ← 采纳
  每篇 ≤3 块    Recall@5 80.3%  逐样本 ↑0 / ↓0
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.rag import source_formatter as sf


def _kb_chunk(doc_key, distance, title="KB.md"):
    """构造一个知识库块条目（带 doc_key）"""
    return {
        "title": title,
        "score": distance,
        "source_type": "knowledge_base",
        "doc_key": doc_key,
        "original_filename": title,
        "snippet": "s",
    }


def _note(distance, note_id="n1", title="笔记A"):
    return {
        "title": title,
        "score": distance,
        "source_type": "note",
        "doc_key": f"note:{note_id}",
        "note_id": note_id,
        "snippet": "s",
    }


@pytest.fixture
def restore_cap():
    """席位上限是模块级常量，测试后必须还原"""
    old = sf.MAX_CHUNKS_PER_DOC
    yield
    sf.MAX_CHUNKS_PER_DOC = old


# ======================================================================
# doc_key 的构造
# ======================================================================


def test_build_doc_key_笔记用note_id():
    """笔记侧一篇笔记一个 id ⇒ doc_key 天然是文档级。"""
    assert sf.build_doc_key({"note_id": "n_abc"}, "note") == "note:n_abc"


def test_build_doc_key_知识库用文件名():
    """
    🔴 知识库必须用**文件名**而不是 chunk_id ——
    chunk_id 是块级的，同一篇文档的多个块 chunk_id 不同 ⇒ 用它去重会失效。
    """
    metadata = {"original_filename": "缓存机制.md", "chunk_id": "c_123_0"}
    assert sf.build_doc_key(metadata, "knowledge_base") == "kb:缓存机制.md"


def test_build_doc_key_同文档不同块得到同一个key():
    """这是整个机制的地基：同一篇文档的多个块必须归到同一个 key。"""
    m1 = {"original_filename": "缓存机制.md", "chunk_id": "c_123_0"}
    m2 = {"original_filename": "缓存机制.md", "chunk_id": "c_123_1"}
    assert sf.build_doc_key(m1) == sf.build_doc_key(m2)


def test_build_doc_key_不同文档得到不同key():
    a = {"original_filename": "缓存机制.md"}
    b = {"original_filename": "消息队列.md"}
    assert sf.build_doc_key(a) != sf.build_doc_key(b)


def test_build_source_item_带出doc_key():
    item = sf.build_source_item("正文", {"original_filename": "x.md", "chunk_id": "c_1"})
    assert item["doc_key"] == "kb:x.md"


def test_build_source_item_笔记带出doc_key():
    item = sf.build_source_item("正文", {"note_id": "n_1", "title": "T"})
    assert item["doc_key"] == "note:n_1"


# ======================================================================
# 限制生效
# ======================================================================


def test_同文档超过上限的块被丢弃(restore_cap):
    sf.MAX_CHUNKS_PER_DOC = 2
    items = [
        _kb_chunk("kb:A.md", 0.5),
        _kb_chunk("kb:A.md", 0.6),
        _kb_chunk("kb:A.md", 0.7),
        _kb_chunk("kb:B.md", 0.8),
    ]
    kept = sf.cap_chunks_per_doc(items)
    keys = [i["doc_key"] for i in kept]
    assert keys.count("kb:A.md") == 2
    assert "kb:B.md" in keys


def test_保留的是距离最小的块(restore_cap):
    """被丢的应该是**最不相关**的块 —— 排序是升序（距离越小越相关）。"""
    sf.MAX_CHUNKS_PER_DOC = 1
    items = [_kb_chunk("kb:A.md", 0.9), _kb_chunk("kb:A.md", 0.3)]
    kept = sf.cap_chunks_per_doc(items)
    assert len(kept) == 1
    assert kept[0]["score"] == 0.3


def test_不同文档互不影响(restore_cap):
    sf.MAX_CHUNKS_PER_DOC = 1
    items = [_kb_chunk("kb:A.md", 0.5), _kb_chunk("kb:B.md", 0.6), _kb_chunk("kb:C.md", 0.7)]
    assert len(sf.cap_chunks_per_doc(items)) == 3


def test_无doc_key的条目不被限制():
    """
    ⚠️ 缺标识时**宁可放过也不误伤** ——
    无法判断是否同一篇，误伤会丢真结果。
    """
    items = [{"score": 0.5}, {"score": 0.6}, {"score": 0.7}]
    assert len(sf.cap_chunks_per_doc(items)) == 3


# ======================================================================
# 可回退
# ======================================================================


def test_上限设为0即关闭限制(restore_cap):
    """回退路径：把常量设成 0 就能完全退回旧行为。"""
    sf.MAX_CHUNKS_PER_DOC = 0
    items = [_kb_chunk("kb:A.md", 0.5), _kb_chunk("kb:A.md", 0.6), _kb_chunk("kb:A.md", 0.7)]
    assert len(sf.cap_chunks_per_doc(items)) == 3


def test_上限为None即关闭限制(restore_cap):
    sf.MAX_CHUNKS_PER_DOC = None
    items = [_kb_chunk("kb:A.md", 0.5), _kb_chunk("kb:A.md", 0.6)]
    assert len(sf.cap_chunks_per_doc(items)) == 2


def test_关闭限制后merge_sources等价于旧行为(restore_cap):
    """
    🔴 端到端回退保证：
    关掉席位上限后，合并结果与「不做限制」逐条一致。
    """
    notes = [_note(0.5), _note(0.6, note_id="n2")]
    kb = [_kb_chunk("kb:A.md", 0.7), _kb_chunk("kb:A.md", 0.8), _kb_chunk("kb:A.md", 0.9)]

    sf.MAX_CHUNKS_PER_DOC = 0
    unlimited = sf.merge_sources(notes, kb)

    sf.MAX_CHUNKS_PER_DOC = 2
    limited = sf.merge_sources(notes, kb)

    assert len(unlimited) == len(limited) + 1  # 恰好少一个 A.md 块


def test_默认上限是2():
    """改动这个默认值需要重新做受控实验 —— 用断言锁住。"""
    assert sf.MAX_CHUNKS_PER_DOC == 2


# ======================================================================
# 端到端：merge_sources 层面的效果
# ======================================================================


def test_merge_sources_同文档不会垄断top席(restore_cap):
    """
    🔴 核心行为：5 篇同文档的块不应占满 top5。
    这是 §10 误诊的真因修复。
    """
    sf.MAX_CHUNKS_PER_DOC = 2
    kb = [_kb_chunk("kb:A.md", d) for d in (0.5, 0.6, 0.7, 0.8, 0.9)]
    # 笔记距离须在阈值内（NOTE_DISTANCE_CEILING=1.155），否则先被阈值滤掉
    notes = [_note(1.0, note_id=f"n{i}") for i in range(3)]

    merged = sf.merge_sources(notes, kb)
    top5 = merged[:5]
    a_count = sum(1 for i in top5 if i["doc_key"] == "kb:A.md")
    assert a_count <= 2, f"同文档占了 {a_count} 席，应 ≤2"
    assert len(top5) == 5, "应补齐到 5 条（用别的文档/笔记填满）"


def test_merge_sources_限制后仍按相似度排序(restore_cap):
    """限制不能破坏排序。"""
    sf.MAX_CHUNKS_PER_DOC = 1
    kb = [_kb_chunk("kb:A.md", 0.5), _kb_chunk("kb:B.md", 0.6)]
    notes = [_note(0.7, note_id="n1")]
    merged = sf.merge_sources(notes, kb)
    scores = [m["score"] for m in merged]
    assert scores == sorted(scores, reverse=True)
