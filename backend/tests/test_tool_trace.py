"""工具轨迹留痕的提取逻辑测试（2026-11-12）。

存的是「这一轮调了哪些工具、传了什么、拿到什么」，全部塞进 `chat_messages.metadata_`。
体积必须可控：参数截 120 字、结果截 500 字、单轮最多 20 次。
"""
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent.agent import _TOOL_RESULT_LIMIT, extract_tool_calls


def test_提取工具名参数与结果():
    ai = AIMessage(
        content="",
        tool_calls=[{"name": "find_notes_tool", "args": {"keyword": "复习"}, "id": "c1"}],
    )
    tool = ToolMessage(content="找到 2 篇", tool_call_id="c1")

    calls = extract_tool_calls([HumanMessage(content="q"), ai, tool])

    assert calls == [{"name": "find_notes_tool", "args": {"keyword": "复习"}, "result": "找到 2 篇"}]


def test_没有工具调用返回空():
    assert extract_tool_calls([HumanMessage(content="你好"), AIMessage(content="你好")]) == []


def test_多轮调用按出现顺序排列():
    ai1 = AIMessage(content="", tool_calls=[{"name": "a", "args": {}, "id": "1"}])
    t1 = ToolMessage(content="r1", tool_call_id="1")
    ai2 = AIMessage(content="", tool_calls=[{"name": "b", "args": {}, "id": "2"}])
    t2 = ToolMessage(content="r2", tool_call_id="2")

    calls = extract_tool_calls([ai1, t1, ai2, t2])

    assert [c["name"] for c in calls] == ["a", "b"]
    assert calls[1]["result"] == "r2"


def test_结果超长被截断():
    ai = AIMessage(content="", tool_calls=[{"name": "get_document_detail_tool", "args": {}, "id": "c"}])
    tool = ToolMessage(content="x" * 2000, tool_call_id="c")

    result = extract_tool_calls([ai, tool])[0]["result"]

    assert result.startswith("x" * _TOOL_RESULT_LIMIT)
    assert "…(+1500)" in result
    assert len(result) < 2000


def test_参数超长被截断():
    """create_note 的 content 可能是整篇笔记，不能原样存。"""
    ai = AIMessage(
        content="",
        tool_calls=[{"name": "create_note_tool", "args": {"title": "t", "content": "y" * 5000}, "id": "c"}],
    )
    calls = extract_tool_calls([ai, ToolMessage(content="ok", tool_call_id="c")])

    stored = calls[0]["args"]["content"]
    assert len(stored) < 200
    assert "…(+4880)" in stored


def test_单轮超过上限只留最近若干条():
    msgs = []
    for i in range(30):
        msgs.append(AIMessage(content="", tool_calls=[{"name": f"t{i}", "args": {}, "id": str(i)}]))
        msgs.append(ToolMessage(content="ok", tool_call_id=str(i)))

    calls = extract_tool_calls(msgs)

    assert len(calls) == 20
    assert calls[-1]["name"] == "t29"


def test_只有调用没有结果也不报错():
    """同一轮里工具还在执行时落库（异常中断）也不能崩。"""
    ai = AIMessage(content="", tool_calls=[{"name": "x", "args": {"a": 1}, "id": "c"}])

    calls = extract_tool_calls([ai])

    assert calls == [{"name": "x", "args": {"a": 1}}]


def test_嵌套参数被压平到三层():
    ai = AIMessage(
        content="",
        tool_calls=[{"name": "x", "args": {"a": {"b": {"c": {"d": "深"}}}}, "id": "c"}],
    )

    calls = extract_tool_calls([ai, ToolMessage(content="ok", tool_call_id="c")])

    assert calls[0]["args"]["a"]["b"]["c"] == {"d": "…"}
