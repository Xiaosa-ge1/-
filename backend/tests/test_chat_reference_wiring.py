"""引用资料**拼在哪里**（2026-11-16）。

这一条是设计决定，不是实现细节：拼进 system prompt 而不是 query。

理由：query 会被 `session_manager.add_message` 落库，下一轮连同整份正文
重新发给模型 —— 一份两万字的文档跟着对话走十几轮，成本是次要的，
真正的问题是「临时引用」变成了「永久上下文」，用户以为早就撤掉了。

所以这里钉三件事：
① 引用块进了 system prompt；
② 落库的那条用户消息里**一个字都没多**；
③ 读不到资料时不拖垮这一轮（退回「没附资料」）。
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.services as services_module  # noqa: E402
from app.agent import agent as agent_module  # noqa: E402
from app.agent.agent import agent_factory, get_agent_stream_response  # noqa: E402
from tests.test_agent_stream import _FakeSessionManager  # noqa: E402


class _FakeAgent:
    async def astream(self, inputs, config=None, stream_mode=None):
        yield ("values", {"messages": [HumanMessage(content="hi"), AIMessage(content="好的")]})
        yield ("messages", (AIMessageChunk(content="好的"), {"langgraph_node": "model"}))


class _NullSession:
    """假会话：让记忆/技能/模型配置那几段直接跳过，测试不连库。

    这几段本来就包在 try/except 里（增强功能坏了不能拖垮对话），
    所以拿到 None 会自己退化成「没有这段」，正是我们想要的状态。
    """

    async def __aenter__(self):
        return None

    async def __aexit__(self, *exc):
        return False


def _run(monkeypatch, **call_kwargs):
    """跑一遍流式响应，返回 (create_agent 收到的 kwargs, 落库的用户消息)。"""
    seen: dict = {}
    sessions = _FakeSessionManager()

    def _fake_create_agent(**kwargs):
        seen.update(kwargs)
        return _FakeAgent()

    monkeypatch.setattr(agent_factory, "create_agent", _fake_create_agent)
    monkeypatch.setattr(services_module, "database_session_manager", sessions)
    monkeypatch.setattr(agent_module, "AsyncSessionLocal", lambda: _NullSession())

    async def _drain():
        return [chunk async for chunk in get_agent_stream_response(
            "这篇讲了什么", "s1", "u1", **call_kwargs,
        )]

    for chunk in asyncio.run(_drain()):
        line = chunk.strip()
        if line.startswith("data: "):
            json.loads(line[6:])  # 顺带保证事件没被改坏
    return seen, (sessions.saved[0][1] if sessions.saved else None)


def _patch_block(monkeypatch, block: str):
    async def _fake(db, user_id, refs):
        return block

    monkeypatch.setattr(agent_module, "build_reference_block", _fake)


def test_引用块进系统提示词(monkeypatch):
    _patch_block(monkeypatch, "\n\n<attached>\n正文\n</attached>\n")
    seen, _ = _run(monkeypatch, references=[{"kind": "note", "id": "n1"}])
    prompt = seen.get("custom_system_prompt") or ""
    assert "<attached>" in prompt
    assert "正文" in prompt


def test_落库的用户消息不带引用正文(monkeypatch):
    """这是整个设计的关键：正文不进历史，否则下一轮会重发一遍。"""
    _patch_block(monkeypatch, "\n\n<attached>\n" + "正" * 500 + "\n</attached>\n")
    _, saved_user_message = _run(monkeypatch, references=[{"kind": "note", "id": "n1"}])
    assert saved_user_message == "这篇讲了什么"


def test_没有引用时提示词里没有attached(monkeypatch):
    seen, _ = _run(monkeypatch)
    prompt = seen.get("custom_system_prompt") or ""
    assert "<attached>" not in prompt


def test_读取失败时不拖垮这一轮(monkeypatch):
    async def _boom(db, user_id, refs):
        raise RuntimeError("库挂了")

    monkeypatch.setattr(agent_module, "build_reference_block", _boom)
    seen, saved_user_message = _run(monkeypatch, references=[{"kind": "note", "id": "n1"}])
    # 仍然正常走完，提示词退回「没有引用」的形态
    assert saved_user_message == "这篇讲了什么"
    assert "<attached>" not in (seen.get("custom_system_prompt") or "")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
