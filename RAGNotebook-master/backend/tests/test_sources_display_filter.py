"""`sources` SSE 事件的**展示过滤**（2026-11-17）。

背景：账本与展示必须分开。

- 账本 `extract_sources_from_messages` = 本轮所有工具返回过的来源，评测的召回、
  引用支持率都靠它 —— **不能过滤**；
- 展示 = `build_sources_event` 的 items，只留回答里标过编号的。

为什么必须筛（实测）：同一句话问两次，一次挂 1 张卡、一次挂 7 张。差别只是模型
先用宽关键词「灰度」查了一遍（6 条无关笔记进账本），再用「AB实验」查到目标。
回答只引用了 `[1]`，另外 6 张纯噪声。

这里锁四件事：
1. 只显示被引用的编号；
2. 引用多个就显示多个；
3. 回答没标编号 → 退回全量（纯总结/拒答不能变空白）；
4. 标了越界编号 → 也退回全量（模型标错号时不能把卡片清空）。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import AIMessage, ToolMessage

from app.rag.knowledge_search import build_sources_event, extract_sources_from_messages

# 三条笔记来源，模拟「宽关键词查出一堆、只用其中一条」
TOOL_TEXT = (
    "[1] 笔记《2024-05-12 拾贝笔记：AB实验设计与灰度发布记录》 (source_id: note:n1)\n"
    "\n"
    "[2] 笔记《数据埋点与转化漏斗分析》 (source_id: note:n2)\n"
    "\n"
    "[3] 笔记《线上故障复盘与性能瓶颈》 (source_id: note:n3)"
)


def _messages(answer: str) -> list:
    return [
        ToolMessage(content=TOOL_TEXT, name="find_notes_tool", tool_call_id="t1"),
        AIMessage(content=answer),
    ]


def _titles(messages: list) -> list[str]:
    event = build_sources_event(messages, "s1")
    assert event is not None
    return [item["title"] for item in event["items"]]


def test_只显示被引用的那一条():
    titles = _titles(_messages("就这一篇：AB实验设计与灰度发布记录[1]。"))

    assert titles == ["2024-05-12 拾贝笔记：AB实验设计与灰度发布记录"]


def test_引用多个就显示多个():
    titles = _titles(_messages("实验设计看[1]，埋点看[2]。"))

    assert titles == [
        "2024-05-12 拾贝笔记：AB实验设计与灰度发布记录",
        "数据埋点与转化漏斗分析",
    ]


def test_回答没标编号时退回全量():
    """纯总结类回答不标编号 —— 不能因此一张卡片都不给"""
    titles = _titles(_messages("这篇主要讲了实验设计、分流方式和埋点方案。"))

    assert len(titles) == 3


def test_标了越界编号时不清空卡片():
    """模型标错号（页面只有 3 条却写了 [9]）—— 宁可多显示，也不要空白"""
    titles = _titles(_messages("结论见[9]。"))

    assert len(titles) == 3


def test_账本不受展示过滤影响():
    """评测要看「检索到了什么」，不能被回答里的引用反向裁剪"""
    sources = extract_sources_from_messages(_messages("只看[1]。"))

    assert [item["source_id"] for item in sources] == ["note:n1", "note:n2", "note:n3"]


def test_末条AI消息只带工具调用时向前找正文():
    """最后一条 AI 消息可能是空正文的中间步，取正文要跳过它"""
    messages = [
        ToolMessage(content=TOOL_TEXT, name="find_notes_tool", tool_call_id="t1"),
        AIMessage(content="", tool_calls=[{"name": "find_notes_tool", "args": {}, "id": "c1"}]),
        AIMessage(content="只需要这篇[2]。"),
    ]

    assert _titles(messages) == ["数据埋点与转化漏斗分析"]
