import asyncio

from app.agent.agent_tools import (
    get_document_detail_tool,
    search_knowledge_tool,
    set_current_user_id,
)
from app.rag.knowledge_search import parse_sources_from_text

_FAKE_ITEMS = [
    {"source_id": "note:n1", "source_type": "note", "title": "MySQL 索引", "snippet": "索引失效", "score": 1.0},
    {"source_id": "kb:c1", "source_type": "knowledge_base", "title": "redis.pdf", "snippet": "缓存淘汰", "score": 0.8},
]


def _patch_search(monkeypatch, items=None):
    async def fake_search(user_id, query, top_k=5):
        return list(_FAKE_ITEMS if items is None else items)

    monkeypatch.setattr("app.agent.agent_tools.search_unified", fake_search)


async def _invoke(query: str):
    return await search_knowledge_tool.ainvoke({"query": query})


def test_tool_returns_numbered_text(monkeypatch):
    """工具返回必须带 [n] 编号，模型才能引用"""
    _patch_search(monkeypatch)
    set_current_user_id("u1")
    result = asyncio.run(_invoke("索引"))
    assert "[1]" in result
    assert "[2]" in result


def test_tool_output_is_parseable_for_citation(monkeypatch):
    """工具返回必须能被解析出来源，否则后端无法把回答里的 [1] 反查成 source_id"""
    _patch_search(monkeypatch)
    set_current_user_id("u1")
    result = asyncio.run(_invoke("索引"))
    parsed = parse_sources_from_text(result)
    assert [item["source_id"] for item in parsed] == ["note:n1", "kb:c1"]
    assert parsed[0]["title"] == "MySQL 索引"


def test_tool_reports_no_result(monkeypatch):
    """检索无果必须如实返回未找到，不能返回空串让模型自由发挥"""
    _patch_search(monkeypatch, items=[])
    set_current_user_id("u1")
    result = asyncio.run(_invoke("不存在的东西"))
    assert "未找到" in result


def test_tool_requires_user_identity(monkeypatch):
    """缺少用户身份必须拒绝，多租户隔离不能让检索跨用户"""
    _patch_search(monkeypatch)
    set_current_user_id(None)
    result = asyncio.run(_invoke("索引"))
    assert "用户身份" in result


async def _invoke_detail(source_id: str):
    return await get_document_detail_tool.ainvoke({"source_id": source_id})


def test_detail_tool_returns_content(monkeypatch):
    """二级检索必须能取回资料全文，供模型在片段不足时深挖"""

    async def fake_detail(source_id, user_id):
        return "索引失效的完整说明"

    monkeypatch.setattr("app.agent.agent_tools.get_document_detail", fake_detail)
    set_current_user_id("u1")
    result = asyncio.run(_invoke_detail("note:n1"))
    assert "索引失效的完整说明" in result


def test_detail_tool_keeps_title_with_book_marks(monkeypatch):
    """标题自带书名号时，来源行必须保留完整标题

    2026-11-17 实测：`_DETAIL_TITLE_RE` 用 `[^》]+` 会在标题内第一个「》」处停下，
    把《读《非暴力沟通》：把指责翻译成需求》截成「读《非暴力沟通」，
    于是详情工具吐出一行畸形来源行 —— 前端卡片显示错标题，
    评测里 `parse_sources_from_text` 解析出的标题对不上金标，
    把已经命中的召回判成未命中（q_013/q_034/q_041 三条）。
    """

    async def fake_detail(source_id, user_id):
        return "笔记《读《非暴力沟通》：把指责翻译成需求》\n\n正文从略"

    monkeypatch.setattr("app.agent.agent_tools.get_document_detail", fake_detail)
    set_current_user_id("u1")
    result = asyncio.run(_invoke_detail("note:n1"))

    parsed = parse_sources_from_text(result)
    assert parsed, "详情工具必须给出可解析的来源行，否则前端没有对应卡片"
    assert parsed[0]["title"] == "读《非暴力沟通》：把指责翻译成需求"


def test_detail_tool_rejects_invalid_source_id():
    """非法 source_id 必须给出明确错误，不能让模型拿到空值乱猜"""
    set_current_user_id("u1")
    result = asyncio.run(_invoke_detail("nocolon"))
    assert "无效" in result


