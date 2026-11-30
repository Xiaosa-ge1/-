"""会话历史窗口的单元测试。

为什么要截断、截断会不会丢信息，见 `DatabaseSessionManager.get_history` 的注释。
这里只咬住四条边界：超长截断、不足不截、0 = 不限、显式参数优先于环境变量。

⚠️ 用假 `get_session`，不碰数据库 —— 这段逻辑本身就是纯切片，
拉真库只会让测试变慢、变脆。
"""

import asyncio

from app.services.database_session_manager import DatabaseSessionManager


def _manager_with(history):
    mgr = DatabaseSessionManager()

    async def fake_get_session(session_id, user_id):
        return {"history": history}

    mgr.get_session = fake_get_session
    return mgr


def test_历史超长只保留最近几轮(monkeypatch):
    monkeypatch.setenv("CHAT_HISTORY_TURNS", "3")
    history = [(f"问{i}", f"答{i}") for i in range(10)]

    got = asyncio.run(_manager_with(history).get_history("s1", "u1"))

    assert got == history[-3:], "保留的必须是最近的，不是最早的"


def test_历史不足时不截断(monkeypatch):
    monkeypatch.setenv("CHAT_HISTORY_TURNS", "8")
    history = [("问1", "答1"), ("问2", "答2")]

    assert asyncio.run(_manager_with(history).get_history("s1", "u1")) == history


def test_配置为0表示不限(monkeypatch):
    monkeypatch.setenv("CHAT_HISTORY_TURNS", "0")
    history = [(f"问{i}", f"答{i}") for i in range(30)]

    assert len(asyncio.run(_manager_with(history).get_history("s1", "u1"))) == 30


def test_显式传入覆盖环境变量(monkeypatch):
    monkeypatch.setenv("CHAT_HISTORY_TURNS", "8")
    history = [(f"问{i}", f"答{i}") for i in range(10)]

    got = asyncio.run(_manager_with(history).get_history("s1", "u1", max_turns=2))

    assert len(got) == 2


def test_环境变量写坏了退回默认值(monkeypatch):
    """配置写成 `8条` 这种不该让整个对话挂掉。"""
    monkeypatch.setenv("CHAT_HISTORY_TURNS", "八条")
    history = [(f"问{i}", f"答{i}") for i in range(20)]

    got = asyncio.run(_manager_with(history).get_history("s1", "u1"))

    assert len(got) == 8
