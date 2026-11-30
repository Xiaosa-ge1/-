"""`find_notes_tool` 的「参考来源」行（2026-11-17）。

问题：本工具此前只输出 `1. 《标题》 … source_id: note:x`，而来源解析器
`parse_sources_from_text` 只认 `[n] 笔记《标题》 (source_id: …)` ⇒ 走这条路线的回答
在评测里 `sources` 恒为空，召回、引用支持率、前端来源卡片一律记成「没找到」，
哪怕它已经把正确那篇连同 note_id 交回去了（实测 q_062/064/065/071）。

这里锁四件事：
1. 末尾能解析出来源，条数与明细一致；
2. 标题自带书名号时**不被截断**（这是 11-17 修过的同一个坑，来源行不能复发）；
3. 编号与检索工具共用本轮注册表：已用过的号复用，新条目递增；
4. 0 条时不出现空的「参考来源」块。
"""

import asyncio
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

import app.agent.agent_tools as agent_tools  # noqa: E402
from app.agent.agent_tools import find_notes_tool, set_current_user_id  # noqa: E402
from app.rag.knowledge_search import parse_sources_from_text  # noqa: E402


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeNoteService:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    async def find_notes(self, db, user_id, **kwargs):
        count = len(self.rows)
        return {
            "total": count,
            "title_hits": count,
            "content_hits": count,
            "distribution": {},
            "title_distribution": {},
            "rows": self.rows,
            "truncated": False,
        }


def _row(note_id: str, title: str) -> dict:
    return {
        "id": note_id,
        "title": title,
        "category": "study",
        "created_at": datetime(2026, 10, 21),
    }


def _call(config=None) -> str:
    async def run():
        set_current_user_id("user-1")
        return await find_notes_tool.ainvoke({"keyword": "卡片笔记"}, config=config)

    return asyncio.run(run())


@pytest.fixture()
def install(monkeypatch):
    def _install(rows: list[dict]):
        monkeypatch.setattr(agent_tools, "AsyncSessionLocal", _FakeSession)
        monkeypatch.setattr(
            agent_tools.init_manager, "note_service", _FakeNoteService(rows), raising=False
        )

    return _install


def test_来源行可解析且条数与明细一致(install):
    install([
        _row("n1", "《卡片笔记》第二次读：把想法变成可检索的东西"),
        _row("n2", "卡片笔记先记三行"),
    ])
    out = _call()

    sources = parse_sources_from_text(out)
    assert [s["source_id"] for s in sources] == ["note:n1", "note:n2"]
    assert [s["index"] for s in sources] == [1, 2]


def test_标题自带书名号时来源行不截断(install):
    """`《卡片笔记》第二次读…` 曾被解析成 `《卡片笔记`，导致召回被误判未命中"""
    install([_row("n1", "《卡片笔记》第二次读：把想法变成可检索的东西")])
    sources = parse_sources_from_text(_call())

    assert sources[0]["title"] == "《卡片笔记》第二次读：把想法变成可检索的东西"


def test_明细仍用清单序号_不与引用编号混用(install):
    install([_row("n1", "卡片笔记先记三行")])
    out = _call()

    # 明细行保持 `1. 《…》`；引用编号只出现在「参考来源」块里
    assert "\n1. 《卡片笔记先记三行》" in out
    assert out.index("参考来源") < out.index("[1] 笔记《卡片笔记先记三行》")


def test_编号复用本轮注册表(install):
    """同一篇在检索里已拿过 3 号，这里必须复用；新条目从 4 起"""
    install([
        _row("n1", "卡片笔记先记三行"),
        _row("n2", "卡片笔记与知识网络"),
    ])
    config = {"configurable": {"source_index": {"note:n1": 3}}}

    sources = parse_sources_from_text(_call(config))

    assert [s["index"] for s in sources] == [3, 4]
    assert config["configurable"]["source_index"]["note:n2"] == 4


def test_零条时不出现来源块(install):
    install([])
    out = _call()

    assert "参考来源" not in out
    assert parse_sources_from_text(out) == []
