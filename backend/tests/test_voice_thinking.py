"""语音链路的思考开关（2026-11-09，**已回滚**）

**做过什么**：曾让 `voice=true` 的请求按请求关思考（`custom_thinking=False`），
实测省约 1.7s。

**为什么回滚**：真机日志证明 qwen3.8-flash 关闭思考后会把过渡语当最终回答 ——
`content='让我先看看你现在的笔记情况。'`、`tool_calls=[]`、`output_tokens=8`、
`output_token_details` 无 reasoning、`finish_reason='stop'`。Agent 图就地结束，
用户什么都没拿到。省下的 1.7s 不值这个代价。

**保留了什么**：`build_openai_compat_chat_model(thinking=...)` 这个**通用能力**保留，
默认 `None`（读环境变量），对所有既有调用方无影响。下面的测试锁两件事：
① 形参默认必须是 None；② 语音请求不再传 False。
"""
import asyncio
import json
import sys
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.services as services_module  # noqa: E402
from app.agent.agent import agent_factory, get_agent_stream_response  # noqa: E402
from app.utils.factory import build_openai_compat_chat_model  # noqa: E402
from tests.test_agent_middleware import _FakeToolModel  # noqa: E402
from tests.test_agent_stream import _FakeSessionManager  # noqa: E402


def _captured_request(monkeypatch, **kwargs) -> dict:
    """构造模型时捕获真正发出去的参数（不联网）。"""
    monkeypatch.setenv("CHAT_BASE_URL", "http://example.test/v1")
    monkeypatch.setenv("CHAT_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_MODEL", "test-model")

    captured: dict = {}

    class _FakeChatOpenAI:
        def __init__(self, **init_kwargs):
            captured.update(init_kwargs)

    import langchain_openai

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", _FakeChatOpenAI)
    build_openai_compat_chat_model(**kwargs)
    return captured


def test_形参默认必须是None():
    """None = 沿用环境变量。写成 True/False 会让所有调用方被静默改行为。"""
    import inspect

    signature = inspect.signature(build_openai_compat_chat_model)
    assert signature.parameters["thinking"].default is None


def test_不传时沿用环境变量(monkeypatch):
    monkeypatch.setenv("CHAT_ENABLE_THINKING", "0")
    assert _captured_request(monkeypatch)["extra_body"]["enable_thinking"] is False

    monkeypatch.setenv("CHAT_ENABLE_THINKING", "1")
    assert _captured_request(monkeypatch)["extra_body"]["enable_thinking"] is True


def test_显式False能压过全局开(monkeypatch):
    """语音链路要的正是这个：全局开着，但本次关掉。"""
    monkeypatch.setenv("CHAT_ENABLE_THINKING", "1")
    captured = _captured_request(monkeypatch, thinking=False)
    assert captured["extra_body"]["enable_thinking"] is False


def test_显式True能压过全局关(monkeypatch):
    monkeypatch.setenv("CHAT_ENABLE_THINKING", "0")
    captured = _captured_request(monkeypatch, thinking=True)
    assert captured["extra_body"]["enable_thinking"] is True


def _run_stream(monkeypatch, **call_kwargs) -> dict:
    """跑一遍流式响应，返回模型工厂实际收到的参数。"""
    seen: dict = {}

    def _fake_create_chat_model(
        custom_model=None, custom_thinking=None, model_config=None, streaming=True
    ):
        seen["custom_thinking"] = custom_thinking
        # 2026-11-15：多了一个用户自定义网关参数，签名同步扩一位
        seen["model_config"] = model_config
        # 2026-11-28：多了一个 streaming（评测传 False 绕开流式 usage 膨胀）。
        # 记下来是为了锁住「页面与语音链路仍然是流式」—— 只有 run_eval 该关它。
        seen["streaming"] = streaming
        return _FakeToolModel(messages=iter([AIMessage(content="好的")]))

    monkeypatch.setattr(agent_factory, "_create_chat_model", _fake_create_chat_model)
    monkeypatch.setattr(services_module, "database_session_manager", _FakeSessionManager())

    async def _drain():
        return [chunk async for chunk in get_agent_stream_response(
            "今天有什么安排", "s1", "u1", **call_kwargs,
        )]

    for chunk in asyncio.run(_drain()):
        line = chunk.strip()
        if line.startswith("data: "):
            json.loads(line[6:])  # 事件必须是合法 JSON，顺带保证没被改坏
    return seen


def test_语音请求不再关闭思考(monkeypatch):
    """回滚后语音与页面一样走默认思考 —— 否则模型会把过渡语当答案直接 stop。"""
    seen = _run_stream(monkeypatch, voice=True)
    assert seen["custom_thinking"] is None, "voice=true 不得再传 custom_thinking=False"


def test_页面请求不传思考开关(monkeypatch):
    """非语音链路保持 None ⇒ 走环境变量，与改造前完全一致。"""
    seen = _run_stream(monkeypatch, voice=False)
    assert seen["custom_thinking"] is None
    assert seen["streaming"] is True, "页面链路必须保持流式（只有 run_eval 该关）"


def test_语音链路保持流式(monkeypatch):
    """流式是页面的默认行为；评测关流式不能顺带把语音也关掉。

    2026-11-28：`streaming=False` 是为绕开 SiliconFlow 的流式 usage 膨胀而加的，
    只应在 `run_eval` 这种不需要逐字输出的场景使用。
    """
    seen = _run_stream(monkeypatch, voice=True)
    assert seen["streaming"] is True


def test_调用方显式指定时不被覆盖(monkeypatch):
    """给了 custom_thinking 就尊重它，不要用 voice 的默认值去盖。"""
    seen = _run_stream(monkeypatch, voice=True, custom_thinking=True)
    assert seen["custom_thinking"] is True


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