def test_detail_tool_reports_missing_document(monkeypatch):
    """资料已删除时必须如实告知，不能假装取到内容"""

    async def fake_detail(source_id, user_id):
        return None

    monkeypatch.setattr("app.agent.agent_tools.get_document_detail", fake_detail)
    set_current_user_id("u1")
    result = asyncio.run(_invoke_detail("note:gone"))
    assert "未找到" in result


# ---------- 引用编号唯一（2026-11-06） ----------

def _turn_config() -> dict:
    """模拟 agent.py 每次请求新建的运行配置"""
    return {"configurable": {"source_index": {}}}


def test_search_numbers_never_restart_within_a_turn(monkeypatch):
    """一轮内连续检索两次，第二批不能从 [1] 重新起号。

    历史上两批都从 [1] 起，回答里的 `[2]` 同时指两篇不同资料；
    引用裁判会把「内容确实在某条来源里、但编号指向别处」判成不支持
    （29 条不支撑引用里有 9 条属于这一类）。
    """
    set_current_user_id("u1")
    cfg = _turn_config()

    _patch_search(monkeypatch, items=[_FAKE_ITEMS[0]])
    first = asyncio.run(search_knowledge_tool.ainvoke({"query": "索引"}, config=cfg))

    second_item = {
        "source_id": "note:n2", "source_type": "note",
        "title": "Redis 淘汰", "snippet": "LRU", "score": 1.0,
    }
    _patch_search(monkeypatch, items=[second_item])
    second = asyncio.run(search_knowledge_tool.ainvoke({"query": "缓存"}, config=cfg))

    assert parse_sources_from_text(first)[0]["index"] == 1
    assert parse_sources_from_text(second)[0]["index"] == 2


def test_same_source_reuses_its_index(monkeypatch):
    """同一篇资料第二次被检索到，必须仍是首次的编号 —— 否则卡片对不上"""
    set_current_user_id("u1")
    cfg = _turn_config()

    _patch_search(monkeypatch, items=[_FAKE_ITEMS[0]])
    asyncio.run(search_knowledge_tool.ainvoke({"query": "索引"}, config=cfg))
    asyncio.run(search_knowledge_tool.ainvoke({"query": "索引失效"}, config=cfg))

    # 编号表按 source_id 幂等：两次检索同一篇只占一个号
    assert cfg["configurable"]["source_index"] == {"note:n1": 1}


def test_detail_without_search_still_gets_citable_line(monkeypatch):
    """没检索、直接读全文时，全文也要带可解析的来源行。

    这是「A 类不支持引用」的根因：模型摘录了详情全文，但全文不带 source_id，
    `extract_sources_from_messages` 整条丢弃，回答里的编号前端找不到卡片。
    """

    async def fake_detail(source_id, user_id):
        return "笔记《MySQL 索引》\n\n索引失效的完整说明"

    monkeypatch.setattr("app.agent.agent_tools.get_document_detail", fake_detail)
    set_current_user_id("u1")
    cfg = _turn_config()

    result = asyncio.run(
        get_document_detail_tool.ainvoke({"source_id": "note:n1"}, config=cfg)
    )
    parsed = parse_sources_from_text(result)

    assert "索引失效的完整说明" in result
    assert len(parsed) == 1
    assert parsed[0]["source_id"] == "note:n1"
    assert parsed[0]["title"] == "MySQL 索引"
    # 来源行放在末尾 → snippet 为空，整篇全文不会挤进卡片的片段预览
    assert parsed[0]["snippet"] == ""


def test_detail_line_takes_next_number_after_search(monkeypatch):
    """先检索占了 [1][2]，再读全文应拿 [3]，不能抢既有编号"""

    async def fake_detail(source_id, user_id):
        return "笔记《MySQL 索引》\n\n全文"

    monkeypatch.setattr("app.agent.agent_tools.get_document_detail", fake_detail)
    set_current_user_id("u1")
    cfg = _turn_config()

    _patch_search(monkeypatch)  # note:n1 + kb:c1 → [1] [2]
    asyncio.run(search_knowledge_tool.ainvoke({"query": "索引"}, config=cfg))

    result = asyncio.run(
        get_document_detail_tool.ainvoke({"source_id": "note:n3"}, config=cfg)
    )
    assert parse_sources_from_text(result)[0]["index"] == 3
    # note:n1 的编号没被顶掉
    assert cfg["configurable"]["source_index"]["note:n1"] == 1
