"""
项 3a · 标题进 embedding 的测试（2026-10-21）

🔴 **本文件最重要的一条是 `test_embed_text_不污染_page_content`**：
它锁住的不是「标题有没有进向量」，而是「标题**没有**进 `page_content`」。
后者才是容易被无意破坏、且破坏后**静默污染 Layer 3** 的那一侧
（标题会漏进 snippet，而裁判 prompt 里标题已单独出现一次 ⇒ 重复计证）。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.rag.embed_text import (
    TITLE_BODY_SEPARATOR,
    build_embed_text,
    should_embed_title,
)

# ======================================================================
# 纯函数层：build_embed_text
# ======================================================================


def test_embed_text_标题在前正文在后():
    assert build_embed_text("卡片笔记法", "正文一段") == f"卡片笔记法{TITLE_BODY_SEPARATOR}正文一段"


def test_embed_text_标题为空时原样返回正文():
    """⚠️ 必须**原样**返回：多一个 `\n` 也是对向量的改动。"""
    assert build_embed_text("", "正文一段") == "正文一段"
    assert build_embed_text(None, "正文一段") == "正文一段"


def test_embed_text_标题是纯空白时视为无标题():
    """防的是「拼出 `'   \\n正文'`」—— 前导空白行同样会改向量。"""
    assert build_embed_text("   \n\t ", "正文一段") == "正文一段"


def test_embed_text_标题前后空白被strip():
    assert build_embed_text("  卡片笔记法  ", "正文") == f"卡片笔记法{TITLE_BODY_SEPARATOR}正文"


def test_embed_text_正文为空时不崩():
    assert build_embed_text("标题", "") == f"标题{TITLE_BODY_SEPARATOR}"


def test_embed_text_标题不会重复出现多次():
    """标题只加一次。真实笔记标题里可能自带 `\n`，不应被反复叠加。"""
    once = build_embed_text("标题", "正文")
    assert once.count("标题") == 1


# ======================================================================
# 开关判定：should_embed_title
# ======================================================================


def test_should_embed_title_开关关闭时一律False():
    assert should_embed_title("卡片笔记法", enabled=False) is False


def test_should_embed_title_开关开启且有标题时True():
    assert should_embed_title("卡片笔记法", enabled=True) is True


def test_should_embed_title_开关开启但无标题时False():
    """无标题的笔记必须退回旧路径，否则会拼出前导分隔符。"""
    assert should_embed_title("", enabled=True) is False
    assert should_embed_title(None, enabled=True) is False
    assert should_embed_title("  ", enabled=True) is False


# ======================================================================
# 调用侧：写入路径（锁住「不污染 page_content」）
# ======================================================================


class _RecordingCollection:
    """记录底层 `upsert` 的调用参数。"""

    def __init__(self):
        self.calls = []

    def upsert(self, ids=None, embeddings=None, metadatas=None, documents=None, **kwargs):
        self.calls.append(
            {"ids": ids, "embeddings": embeddings, "metadatas": metadatas, "documents": documents}
        )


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


class _FakeEmbedder:
    """记录被送去 embedding 的文本 —— 用来证明标题确实进了向量。

    🔴 向量必须让相邻块**互不相似**：否则语义合并会把全文粘成一块
    （块数=1），测试就看不出「逐块带标题」这件事了。
    做法是按字符把计数散到 64 维上 —— 不同文本落在不同方向，余弦远低于 0.65。
    """

    DIMS = 64

    def __init__(self):
        self.seen = []

    def embed_query(self, text: str) -> list[float]:
        self.seen.append(text)
        vec = [0.0] * self.DIMS
        for i, char in enumerate(text):
            vec[(ord(char) + i) % self.DIMS] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        return [v / norm for v in vec]

    # 写入侧走批量口，这里逐条转给 embed_query，`seen` 的记录口径保持不变
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(text) for text in texts]


def _write_with_switch(service, user_id, note_id, title, content, embed_title: bool):
    """在**写入的那一刻**设定开关再写。

    🔴 不能把开关塞进 `_service`：开关是模块级全局变量，
    「先建 service A（开）再建 service B（关），然后写 A」这种写法里，
    A 实际会读到B 设的关 —— 于是 A 静默走了旧路径，测试却以为在测 upsert。
    开关必须在每次写入前明确设定。
    """
    from app.services import note_service as ns

    ns.NOTE_EMBED_TITLE = embed_title
    return service._write_note_vectors(user_id, note_id, title, content)


def _service(embed_model, embed_title: bool = False):
    from app.services import note_service as ns

    service = ns.NoteService.__new__(ns.NoteService)
    service._notes_store = _RecordingStore()
    service._embed_model = embed_model
    ns.NOTE_EMBED_TITLE = embed_title
    return service


@pytest.fixture(autouse=True)
def _restore_switch():
    yield
    from app.services import note_service as ns

    ns.NOTE_EMBED_TITLE = False


# ⚠️ 长度必须 > `NOTE_FINE_CHUNK_SIZE`（150），否则**根本不会细切**（恒为1 块），
# 「逐块是否都带标题」就无从验证。实测这段约 260 字→ 细切2 块。
_LONG = (
    "第一段讲的是卡片笔记法的核心主张，主题是知识加工而不是信息囤积，"
    "写下来的价值在于迫使自己把模糊的理解变成能被别人读懂的句子。"
    "第二段讲索引应该怎么组织，提到一条笔记只写在一个地方，"
    "重复摘录同一本书的不同段落会造成多处更新，久而久之就无法保持一致。"
    "第三段讲复习节奏，说明间隔重复比集中复习更有效，"
    "因为记忆的强度来自一次次重新回想，而不是一次长时间注视。"
)


def test_embed_text_不污染_page_content():
    """
    🔴 本文件的核心断言：标题进了**向量**，但**绝不**进 `page_content`。

    这是 3a 全部设计意图的落点。若标题出现在 `documents` 里，
    它会经 `source_formatter` 截成 snippet 喂给 Agent 与 Layer 3 裁判，
    而裁判 prompt 里标题已单独出现一次 ⇒ 同一标题被当两次证据
    ⇒ 支持率虚高，且会被误读成「3a 有效」。
    """
    embedder = _FakeEmbedder()
    service = _service(embedder, embed_title=True)

    count = service._write_note_vectors("u1", "n1", "卡片笔记法操作手册", _LONG)

    store = service._notes_store
    assert count > 1
    assert len(store._collection.calls) == 1, "开关打开时应走底层 upsert"
    call = store._collection.calls[0]

    # ① 标题确实进了送去 embedding 的文本
    assert any("卡片笔记法操作手册" in t for t in embedder.seen), "标题没进向量，3a 没生效"

    # ② 但 page_content（documents）里必须没有标题
    for doc in call["documents"]:
        assert "卡片笔记法操作手册" not in doc, "标题漏进了 page_content → 会污染 Layer 3 snippet"

    # ③ 旧路径没被调用（否则会重复写一遍）
    assert store.docs is None


def test_embed_text_开关关闭时走旧路径():
    embedder = _FakeEmbedder()
    service = _service(embedder, embed_title=False)

    count = service._write_note_vectors("u1", "n1", "标题", _LONG)

    store = service._notes_store
    assert store._collection.calls == [], "开关关闭时不该走底层 upsert"
    assert store.docs is not None and len(store.docs) == count
    assert store.ids == [f"n1__c{index}" for index in range(count)]
    # 送去 embedding 的应只有纯正文（切块阶段 + 无标题拼接）
    assert not any(t.startswith("标题") for t in embedder.seen)


def test_embed_text_拿不到向量时退回旧路径():
    """
    🔴 拿不到 embedding 模型时必须退回 `add_documents`，而不是抛异常或写空向量。
    写入失败会留下「笔记已在 MySQL、向量没写」的不一致状态。
    """
    service = _service(None, embed_title=True)

    count = service._write_note_vectors("u1", "n1", "标题", _LONG)

    store = service._notes_store
    assert store._collection.calls == [], "无模型时不该走 upsert"
    assert store.docs is not None and len(store.docs) == count
    assert store.deleted == {"note_id": "n1"}, "退回旧路径时仍须先清旧块"


def test_embed_text_upsert写入的元数据与旧路径一致():
    """两条路径的 metadata 必须完全一致 —— 否则开关一开，检索侧的过滤口径就变了。"""
    on_svc = _service(_FakeEmbedder())
    off_svc = _service(_FakeEmbedder())

    _write_with_switch(on_svc, "u1", "n1", "标题", _LONG, embed_title=True)
    _write_with_switch(off_svc, "u1", "n1", "标题", _LONG, embed_title=False)

    on = on_svc._notes_store._collection.calls[0]
    off_meta = [d.metadata for d in off_svc._notes_store.docs]

    assert on["metadatas"] == off_meta
    assert on["ids"] == off_svc._notes_store.ids


def test_embed_text_正文与标题都相同的块数():
    """开关不应改变块数 —— 块数变了就说明切分被扰动，A/B 不再单变量。"""
    on_svc = _service(_FakeEmbedder())
    off_svc = _service(_FakeEmbedder())

    on_count = _write_with_switch(on_svc, "u1", "n1", "标题", _LONG, embed_title=True)
    off_count = _write_with_switch(off_svc, "u1", "n1", "标题", _LONG, embed_title=False)

    assert on_count == off_count


def test_embed_text_默认开启():
    """3a 已通过 A/B 采纳（§15.5：P@1 +6.56pt、Recall@5 +2/−0），故默认开。"""
    import importlib

    from app.services import note_service as ns

    reloaded = importlib.reload(ns)
    assert reloaded.NOTE_EMBED_TITLE is True


def test_embed_text_阈值与开关必须成对():
    """
    🔴 **耦合守卫**：`RELEVANCE_DISTANCE_CEILING = 1.155` 是在 3a **开启**状态下标定的。

    若有人只把阈值改回 1.1（或只关开关而留1.155），拒答口径即失配 ——
    实测：3a 开启 + 阈值 1.1 ⇒ 漏判 2/60 正例。

    本测试把「阈值取值必须与开关状态匹配」变成可执行的断言，
    而不是靠注释提醒（注释会被改，但断言不会）。
    """
    import importlib

    from app.rag.source_formatter import RELEVANCE_DISTANCE_CEILING
    from app.services import note_service as ns

    reloaded = importlib.reload(ns)
    if reloaded.NOTE_EMBED_TITLE:
        # 3a 开 ⇒ 必须是 3a 专属标定值1.155（平坦区 1.135~1.175 的中点）
        assert RELEVANCE_DISTANCE_CEILING == 1.155, (
            f"3a 开启时阈值应为 1.155，当前 {RELEVANCE_DISTANCE_CEILING}；"
            "若确需改阈值，必须重跑 eval/calibrate_threshold.py --dump 重新标定"
        )
    else:
        # 3a 关 ⇒ 块向量回到纯正文口径，对应 2026-10-04 的标定值 1.1
        assert RELEVANCE_DISTANCE_CEILING == 1.1, (
            f"3a 关闭时阈值应回退 1.1，当前 {RELEVANCE_DISTANCE_CEILING}；"
            "两个值必须成对切换，否则拒答口径失配"
        )


def test_embed_text_无标题笔记走旧路径即使开关打开():
    """无标题 ⇒ 不该走 upsert（否则拼出前导分隔符，白改向量）。"""
    embedder = _FakeEmbedder()
    service = _service(embedder, embed_title=True)

    service._write_note_vectors("u1", "n1", "   ", _LONG)

    assert service._notes_store._collection.calls == []
    assert service._notes_store.docs is not None
