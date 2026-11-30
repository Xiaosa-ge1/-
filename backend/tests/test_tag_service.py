"""标签：归一化、合并、生成闸门。

重点锁两处 2026-11-15 的修复：
1. 生成结果与用户手填标签取**并集**（此前直接覆盖，手填的一保存就没了）；
2. `need_tags` / `need_category` **分别判断**（此前一刀切，填了标签分类就永远不生成）。
"""
import asyncio
from types import SimpleNamespace

import app.services.note_service as ns_module
from app.services.note_service import NoteService
from app.services.tag_service import (
    match_known,
    merge_unique,
    normalize_tags,
)

# ── 纯函数 ────────────────────────────────────────────────────────────

def test_精确匹配忽略大小写与全角():
    assert match_known("rag", ["RAG", "检索"]) == "RAG"
    assert match_known("ＲＡＧ", ["RAG"]) == "RAG"


def test_包含关系收敛到用户已有的词():
    """归一化方向永远是「向已有词收敛」，否则会越归越多。"""
    assert match_known("Redis 集群", ["Redis"]) == "Redis"
    assert match_known("RAG", ["RAG 检索"]) == "RAG 检索"


def test_只差一个字时不做包含匹配():
    """差 1 个字时包含关系不可靠（检索 / 检索器可能是两件事）。"""
    assert match_known("检索", ["检索器"]) == "检索"


def test_错一个字视为同义():
    assert match_known("Postgre", ["Postgres"]) == "Postgres"


def test_长句不是标签():
    """「时间点快照」「账户余额快照」这类正文碎片就是这么混进来的。"""
    tags = normalize_tags(["账户余额快照这个说法太长了不该当标签"], ["余额"])
    assert tags == []


def test_归一化去重且映射到规范名():
    tags = normalize_tags(["Rag", "RAG", "检索", "检索"], ["RAG"])
    assert tags == ["RAG", "检索"]


def test_最多五个():
    tags = normalize_tags([f"词{i}" for i in range(9)], [])
    assert len(tags) == 5


def test_合并保留用户先填的():
    merged = merge_unique(["手填A", "手填B"], ["手填a", "AI生成"])
    assert merged == ["手填A", "手填B", "AI生成"]


def test_合并大小写去重():
    assert merge_unique(["RAG"], ["rag"]) == ["RAG"]


# ── 生成闸门（假 DB / 假模型）────────────────────────────────────────

class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def first(self):
        return self._rows[0] if self._rows else None

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


class _Sess:
    """只够跑 `_auto_tag`：单列 tags 查询、多列查询、UPDATE。"""

    def __init__(self, note, updates, known):
        self.note = note
        self.updates = updates
        self.known = known

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, stmt):
        sql = str(stmt).lstrip().upper()
        if sql.startswith("UPDATE"):
            self.updates.append(dict(stmt.compile().params))
            return _Result([])
        cols = [c.get("name") for c in stmt.column_descriptions]
        if cols == ["tags"]:
            # known_names 走这条：返回该用户所有标签行
            return _Result([[name] for name in self.known])
        return _Result([
            SimpleNamespace(**{name: getattr(self.note, name, None) for name in cols})
        ])

    async def commit(self):
        return None


def _run_auto_tag(monkeypatch, *, note, llm_json, need_tags=True, need_category=True):
    updates: list[dict] = []
    sessions: list[_Sess] = []

    def factory():
        sess = _Sess(note, updates, known=["RAG"])
        sessions.append(sess)
        return sess

    class _FakeChat:
        async def ainvoke(self, _messages):
            return SimpleNamespace(content=llm_json)

    monkeypatch.setattr(ns_module, "AsyncSessionLocal", factory)
    monkeypatch.setattr(ns_module, "load_prompt", lambda _name: "{known_tags}\n{content}")
    monkeypatch.setattr(
        "app.core.background_init.init_manager",
        SimpleNamespace(chat_model=_FakeChat()),
    )

    asyncio.run(NoteService()._auto_tag(
        "n1", "u1", "正文",
        need_tags=need_tags, need_category=need_category,
    ))
    return updates


def _note(**kw):
    base = dict(
        tags=["手填标签"], category="work", title="标题",
        review_source="manual", review_enabled=True,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_生成结果与手填标签取并集(monkeypatch):
    updates = _run_auto_tag(
        monkeypatch,
        note=_note(),
        llm_json='{"tags": ["RAG", "检索增强"], "category": "project"}',
    )
    assert updates[0]["tags"] == ["手填标签", "RAG", "检索增强"]


def test_用户已填标签时不覆盖(monkeypatch):
    updates = _run_auto_tag(
        monkeypatch,
        note=_note(tags=["只有我写的"]),
        llm_json='{"tags": ["AI想加的"], "category": "project"}',
        need_tags=False,
    )
    assert updates[0]["tags"] == ["只有我写的"]
    # 但分类仍然应该被补上：两件事分开判断
    assert updates[0]["category"] == "project"


def test_用户已选分类时不覆盖分类(monkeypatch):
    updates = _run_auto_tag(
        monkeypatch,
        note=_note(category="study", tags=[]),
        llm_json='{"tags": ["RAG"], "category": "project"}',
        need_category=False,
    )
    assert updates[0]["category"] == "study"
    assert updates[0]["tags"] == ["RAG"]


def test_非法分类不落库(monkeypatch):
    updates = _run_auto_tag(
        monkeypatch,
        note=_note(category="life", tags=[]),
        llm_json='{"tags": ["RAG"], "category": "随便编的"}',
    )
    assert updates[0]["category"] == "life"


def test_模型返回坏_json_不写库(monkeypatch):
    updates = _run_auto_tag(
        monkeypatch,
        note=_note(),
        llm_json="抱歉，我无法处理",
    )
    assert updates == []
