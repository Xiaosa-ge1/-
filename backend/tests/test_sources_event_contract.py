"""
**来源事件契约**的测试（SSE `sources` 事件）

🔴 **为什么锁 snippet**（2026-10-21）：
前端要把「同一篇知识库文档的多个块」合并成一张卡片 + 章节列表，
靠的就是 snippet 开头的章节标题（`## 8. 实践建议`）。

snippet 在 `parse_sources_from_text` 里**一直**被解析出来了，
但它能不能一路传到 SSE 事件、传到前端，取决于中间任何一环没把它丢掉。
⇒ 这类「数据早就有了，只是某处没转发」的隐患，
**光靠读代码看不出来**（每次都读得对，但重构一次就可能丢），
只能靠测试锁住。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import ToolMessage

from app.rag.knowledge_search import build_sources_event, extract_sources_from_messages

# 一段真实的工具返回文本（知识库块，snippet 开头是章节标题）
KB_TEXT = (
    "[1] 知识库《HTTP 缓存机制详解：Cache-Control 与 ETag.md》 (source_id: kb:c_abc_0)\n"
    "## 8. 实践建议\n"
    "- 带指纹的静态资源：Cache-Control: public, max-age=31536000\n"
    "\n"
    "[2] 笔记《某篇笔记》 (source_id: note:n_1)\n"
    "今天读了点东西，记一笔。"
)


def _messages():
    return [ToolMessage(content=KB_TEXT, name="search_knowledge_tool", tool_call_id="t1")]


def test_来源事件必须带snippet():
    """
    🔴 前端靠 snippet 显示章节 —— 丢了它，前端的聚合就退化成
    「只有标题的合并」，用户点开不知道是哪几段。
    """
    event = build_sources_event(_messages(), "s1")
    assert event is not None
    items = event["items"]
    assert len(items) == 2
    for item in items:
        assert "snippet" in item, f"来源条目缺 snippet：{item}"
        assert item["snippet"], f"snippet 为空：{item}"


def test_知识库来源的snippet含章节标题():
    """章节信息就在 snippet 开头 —— 前端据此区分同一篇文档的不同块。"""
    event = build_sources_event(_messages(), "s1")
    kb = next(i for i in event["items"] if i["source_type"] == "knowledge_base")
    assert "实践建议" in kb["snippet"]
    assert kb["snippet"].lstrip().startswith("#")


def test_同文档不同块的title相同():
    """
    🔴 这是前端聚合的前提：
    同一篇文档的多个块，title 必然相同（都是文件名）。

    若哪天改成「title 带章节名」，前端按 title 聚合就会失效 ⇒
    这条测试提醒：改 title 语义时要同步改前端。
    """
    items = [
        {"source_id": "kb:c_1_0", "source_type": "knowledge_base", "title": "手册.md", "snippet": "## 1. A"},
        {"source_id": "kb:c_1_1", "source_type": "knowledge_base", "title": "手册.md", "snippet": "## 2. B"},
    ]
    from app.rag.knowledge_search import format_for_model

    parsed = extract_sources_from_messages(
        [ToolMessage(content=format_for_model(items), name="search_knowledge_tool", tool_call_id="t1")]
    )
    assert len(parsed) == 2
    assert parsed[0]["title"] == parsed[1]["title"]
    assert parsed[0]["source_id"] != parsed[1]["source_id"], "source_id 是块级的，应不同"


def test_无来源时返回None():
    assert build_sources_event([], "s1") is None
    assert build_sources_event([ToolMessage(content="", name="x", tool_call_id="t")], "s1") is None


def test_前端类型声明了snippet():
    """
    🔴 后端一直在传 snippet，但前端 `SourceItem` 类型曾长期没声明它
    ⇒ TypeScript 层面「这个字段不存在」，前端想用也用不了。

    这条测试锁住前端类型定义 ⇒ 字段被悄悄删掉时会立刻发现。
    """
    ts = (
        Path(__file__).resolve().parents[1].parent / "front" / "src" / "types" / "api.ts"
    ).read_text(encoding="utf-8")
    assert "snippet" in ts, "前端 SourceItem 类型必须声明 snippet"


def test_前端有聚合逻辑():
    """前端必须有按文档聚合的实现，否则重复卡片问题没解决。"""
    utils = (
        Path(__file__).resolve().parents[1].parent / "front" / "src" / "utils" / "sources.ts"
    )
    assert utils.exists(), "缺少 front/src/utils/sources.ts（来源聚合逻辑）"
    content = utils.read_text(encoding="utf-8")
    assert "groupSources" in content
    assert "extractSection" in content
