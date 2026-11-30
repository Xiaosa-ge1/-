"""写作助手 SSE 分帧契约。

背景（2026-11-06 修）：原实现是 `yield f"data: {chunk.content}\n\n"`，模型输出里的
换行会原样落进 `data:` 字段。SSE 规范里一个 data 字段到换行为止，下一行不以
`data:` 开头会被当成未知字段丢弃、遇到空行还会提前结束事件 —— 表现是
**短句正常、一多段落就缺行**。改成 JSON 编码后换行被转义进同一行，才不会丢。
"""
import asyncio
import json

from app.core.background_init import init_manager
from app.services.note_service import NoteService, _sse_event


def _parse(frame: str) -> dict:
    assert frame.startswith("data: "), frame
    assert frame.endswith("\n\n"), frame
    return json.loads(frame[len("data: "):-2])


def test_sse_event_escapes_newlines_into_single_line():
    """正文里的换行必须被转义，帧里只能有结尾那两个换行符。"""
    frame = _sse_event({"delta": "第一行\n第二行\n\n第三行"})
    assert frame.count("\n") == 2
    assert _parse(frame)["delta"] == "第一行\n第二行\n\n第三行"


def test_assist_stream_yields_json_and_keeps_every_line(monkeypatch):
    """端到端：多段 Markdown 输出经过流式分帧后，拼回来必须一字不差。"""

    class FakeChunk:
        def __init__(self, content: str):
            self.content = content

    class FakeModel:
        async def astream(self, messages):
            for piece in ["### 标题\n", "- 第一项\n", "- 第二项\n", "\n结尾段落"]:
                yield FakeChunk(piece)

    monkeypatch.setattr(init_manager, "chat_model", FakeModel(), raising=False)

    # assist_stream 不依赖实例状态，绕过 __init__ 以免初始化 Chroma
    service = NoteService.__new__(NoteService)

    async def collect():
        return [frame async for frame in service.assist_stream("原文", "expand")]

    payloads = [_parse(frame) for frame in asyncio.run(collect())]

    text = "".join(p["delta"] for p in payloads if "delta" in p)
    assert text == "### 标题\n- 第一项\n- 第二项\n\n结尾段落"
    assert payloads[-1] == {"done": True}
