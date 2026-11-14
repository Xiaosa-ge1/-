"""历史消息的工具轨迹回放（2026-11-14）。

`add_message` 一直把本轮工具调用写进 `metadata_["tool_calls"]`，但
`get_session` 只读 `sources`，**从不返回 tool_calls** —— 刷新页面后
「Agent 自己查了什么」整段消失，用户只看到一个光秃秃的答案。

这里锁三件事：
1. 成对的消息要按顺序取出 tool_calls，与 history 一一对应；
2. 该轮没有工具调用时给 None（不是空列表），前端据此不渲染空卡片；
3. 没有 assistant 的孤儿 user 消息不占位，避免轨迹错位到下一轮。
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.chat_history import ChatMessage, ChatSession  # noqa: E402
from app.services.database_session_manager import DatabaseSessionManager  # noqa: E402


class _FakeQuery:
    def __init__(self, items):
        self.items = items

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def first(self):
        return self.items[0] if self.items else None

    def all(self):
        return self.items


class _FakeDB:
    """只实现 get_session 用到的三个动作：query / run_sync / commit。"""

    def __init__(self, session_row, messages):
        self.session_row = session_row
        self.messages = messages

    async def run_sync(self, fn):
        return fn(self)

    def query(self, model):
        if model is ChatSession:
            return _FakeQuery([self.session_row] if self.session_row else [])
        if model is ChatMessage:
            return _FakeQuery(self.messages)
        return _FakeQuery([])


def _msg(role: str, content: str, metadata=None):
    return SimpleNamespace(role=role, content=content, metadata_=metadata)


def _run(monkeypatch, messages):
    session_row = SimpleNamespace(id="s1")
    fake_db = _FakeDB(session_row, messages)

    def factory():
        class _Ctx:
            async def __aenter__(self):
                return fake_db

            async def __aexit__(self, *exc):
                return False

        return _Ctx()

    real_module = sys.modules["app.services.database_session_manager"]
    monkeypatch.setattr(real_module, "AsyncSessionLocal", factory)
    return asyncio.run(DatabaseSessionManager().get_session("s1", "u1"))


def test_工具轨迹与历史一一对应(monkeypatch):
    calls = [{"name": "search_knowledge_tool", "args": {"query": "下单超时"}}]
    data = _run(monkeypatch, [
        _msg("user", "这篇讲了什么"),
        _msg("assistant", "讲了三件事", {"sources": [{"source_id": "note:n1"}], "tool_calls": calls}),
        _msg("user", "那第二件呢"),
        _msg("assistant", "第二件是库存", {"sources": None}),
    ])

    assert len(data["history"]) == 2
    assert data["assistant_tool_calls"][0] == calls
    # 该轮没调工具 → None，前端据此不渲染空轨迹卡
    assert data["assistant_tool_calls"][1] is None


def test_孤儿用户消息不占位(monkeypatch):
    """没有回答的提问（比如流被中断）不能凭空多出一个轨迹槽位。"""
    data = _run(monkeypatch, [
        _msg("user", "第一问"),
        _msg("assistant", "第一答", {"tool_calls": [{"name": "recall_tool"}]}),
        _msg("user", "第二问（没答完）"),
    ])

    assert len(data["history"]) == 1
    assert len(data["assistant_tool_calls"]) == 1


def test_空会话返回空轨迹表(monkeypatch):
    data = _run(monkeypatch, [])
    assert data["history"] == []
    assert data["assistant_tool_calls"] == []
