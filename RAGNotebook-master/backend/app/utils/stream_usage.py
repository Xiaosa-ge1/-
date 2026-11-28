"""把流式响应里的 usage 收敛成「只有最后一份」。

## 为什么需要

部分 OpenAI 兼容网关（实测：SiliconFlow）**每个 SSE chunk 都带 usage**，
且值是「截至当前的累计量」。而 LangChain 的 `AIMessageChunk.__add__` 会把收到的
usage 逐块相加，于是 n 个 chunk 被算成 `1+2+...+n` —— **平方级膨胀**。

同一句话（54 字输出）实测：

| 方式 | input | output | total |
|---|---|---|---|
| 非流式（真值） | 37 | 75 | 112 |
| 流式原样 | 4255 | 6585 | **10840（97 倍）** |
| 流式 + 本模块 | **37** | 62 | 99 |

对照阿里云 maas：18 个 chunk 里只有最后一块带 usage、`choices` 为空数组
—— 完全符合 OpenAI 规范，所以那边从来没出过问题。

## 做法

每个 chunk 的 usage 摘下来暂存、把该 chunk 的 usage 清空；出了循环再补一个
只带 usage 的空 chunk。这样 LangChain 相加时只加到最后那一份 —— 也就是真值。

**对规范网关等价于原行为**：它本来就只有一份 usage，摘下来再补回去而已
（会多 yield 一个空 chunk，合并时无副作用）。

## 为什么不用「按字符数估算上界」

试过，被测试抓出致命问题：固定开销（system prompt + 19 个工具 schema，实测 7613 token）
**每次调用都要付一遍**，而估算公式只算一次 ⇒ 多轮对话的累计值会被钳在同一个数上，
预算再也触发不了：

| 调用次数 | 真实上报 | 估算钳制后 |
|---|---|---|
| 1 | 7,616 | 7,616 |
| 3 | 22,848 | **15,500 封顶** |
| 8 | 60,928 | **15,500，永远到不了 6 万** |

而且系数会随提示词和工具集变化失准。这里直接取真值，**没有任何系数**。
"""

from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk

#: 包装标记，防止同一实例被重复套娃
_MARK = "_rn_usage_deduped"


def _split_usage(chunk: ChatGenerationChunk):
    """返回 (清空 usage 的 chunk, 被摘下的 usage 或 None)。"""
    usage = getattr(chunk.message, "usage_metadata", None)
    if not usage:
        return chunk, None
    clean = ChatGenerationChunk(
        message=chunk.message.model_copy(update={"usage_metadata": None}),
        generation_info=chunk.generation_info,
    )
    return clean, usage


def _usage_only(usage) -> ChatGenerationChunk:
    """补在末尾的那一块：只带 usage，没有内容（与 OpenAI 规范同形）。"""
    return ChatGenerationChunk(message=AIMessageChunk(content="", usage_metadata=usage))


def dedupe_stream_usage(model):
    """让 `model` 的流式调用只保留最后一份 usage。原地包装并返回同一实例。

    只包 `_astream` / `_stream`，不碰 `_agenerate` —— 非流式本来就只有一份 usage。

    🔴 为什么包在私有方法上：`AIMessageChunk.__add__ → add_usage()` 是逐块相加，
    合并完成后「第几块」的信息就丢了，在 `AIMessage` 层面无法还原。
    包在流出口是唯一不需要重写内部实现、也不需要估算系数的位置。
    """
    if getattr(model, _MARK, False):
        return model

    # 用 getattr 而非直接取：测试替身（SimpleChatModel 系）可能根本没有流式出口，
    # 那种情况下没有 usage 可去重，跳过即可 —— 不能因此让构造失败。
    original_astream = getattr(model, "_astream", None)
    if original_astream is not None:

        async def _astream(*args, **kwargs):
            last = None
            async for chunk in original_astream(*args, **kwargs):
                chunk, usage = _split_usage(chunk)
                if usage:
                    last = usage
                yield chunk
            if last:
                yield _usage_only(last)

        model._astream = _astream

    original_stream = getattr(model, "_stream", None)
    if original_stream is not None:

        def _stream(*args, **kwargs):
            last = None
            for chunk in original_stream(*args, **kwargs):
                chunk, usage = _split_usage(chunk)
                if usage:
                    last = usage
                yield chunk
            if last:
                yield _usage_only(last)

        model._stream = _stream

    setattr(model, _MARK, True)
    return model
