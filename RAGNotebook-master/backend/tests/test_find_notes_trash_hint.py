"""`find_notes_tool` 的「已删除」提示（2026-11-14）。

真实故障（用户截图 + 会话库原文）：笔记《测试》确实被检索到过，用户把它彻底
删除之后再问同一篇，`find_notes` 返回 0 条、语义检索也为空，模型于是断言
「之前是我搞错了，那段数据不存在」—— 它把自己上一轮正确的回答否掉了。

修法不是让它「记住」，而是让工具能区分两种 0 条：
- 从来没有过；
- 有过，但在回收站里（30 天内可恢复）。

这里锁三件事：
1. 0 条 + 回收站有匹配 → 输出必须点名「回收站」并给出标题；
2. 0 条 + 回收站也没有 → 只输出「没有符合条件的笔记」，不许凭空安慰；
3. 回收站查询失败 → 主结果不受影响（这条查询只是解释性信息）。
"""

import asyncio
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

import app.agent.agent_tools as agent_tools  # noqa: E402
from app.agent.agent_tools import find_notes_tool, set_current_user_id  # noqa: E402


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeNoteService:
    def __init__(self, trashed=None, boom: bool = False) -> None:
        self.trashed = trashed or []
        self.boom = boom
        self.asked: list[str] = []

    async def find_notes(self, db, user_id, **kwargs):
        return {
            "total": 0,
            "title_hits": 0,
            "content_hits": 0,
            "distribution": {},
            "title_distribution": {},
            "rows": [],
            "truncated": False,
        }

    async def find_trashed_notes(self, db, user_id, keyword, limit=5):
        self.asked.append(keyword)
        if self.boom:
            raise RuntimeError("boom")
        return self.trashed


def _call() -> str:
    async def run():
        set_current_user_id("user-1")
        return await find_notes_tool.ainvoke({"keyword": "测试"})

    return asyncio.run(run())


@pytest.fixture()
def service(monkeypatch):
    def install(fake):
        monkeypatch.setattr(agent_tools, "AsyncSessionLocal", _FakeSession)
        monkeypatch.setattr(agent_tools.init_manager, "note_service", fake, raising=False)
        return fake

    return install


def test_回收站有匹配时必须明说是被删了(service):
    service(_FakeNoteService(trashed=[
        {"id": "n1", "title": "测试", "deleted_at": datetime(2026, 11, 14, 10, 14)},
    ]))
    out = _call()
    assert "回收站里有 1 篇" in out
    assert "《测试》" in out
    assert "2026-11-14 10:14" in out
    assert "30 天内可恢复" in out
    # 这句是给模型的行为约束：不许回头否定自己
    assert "不要回头否定" in out


def test_回收站也没有时不许加戏(service):
    service(_FakeNoteService())
    out = _call()
    assert "（没有符合条件的笔记）" in out
    assert "回收站" not in out


def test_回收站查询失败不影响主结果(service):
    """解释性查询不能把主查询带崩 —— 用户至少要拿到「没有符合条件的笔记」。"""
    fake = service(_FakeNoteService(boom=True))
    out = _call()
    assert "（没有符合条件的笔记）" in out
    assert fake.asked == ["测试"]
