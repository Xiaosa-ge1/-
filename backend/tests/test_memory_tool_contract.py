"""记忆「召回 → 删除」的接口契约（2026-11-14）。

真实故障（用户截图 + 会话库原文）：
用户说「把刚才那条 Text 列的记忆忘掉」，`recall_tool` 找到了唯一一条，
模型却传了 `memory_id="1"`，`forget_tool` 回「没找到」；模型再猜一次仍然失败，
最后让用户去面板手动删。

根因不是模型：`recall_tool` 只输出序号，**从来没有输出过 memory_id**。
删除工具却强制要 36 位 UUID —— 两个工具对不上，任务必然做不成。

这里锁四件事：
1. 召回结果必须带完整 memory_id，并明确「序号不是 ID」；
2. 把序号/短 ID 传给 forget 时，在进服务层之前就拒绝（避免无意义的重试）；
3. 合法 ID 能删掉；
4. 未知 ID 返回「没找到」，而不是抛异常。
"""

import asyncio
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

import app.agent.agent_tools as agent_tools  # noqa: E402
from app.agent.agent_tools import (  # noqa: E402
    forget_tool,
    recall_tool,
    set_current_user_id,
)

MEMORY_ID = "3f6c1b2e-8a4d-4f7b-9c1e-2d5a6b7c8d9e"


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeMemoryService:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def recall(self, db, user_id, query, top_k=5):
        return [
            SimpleNamespace(
                id=MEMORY_ID,
                kind="trap",
                purpose="避免建表语句里给 Text 列写默认值",
                content="Text 列不支持 DEFAULT。",
                trust_level="T1",
            )
        ]

    async def forget(self, db, user_id, memory_id):
        self.deleted.append(memory_id)
        return memory_id == MEMORY_ID


def _call(tool, args: dict) -> str:
    async def run():
        set_current_user_id("user-1")
        return await tool.ainvoke(args)

    return asyncio.run(run())


@pytest.fixture()
def memory(monkeypatch):
    fake = _FakeMemoryService()
    monkeypatch.setattr(agent_tools, "AsyncSessionLocal", _FakeSession)
    monkeypatch.setattr(
        "app.services.memory_service.memory_service", fake, raising=False
    )
    return fake


def test_召回结果必须带完整_memory_id(memory):
    out = _call(recall_tool, {"query": "Text 列 默认值"})
    assert f"memory_id: {MEMORY_ID}" in out
    assert "序号不是 ID" in out
    # 序号仍然要保留，用户看得懂「第几条」
    assert out.startswith("找到 1 条相关经验")


def test_序号不能当_id_用(memory):
    out = _call(forget_tool, {"memory_id": "1"})
    assert "不合法" in out
    assert "36 位" in out
    # 关键：压根不该进服务层
    assert memory.deleted == []


def test_合法_id_能删掉(memory):
    out = _call(forget_tool, {"memory_id": MEMORY_ID})
    assert out == "已删除。"
    assert memory.deleted == [MEMORY_ID]


def test_未知_id_返回没找到(memory):
    other = str(uuid.uuid4())
    out = _call(forget_tool, {"memory_id": other})
    assert "没找到" in out
    assert memory.deleted == [other]
