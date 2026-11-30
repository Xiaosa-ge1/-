"""流式 usage 去重的回归测试。

模拟两种网关的真实行为：

- **SiliconFlow**：每块都带累计 usage（11 → 12 → 13），LangChain 相加得 36（错）
- **阿里云 / OpenAI**：只有最后一块带 usage（空 choices），相加得 100（本来就对）

期望：两种都得到「最后一次的真值」。
"""

import asyncio

from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk

from app.utils.stream_usage import dedupe_stream_usage


def _chunk(text: str = "", usage: dict | None = None) -> ChatGenerationChunk:
    return ChatGenerationChunk(message=AIMessageChunk(content=text, usage_metadata=usage))


def _fake_model(chunks: list):
    """只有流式出口的假模型"""

    class _Model:
        _astream = None
        _stream = None

        async def agen(self, *args, **kwargs):
            for c in self._chunks:
                yield c

        def gen(self, *args, **kwargs):
            for c in self._chunks:
                yield c

        def __init__(self, chunks):
            self._chunks = chunks

    m = _Model(chunks)
    m._astream = m.agen
    m._stream = m.gen
    return m


def _merge(chunks: list) -> AIMessageChunk:
    """按 LangChain 的方式逐块相加 —— usage 会被累加，这正是问题所在"""
    merged = None
    for chunk in chunks:
        merged = chunk.message if merged is None else merged + chunk.message
    return merged


def _collect_async(model) -> list:
    async def run():
        out = []
        async for c in model._astream(None):
            out.append(c)
        return out

    return asyncio.run(run())


SILICONFLOW_STREAM = [
    _chunk("缓", {"input_tokens": 10, "output_tokens": 1, "total_tokens": 11}),
    _chunk("存", {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}),
    _chunk("击穿", {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13}),
]

CONFORMANT_STREAM = [
    _chunk("缓", None),
    _chunk("存", None),
    _chunk("", {"input_tokens": 90, "output_tokens": 10, "total_tokens": 100}),
]


class TestSiliconFlowPattern:
    """每块都带累计 usage"""

    def test_raw_merge_is_inflated(self):
        """先证明问题存在：原样相加会得到 11+12+13=36，而真值是 13"""
        assert _merge(SILICONFLOW_STREAM).usage_metadata["total_tokens"] == 36

    def test_after_dedupe_keeps_last(self):
        out = _collect_async(dedupe_stream_usage(_fake_model(SILICONFLOW_STREAM)))
        assert _merge(out).usage_metadata["total_tokens"] == 13

    def test_content_untouched(self):
        """去重不能碰正文 —— 只动 usage"""
        out = _collect_async(dedupe_stream_usage(_fake_model(SILICONFLOW_STREAM)))
        assert _merge(out).content == "缓存击穿"

    def test_sync_stream_also_deduped(self):
        model = dedupe_stream_usage(_fake_model(SILICONFLOW_STREAM))
        assert _merge(list(model._stream(None))).usage_metadata["total_tokens"] == 13


class TestConformantPattern:
    """规范网关：只有最后一块带 usage —— 包装后必须完全等价"""

    def test_value_unchanged(self):
        out = _collect_async(dedupe_stream_usage(_fake_model(CONFORMANT_STREAM)))
        assert _merge(out).usage_metadata["total_tokens"] == 100

    def test_content_unchanged(self):
        out = _collect_async(dedupe_stream_usage(_fake_model(CONFORMANT_STREAM)))
        assert _merge(out).content == "缓存"


class TestEdgeCases:
    def test_no_usage_at_all(self):
        """整条流没有 usage：不能凭空造一个出来"""
        out = _collect_async(dedupe_stream_usage(_fake_model([_chunk("a"), _chunk("b")])))
        assert _merge(out).usage_metadata is None

    def test_idempotent(self):
        """重复包装会套娃 —— 第二次必须是空操作"""
        model = dedupe_stream_usage(_fake_model(SILICONFLOW_STREAM))
        wrapped = model._astream
        dedupe_stream_usage(model)
        assert model._astream is wrapped

    def test_empty_stream(self):
        out = _collect_async(dedupe_stream_usage(_fake_model([])))
        assert out == []
