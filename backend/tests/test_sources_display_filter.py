"""`sources` SSE 事件的**展示收敛**（2026-11-17 立 · 2026-11-29 改收敛依据）。

背景：账本与展示必须分开。

- 账本 `extract_sources_from_messages` = 本轮所有工具返回过的来源，评测的召回、
  引用支持率都靠它 —— **不能过滤**；
- 展示 = `build_sources_event` 的 items，按**文档**收敛到最多 10 篇。

🔴 **2026-11-29 改了什么**：收敛依据从「回答里标了哪个编号」改成「检索结果本身」。

原实现只留被引用的编号，但有个退回分支：回答没标编号就退回全量。实测一轮对话
能刷出十几个卡片（模型检索 3-8 次、每次 5 条），其中大半根本没进最终 top_k ——
用户看到的「来源」比实际采纳的多。

现在：按 `source_type::title` 聚合，最多 10 篇；被引用的文档整组排最前，
但**不再决定展示哪些**。模型忘标时也不会退化成一屏噪声。

这里锁五件事：
1. 被引用的文档排最前；
2. 回答没标编号 → 按检索顺序展示（不再"退回全量"的概念）；
3. 标了越界编号 → 不影响展示；
4. 超过 10 篇 → 只出前 10 篇；
5. 同篇多个块**都保留**（前端据此合并成一张卡 + 章节列表）。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import AIMessage, ToolMessage

from app.rag.knowledge_search import (
    SOURCE_DISPLAY_DOC_LIMIT,
    build_sources_event,
    extract_sources_from_messages,
)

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


def test_被引用的文档排在最前():
    """引用只改顺序，不再把没引用的删掉"""
    titles = _titles(_messages("结论见[3]。"))

    assert titles[0] == "线上故障复盘与性能瓶颈"
    assert len(titles) == 3, "其余文档仍要展示，只是排在后面"


def test_引用多个时按引用顺序前置():
    titles = _titles(_messages("实验设计看[2]，埋点看[1]。"))

    assert set(titles[:2]) == {
        "2024-05-12 拾贝笔记：AB实验设计与灰度发布记录",
        "数据埋点与转化漏斗分析",
    }
    assert len(titles) == 3


def test_回答没标编号时按检索顺序展示():
    """纯总结类回答不标编号 —— 三条照常展示，按检索顺序"""
    titles = _titles(_messages("这篇主要讲了实验设计、分流方式和埋点方案。"))

    assert titles == [
        "2024-05-12 拾贝笔记：AB实验设计与灰度发布记录",
        "数据埋点与转化漏斗分析",
        "线上故障复盘与性能瓶颈",
    ]


def test_标了越界编号时不影响展示():
    """模型标错号（页面只有 3 条却写了 [9]）—— 展示不受影响"""
    titles = _titles(_messages("结论见[9]。"))

    assert len(titles) == 3


def test_最多展示十篇文档():
    """检索次数多时账本会累到十几篇，展示必须封顶"""
    limit = SOURCE_DISPLAY_DOC_LIMIT
    total = limit + 3
    text = "\n\n".join(
        f"[{i}] 笔记《文档{i}》 (source_id: note:n{i})" for i in range(1, total + 1)
    )
    messages = [
        ToolMessage(content=text, name="find_notes_tool", tool_call_id="t1"),
        AIMessage(content="随便说说。"),
    ]

    titles = _titles(messages)

    assert len(titles) == limit
    assert titles[0] == "文档1", "没引用时按检索顺序取前 N 篇"


def test_同篇的多个块都保留():
    """同篇多块要一起返回 —— 前端靠它们显示章节列表，提前压成一条会丢章节"""
    text = (
        "[1] 笔记《同一篇》 (source_id: note:a1)\n"
        "\n"
        "[2] 笔记《同一篇》 (source_id: note:a2)\n"
        "\n"
        "[3] 笔记《另一篇》 (source_id: note:b1)"
    )
    messages = [
        ToolMessage(content=text, name="find_notes_tool", tool_call_id="t1"),
        AIMessage(content="没标编号。"),
    ]

    event = build_sources_event(messages, "s1")
    assert event is not None
    ids = [item["source_id"] for item in event["items"]]

    assert ids == ["note:a1", "note:a2", "note:b1"]
    assert len({item["title"] for item in event["items"]}) == 2, "只算两篇文档"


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

    titles = _titles(messages)

    assert titles[0] == "数据埋点与转化漏斗分析", "被引用的排最前"
    assert len(titles) == 3
