import asyncio
import logging

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage

from app.agent.agent import agent_factory


class _FakeToolModel(GenericFakeChatModel):
    """支持 bind_tools 的假模型：create_agent 会绑定工具，原生 fake 未实现该方法"""

    def bind_tools(self, tools, **kwargs):
        return self


def _fake_model():
    """构造假模型，避免测试依赖真实 LLM 调用"""
    return _FakeToolModel(messages=iter([AIMessage(content="ok")]))


def test_agent_is_langgraph_graph(monkeypatch):
    """Agent 必须是 LangGraph 图，AgentExecutor 不消费中间件"""
    monkeypatch.setattr(agent_factory, "_create_chat_model", lambda *a, **k: _fake_model())
    agent = agent_factory.create_agent()
    assert type(agent).__name__ == "CompiledStateGraph"


def test_middleware_hooks_are_actually_invoked(monkeypatch, caplog):
    """中间件钩子必须真实触发，证明从死代码变为生效（生产链路是异步的）"""
    monkeypatch.setattr(agent_factory, "_create_chat_model", lambda *a, **k: _fake_model())
    agent = agent_factory.create_agent()
    with caplog.at_level(logging.INFO):
        asyncio.run(agent.ainvoke({"messages": [HumanMessage("hi")]}))
    assert "before_agent" in caplog.text
    assert "after_agent" in caplog.text


def test_agent_accepts_custom_system_prompt(monkeypatch):
    """system_prompt 必须支持自定义，RAG 上下文注入依赖它"""
    monkeypatch.setattr(agent_factory, "_create_chat_model", lambda *a, **k: _fake_model())
    agent = agent_factory.create_agent(custom_system_prompt="只回答资料里的内容")
    result = asyncio.run(agent.ainvoke({"messages": [HumanMessage("hi")]}))
    assert result["messages"]


def test_agent_returns_messages_with_final_answer(monkeypatch):
    """调用后 messages 末尾必须是模型的最终回答"""
    monkeypatch.setattr(agent_factory, "_create_chat_model", lambda *a, **k: _fake_model())
    agent = agent_factory.create_agent()
    result = asyncio.run(agent.ainvoke({"messages": [HumanMessage("hi")]}))
    assert result["messages"][-1].content == "ok"


# ======================================================================
# 失败模式（2026-11-27）：工具异常与 token 预算
# ======================================================================


def _request(messages=None, name="find_notes_tool"):
    from types import SimpleNamespace

    return SimpleNamespace(
        tool_call={"name": name, "id": "call-1", "args": {}},
        state={"messages": messages or []},
        tool=None,
        runtime=None,
    )


def test_tool_error_becomes_error_tool_result():
    """工具抛异常必须变成 status=error 的 tool_result，不能中断整轮"""
    from app.agent.agent_middleware import _guarded_tool_call

    async def boom(request):
        raise RuntimeError("数据库连接超时")

    result = asyncio.run(_guarded_tool_call(_request(), boom))
    assert result.status == "error"
    assert "find_notes_tool" in result.content
    assert "RuntimeError" in result.content
    assert "数据库连接超时" in result.content


def test_token_budget_blocks_tool_calls():
    """超预算后不再执行工具，只回一条 error 让模型收尾"""
    from app.agent.agent_middleware import TOKEN_BUDGET, _guarded_tool_call

    used_up = AIMessage(
        content="…",
        usage_metadata={
            "input_tokens": 1,
            "output_tokens": 1,
            "total_tokens": TOKEN_BUDGET + 1,
        },
    )
    called = {"n": 0}

    async def handler(request):
        called["n"] += 1
        return "不该走到这里"

    result = asyncio.run(_guarded_tool_call(_request([used_up]), handler))
    assert result.status == "error"
    assert "预算" in result.content
    assert called["n"] == 0, "超预算还执行了工具，预算等于没有"


def test_normal_tool_call_passes_through():
    from app.agent.agent_middleware import _guarded_tool_call

    async def handler(request):
        return "ok"

    assert asyncio.run(_guarded_tool_call(_request(), handler)) == "ok"


def test_token_budget_ignores_history():
    """历史消息的用量不算进本轮 —— 否则聊得越久越容易被预算误伤"""
    from app.agent.agent_middleware import TOKEN_BUDGET, _guarded_tool_call

    expired = {
        "input_tokens": 1,
        "output_tokens": 1,
        "total_tokens": TOKEN_BUDGET * 2,
    }
    messages = [
        HumanMessage("很早以前的问题"),
        AIMessage(content="历史回答", usage_metadata=expired),
        HumanMessage("这次的问题"),
    ]

    async def handler(request):
        return "ok"

    assert asyncio.run(_guarded_tool_call(_request(messages), handler)) == "ok"
