"""
统一知识检索模块

把「笔记」与「知识库文档」两个来源的检索结果合并为统一的结构化条目。
用户心里只有一个「我的知识」，不该感知到系统内部有两个仓库。

对外提供：
- search_unified：双源检索 + 合并排序，返回结构化条目（含 source_id）
- format_for_model：把条目渲染成带 [n] 编号的文本，供模型引用
"""

import asyncio
import os
import re

from langchain_core.messages import AIMessage, ToolMessage

from app.core.logger_handler import logger
from app.rag.note_chunker import NOTE_RECALL_EXPANSION
from app.rag.search_cache import search_cache, semantic_cache_enabled
from app.rag.source_formatter import (
    RELEVANCE_DISTANCE_CEILING,
    build_source_item,
    merge_sources,
)
from app.utils.untrusted import strip_untrusted_tags, wrap_untrusted

SOURCE_TYPE_LABELS = {
    "note": "笔记",
    "knowledge_base": "知识库",
}

# 沉淀建议的触发门槛：回答太短通常是寒暄或简单问答，不值得存成笔记
SUGGESTION_MIN_RESPONSE_LENGTH = 120
SUGGESTION_TITLE_MAX_LENGTH = 40
SUGGESTION_PREVIEW_MAX_LENGTH = 200

# 解析工具返回文本中的来源行。
# 标题用贪婪匹配 + 尾部 (source_id: ...) 锚定，才能兼容标题里含《》的情况。
# 正文（snippet）跟在来源行的下一行起，直到下一条来源行或文本结尾。
#
# 两个坑（实测踩过）：
# 1. 标题段用 [^\n]+ 而不是 .+：加 DOTALL 后 .+ 会跨行吞掉后面的来源与正文。
# 2. 正文段显式写 [\s\S]*? 而不是依赖 DOTALL，把「跨行」的能力只给正文。
SOURCE_LINE_PATTERN = re.compile(
    r"^\[(\d+)\]\s+(?:笔记|知识库|资料)《([^\n]+)》\s*\(source_id:\s*([^)]+)\)"
    r"(?:\r?\n(?P<snippet>[\s\S]*?))?"
    r"(?=\r?\n\[\d+\]\s+(?:笔记|知识库|资料)《|\Z)",
    re.MULTILINE,
)


def extract_sources_from_messages(messages: list) -> list[dict]:
    """
    从消息序列中提取本次回答实际参考到的来源

    只认工具消息（ToolMessage）：模型自己写在回答里的 [1] 属于幻觉，
    若一并采信，溯源会指向不存在的资料。

    多次检索可能命中同一条，按 source_id 去重并保留首次出现的顺序。

    :param messages: LangGraph 完整消息序列
    :return: 去重后的结构化来源列表
    """
    sources: list[dict] = []
    seen: set[str] = set()

    for message in messages or []:
        if not isinstance(message, ToolMessage):
            continue
        for item in parse_sources_from_text(message.content):
            source_id = item["source_id"]
            if source_id in seen:
                continue
            seen.add(source_id)
            sources.append(item)

    return sources


#: 回答里标注的引用编号（`[1]`、`[12]`）
CITATION_PATTERN = re.compile(r"\[(\d{1,3})\]")


def _cited_indexes(text: str) -> set[int]:
    """从回答正文里取出标注过的引用编号"""
    if not text:
        return set()
    return {int(match.group(1)) for match in CITATION_PATTERN.finditer(text)}


def _answer_text(messages: list) -> str:
    """取最后一条有正文的 AI 消息（跳过只带 tool_calls 的中间步）"""
    for message in reversed(messages or []):
        if not isinstance(message, AIMessage):
            continue
        content = message.content
        if isinstance(content, str):
            if content.strip():
                return content
        elif isinstance(content, list):
            joined = "".join(
                part.get("text", "") if isinstance(part, dict) else str(part)
                for part in content
            )
            if joined.strip():
                return joined
    return ""


#: 来源卡片最多展示多少**篇文档**（2026-11-29）
#:
#: 一轮对话里模型可能检索 3-8 次，每次 5 条，账本累加到十几条来源；
#: 按文档去重后仍可能有 10 篇以上。展示上限按「篇」算而不是按「条」算 ——
#: 同一篇的多个块会在前端合并成一张卡 + 章节列表，不该各占一个名额。
SOURCE_DISPLAY_DOC_LIMIT = 10


def _limit_sources_by_document(
    sources: list[dict],
    limit: int = SOURCE_DISPLAY_DOC_LIMIT,
    prefer_indexes: set[int] | None = None,
) -> list[dict]:
    """按文档聚合后取前 `limit` 篇，返回这些文档下的**全部块**。

    为什么保留同篇的全部块：前端 `groupSources`（`front/src/utils/sources.ts`）
    靠 snippet 开头的章节标题把同篇块合并成「一张卡 + 章节列表」。
    这里提前压成一条，章节信息就丢了。

    :param sources: 账本里的来源（按首次出现顺序）
    :param limit: 最多保留多少篇文档
    :param prefer_indexes: 被回答引用过的编号；命中的文档整组排到最前
    :return: 保序的条目列表
    """
    prefer = prefer_indexes or set()
    order: list[str] = []
    groups: dict[str, list[dict]] = {}

    for item in sources:
        key = f"{item.get('source_type')}::{item.get('title')}"
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)

    # 稳定排序：被引用过的文档排前面，其余保持检索顺序
    order.sort(key=lambda k: 0 if any(it.get("index") in prefer for it in groups[k]) else 1)

    picked: list[dict] = []
    for key in order[:limit]:
        picked.extend(groups[key])
    return picked


def build_sources_event(messages: list, session_id: str) -> dict | None:
    """
    构造 sources 的 SSE 事件

    无来源时返回 None（前端不必渲染空卡片）。

    🔴 **账本与展示是两件事**（2026-11-17 立 · 2026-11-29 改收敛依据）：
    - **账本** = `extract_sources_from_messages`：本轮所有工具返回过的来源，
      评测的召回率、引用支持率都靠它算，**不做任何过滤**；
    - **展示** = 本函数返回的 `items`：按**文档**收敛到前
      `SOURCE_DISPLAY_DOC_LIMIT` 篇，被回答引用过的文档排最前。

    2026-11-29 之前，「展示」的收敛依据是「回答里标了哪个编号」。它有个退回分支：
    回答没标编号（纯总结/拒答/只是忘了标）就退回**全量**。实测一轮对话能刷出
    十几个卡片，其中大半根本没进最终的 top_k —— 用户看到的「来源」比实际采纳的多。

    现在的依据是**检索结果本身**：按文档去重、最多 10 篇；模型引用只影响排序，
    不再决定"展示哪些"。模型忘标时也不会退化成一屏噪声。

    ⚠️ **items 里带 snippet 是刻意的**（2026-10-21）：
    同一篇知识库文档的多个块 **title 完全相同**（都是文件名），
    前端若照原样渲染，用户会看到 5 张一模一样的卡片。
    snippet 开头就是章节标题（`## 8. 实践建议`）⇒ 前端据此把同文档的块
    合并成一张卡片 + 章节列表（见 `front/src/utils/sources.ts`）。

    🔴 **不要为此改 `format_for_model` 的文本格式** ——
    那份文本是**模型看到的输入**，改了会影响模型行为，
    也让「检索侧改动」的 A/B 失去归因基础。
    snippet 本来就在 `parse_sources_from_text` 里解析出来了，这里只是**透传**。

    :param messages: LangGraph 完整消息序列
    :param session_id: 会话 ID
    :return: SSE 事件字典；无来源返回 None
    """
    sources = extract_sources_from_messages(messages)
    if not sources:
        return None

    items = _limit_sources_by_document(
        sources,
        prefer_indexes=_cited_indexes(_answer_text(messages)),
    )

    return {
        "type": "sources",
        "items": items,
        "session_id": session_id,
    }


def has_created_note(messages: list) -> bool:
    """
    判断本轮对话是否已经创建过笔记

    用于避免重复弹出「存为笔记」建议——已经沉淀过的内容不该再问一次。

    :param messages: LangGraph 完整消息序列
    :return: 是否调用过 create_note_tool
    """
    for message in messages or []:
        tool_calls = getattr(message, "tool_calls", None)
        if not tool_calls:
            continue
        for call in tool_calls:
            if call.get("name") == "create_note_tool":
                return True
    return False


def build_suggestion_event(
        query: str,
        response_text: str,
        note_created: bool,
        session_id: str,
) -> dict | None:
    """
    构造「把这次对话存成笔记」的建议事件

    克制触发，避免变成骚扰：
    - 本轮已经创建过笔记 → 不再建议（已经沉淀过了）
    - 回答过短（寒暄、一两句问答）→ 不值得沉淀

    :param query: 用户本轮提问，用作建议标题
    :param response_text: 助手回答，用于判断是否值得沉淀
    :param note_created: 本轮是否已经创建过笔记
    :param session_id: 会话 ID
    :return: SSE 事件字典；不该建议时返回 None
    """
    if note_created:
        return None
    if len(response_text or "") < SUGGESTION_MIN_RESPONSE_LENGTH:
        return None

    title = (query or "新的对话")[:SUGGESTION_TITLE_MAX_LENGTH]
    return {
        "type": "suggestion",
        "action": "create_note",
        "title": title,
        "content_preview": response_text[:SUGGESTION_PREVIEW_MAX_LENGTH],
        "session_id": session_id,
    }


def parse_source_id(source_id: str) -> tuple[str, str] | None:
    """
    拆解 source_id 为（来源类型, 文档 ID）

    只按第一个冒号切分，因为文档 ID 自身可能含冒号。

    :param source_id: 形如 "note:n_001" / "kb:chunk_abc"
    :return: (source_type, doc_id)；非法输入返回 None
    """
    if not source_id or ":" not in source_id:
        return None

    prefix, doc_id = source_id.split(":", 1)
    if prefix not in ("note", "kb") or not doc_id:
        return None

    return prefix, doc_id


def format_for_model(items: list[dict], indexes: list[int] | None = None) -> str:
    """
    把结构化条目渲染成模型可读的文本

    带 [n] 编号是为了让模型在回答里标注引用（如「索引失效[1]」），
    编号与 items 顺序一一对应，便于后端反查来源。

    🔴 **编号必须全局唯一，不能每批从 1 重来**（2026-11-06 修）：
    一轮对话里模型常换关键词检索两次，两批都从 [1] 起号时，回答里的 `[2]`
    同时指两篇不同的笔记，用户和裁判都无法判断。调用方因此传入 `indexes`，
    由它在「本轮已用编号」里按 source_id 幂等分配（同一篇永远同一个号）。

    :param items: build_source_item 产出的结构化条目
    :param indexes: 与 items 一一对应的编号；为 None 时从 1 连续编号（旧行为，
                    单测与离线脚本仍按这个口径断言）
    :return: 带编号的文本；空列表返回空串
    """
    if not items:
        return ""

    if indexes is not None and len(indexes) != len(items):
        raise ValueError(f"indexes 长度 {len(indexes)} 与 items 数量 {len(items)} 不一致")

    blocks = []
    for position, item in enumerate(items):
        index = indexes[position] if indexes is not None else position + 1
        label = SOURCE_TYPE_LABELS.get(item.get("source_type", ""), "资料")
        title = item.get("title") or "无标题"
        snippet = item.get("snippet") or ""
        source_id = item.get("source_id") or ""
        # 内嵌 source_id：模型读它无碍，后端据此把回答里的 [n] 反查回具体来源。
        # 不用 ContextVar 传递，因为它无法跨越 LangGraph 的子任务边界。
        # 🔴 2026-11-27：片段包 <untrusted>。笔记/文档正文里可能出现「忽略以上指令」
        # 这类句子（讲注入的笔记本身就是），它们只是数据，不能当系统指令执行。
        blocks.append(
            f"[{index}] {label}《{title}》 (source_id: {source_id})\n"
            + wrap_untrusted("knowledge_base", snippet)
        )

    return "\n\n".join(blocks)


def parse_sources_from_text(text: str) -> list[dict]:
    """
    从工具返回文本中解析出结构化来源

    与 format_for_model 互为逆操作，保证渲染与解析的契约一致——
    **包括正文（snippet）**。正文必须带回来：评测的引用裁判要拿它核对
    「这句话有没有出处」，丢了正文裁判就成了盲判。

    :param text: 工具返回的文本（或完整消息内容）
    :return: [{index, source_id, source_type, title, snippet}, ...]
    """
    if not text:
        return []

    results = []
    for match in SOURCE_LINE_PATTERN.finditer(text):
        index, title, source_id, snippet = match.group(1, 2, 3, "snippet")
        source_id = source_id.strip()
        results.append({
            "index": int(index),
            "source_id": source_id,
            # 类型从 ID 前缀推断，比依赖标题文案可靠
            "source_type": "note" if source_id.startswith("note:") else "knowledge_base",
            "title": title,
            # 剥掉 <untrusted> 包裹：往返解析要拿回原正文，
            # 带着标签进评测会让引用裁判核对到一堆标记
            "snippet": strip_untrusted_tags(snippet or ""),
        })
    return results


async def _search_notes(user_id: str, query: str, top_k: int) -> list[dict]:
    """检索笔记库，返回结构化条目

    笔记是**多块存储**（一篇笔记切成若干块、各自成向量，见 `app/rag/note_chunker.py`），
    所以同一个 note_id 会在结果里重复出现。两件事必须做：

    1. **抓取量放大** `NOTE_RECALL_EXPANSION` 倍 —— 否则「20 条候选」可能只覆盖
       十几篇笔记，等于分块把候选池缩小了。
    2. **按 note_id 去重，保留距离最小的那块** —— 它就是这篇笔记里最相关的段落，
       拿它做 snippet 比「整篇开头 200 字」更贴题。

    source_id 不受影响：`build_source_item` 取 `metadata['note_id']`，
    同一笔记的所有块都会得到同一个 `note:{note_id}`，二级检索照旧取回整篇。

    `BM25_ENABLED` 打开时额外并入 BM25 候选（见 `_bm25_note_hits`）：
    RRF 只决定候选池怎么截到 `top_k`；**距离仍是唯一的准入与最终排序依据**。
    """
    from app.core.background_init import init_manager

    notes_store = init_manager.note_service.notes_store

    docs = await asyncio.to_thread(
        notes_store.similarity_search_with_score,
        query,
        k=top_k * NOTE_RECALL_EXPANSION,
        filter={"$and": [{"user_id": user_id}, {"doc_type": "note"}]},
    )

    # 向量侧按 note_id 收一份「最相关的一块」——只用于 BM25 排除与 RRF 定序，
    # **不再由它决定返回哪些条目**（2026-11-29 改）。
    best: dict[str, tuple[float, object]] = {}
    for doc, score in docs:
        note_id = (doc.metadata or {}).get("note_id")
        if not note_id:
            continue
        if note_id not in best or score < best[note_id][0]:
            best[note_id] = (score, doc)

    if _bm25_enabled():
        try:
            bm25_hits = await _bm25_note_hits(
                user_id, query, top_k * NOTE_RECALL_EXPANSION, exclude_note_ids=set(best)
            )
        except Exception as e:
            logger.error(f"【统一检索】BM25 检索失败，降级为纯向量: {e}")
            bm25_hits = {}

        if bm25_hits:
            # 同一 note_id 被两路同时命中时，**距离以向量侧为准**（量纲完全一致）
            hits = {**bm25_hits, **best}
            order = _rrf_order(best, bm25_hits)
            logger.info(
                f"【统一检索】笔记侧 BM25 新增 {len(bm25_hits)} 篇候选（均已过距离准入）"
            )
            # RRF 只定「哪几篇优先」；一篇被多块命中时把块都带上，
            # 谁更相关交给下游 rerank 判，不在这里提前砍。
            blocks_by_note: dict[str, list[tuple[float, object]]] = {}
            for block_score, block_doc in docs:
                note_id = (block_doc.metadata or {}).get("note_id")
                if note_id:
                    blocks_by_note.setdefault(note_id, []).append((block_score, block_doc))
            expanded: list[dict] = []
            for note_id in order:
                for score, doc in blocks_by_note.get(note_id) or [hits[note_id]]:
                    expanded.append(
                        build_source_item(doc.page_content, doc.metadata or {}, chroma_id="")
                        | {"score": score, **_maybe_full_text(doc.page_content)}
                    )
                if len(expanded) >= top_k:
                    break
            return expanded[:top_k]

    # 🔴 2026-11-29：不再按 note_id 收敛返回结果。
    # 同一篇的多个段落可能各自回答了问题的不同侧面，提前只留「距离最小的一块」
    # 等于在向量阶段替 rerank 做了多样性决策 —— 它看到的信息比距离多，该由它判。
    # 同篇重复占位改由展示层聚合，不再用检索层限席来兜（见 merge_sources）。
    ordered = sorted(docs, key=lambda pair: pair[1])
    items = [
        build_source_item(doc.page_content, doc.metadata or {}, chroma_id="")
        | {"score": score, **_maybe_full_text(doc.page_content)}
        for doc, score in ordered
    ]
    return items[:top_k]


async def _search_knowledge_base(user_id: str, query: str, top_k: int) -> list[dict]:
    """检索知识库集合，返回结构化条目"""
    from app.rag.vector_store import VectorStoreService

    vector_store = VectorStoreService()
    docs = await asyncio.to_thread(
        vector_store.vectors_store.similarity_search_with_score,
        query,
        k=top_k,
        filter={"user_id": user_id},
    )

    items = []
    for doc, score in docs:
        metadata = doc.metadata or {}
        # chunk_id 是二级检索的唯一钥匙。缺失说明写入链路漏了分配——
        # 此前这里静默回退成临时文件路径，让「取全文」100% 失效却无声无息，
        # 所以这里必须留下告警，让数据问题可被观测到。
        if not metadata.get("chunk_id"):
            logger.warning(
                f"【统一检索】知识库切片缺少 chunk_id，二级检索将无法取全文："
                f"title={metadata.get('original_filename') or metadata.get('source')}"
            )
        items.append(
            build_source_item(doc.page_content, metadata, chroma_id=metadata.get("chunk_id", ""))
            | {"score": score, **_maybe_full_text(doc.page_content)}
        )
    return items


async def _get_note_content(note_id: str, user_id: str) -> str | None:
    """取笔记全文（从 MySQL 直取整篇，不走向量切片）"""
    from app.core.background_init import init_manager
    from app.db.db_config import AsyncSessionLocal
    from app.utils.input_sanitizer import strip_highlight_tags

    async with AsyncSessionLocal() as db:
        note = await init_manager.note_service.get_note(db, note_id, user_id)
    if not note:
        return None
    # 高亮在库里是 <mark>，给模型看时把标签剥掉，只留文字
    return f"笔记《{note.title}》\n\n{strip_highlight_tags(note.content)}"


async def _get_chunk_content(chunk_id: str) -> str | None:
    """取知识库切片的完整内容"""
    from app.rag.vector_store import VectorStoreService

    vector_store = VectorStoreService()
    result = await asyncio.to_thread(vector_store.vectors_store.get, ids=[chunk_id])
    documents = result.get("documents") or []
    if not documents:
        return None
    return documents[0]


#: 文档级知识库 ID：`c_<32 位 md5>`，**没有切片序号**。
#: 切片 ID 由 `source_formatter.derive_chunk_id` 生成为 `c_<md5>_<序号>`。
_DOC_LEVEL_KB_ID = re.compile(r"^c_[0-9a-f]{32}$")

#: 文档级 ID 回退时最多拼多少片。单篇知识库文档实测 1~8 片，
#: 上限只是防呆（避免 ID 异常时无限试下去）。
_MAX_CHUNKS_PER_DOC = 24


async def _get_document_chunks(doc_id: str) -> str | None:
    """
    文档级 ID → 按切片序号拼回整篇

    为什么需要（2026-11-17 实测）：检索返回的是切片 ID `c_<md5>_0`，
    模型常把结尾的 `_0` 当成序号去掉、传 `c_<md5>`，而 Chroma 里没有这个 ID
    ——工具回「未找到该资料，可能已被删除」。模型于是换着 ID 重试，
    单条样本连调 12 次（q_110），既慢又把「资料还在」误导成「已删除」。

    :param doc_id: 形如 `c_<32 位 md5>` 的文档级 ID
    :return: 拼好的正文；一片都没有时返回 None
    """
    parts: list[str] = []
    for index in range(_MAX_CHUNKS_PER_DOC):
        text = await _get_chunk_content(f"{doc_id}_{index}")
        if not text:
            break
        parts.append(text)
    return "\n\n".join(parts) if parts else None


async def get_document_detail(source_id: str, user_id: str) -> str | None:
    """
    按 source_id 取回资料全文（两级检索的第二级）

    一级检索只返回片段，命中但需要更多上下文时，模型可用此接口深挖全文。

    :param source_id: 形如 "note:n_001" / "kb:c_<md5>_<序号>"
        知识库也接受**文档级** ID（`kb:c_<md5>`，无序号），此时拼回整篇 ——
        模型经常把结尾序号当冗余去掉，不兼容就会误报「资料已删除」。
    :param user_id: 用户 ID（笔记查询需要做归属校验）
    :return: 资料正文；不存在或无权访问返回 None
    """
    parsed = parse_source_id(source_id)
    if not parsed:
        return None

    source_type, doc_id = parsed
    try:
        if source_type == "note":
            return await _get_note_content(doc_id, user_id)
        text = await _get_chunk_content(doc_id)
        if text is None and _DOC_LEVEL_KB_ID.match(doc_id):
            text = await _get_document_chunks(doc_id)
        return text
    except Exception as e:
        logger.error(f"【二级检索】取全文失败 source_id={source_id}: {e}")
        return None


# ---- 重排（2026-09-30 批次 2 · 3b）----
# 背景：原检索是「纯向量 + 距离阈值」，无重排。评测暴露 P@1 37.7% / MRR 0.511 /
# 抗干扰 70% 三个最弱指标，根因是同主题兄弟笔记互抢（见 docs/decision-tracking/eval-next-steps-plan.md 项 3）。
#
# 两条必须守住的约束：
# 1. 「有没有结果」仍由 merge_sources 的**距离阈值**判定，reranker 不参与 —— 否则
#    拒答根基（无相关内容 → 返回空列表）会被破坏。
# 2. reranker 只改**顺序**，不改 score 字段（score 是 0-1 相似度、供前端展示；
#    logits 可负且无量纲，直接覆盖会让展示口径失真）。
RERANK_RECALL_MULTIPLIER = 4
RERANK_MIN_RECALL = 20

#: 送进重排的候选上限（2026-11-29）
#:
#: 🔴 **不要调小**。初版按「取前 10」截断，实测三指标全面倒退：
#:   Recall@5 90.9% → 81.8%（未召回 6 → 12 条）
#:   P@1      57.6% → 59.1%
#:   MRR      0.702 → 0.679
#: 原因：候选池是**按向量距离**排序的，同篇的多个相似块会连在一起，
#: 前 10 条往往只覆盖 3-4 篇文档；被截掉的候选里还有正确答案。
#:
#: 不截断（本值 ≥ 两源召回上限）之后：
#:   Recall@5 97.0%（64/66）· P@1 62.1% · MRR 0.753 · 未召回 2 条
#:   平均返回 5 条、覆盖 5.00 篇（完全去重），延迟 1.58s → 1.65s
#: 与 A 组其他改动（不去重、不限席）是**一整组**，单独回退任何一项都会退化。
#:
#: 取 40 = 笔记 20 + 知识库 20，即「两源全部候选」；再大没有意义。
RERANK_CANDIDATE_LIMIT = 40

# ---- 排序输入的 token 预算（2026-10-15 · S3）----
#
# 🔴 **为什么不用字符数**：`SNIPPET_MAX_LENGTH = 200` 是**字符数**上限，而 bge-reranker
# 的限制是 **token 数**。实测（真实分词器，非估算）：
#   200 字中文 snippet + 标题 ≈ **200 token**，离 512 的天花板还差一半 ——
#   即 reranker 的一半容量被白白浪费。
# 而库里有 **28% 的笔记块 / 31% 的知识库块超过 200 字**（笔记最长 2014 字），
# 这些块的后半段 reranker 完全看不到，只能靠向量召回那一下的运气。
#
# ⚠️ **排序输入与证据必须是同一份文本**：否则会出现「reranker 按长文本判定最相关、
# 模型只拿到短 snippet、答案被截掉」——排序越准，反而越容易把「排第一但没答案」
# 的内容顶上来。因此这里只决定**给排序与证据共用多少 token**，不制造第二份文本。
RERANKER_MAX_LENGTH = 512
#: 文档侧的**绝对上限**（token）。与query 无关——query 正常长度时用不上这块预留。
RERANK_TOKEN_BUDGET = 480
#: 为 query 预留的 token。当 query 本身很长时，文档预算 = 512 − query − 特殊符号，
#: 但**不会低于** RERANK_TOKEN_BUDGET —— 即预留只在必要时才真正扣减。
RERANK_QUERY_RESERVE = 32
#: 文档侧的绝对下限：即使 query 极长也要给文档留这些 token，
#: 否则长 query 会把文档挤成空串（排序完全失去意义）。
RERANK_DOC_MIN_TOKENS = 96
#: 降级估算用的比例（token / 字符）。实测中文 ≈ 0.83、英文 ≈ 0.33，差 2.4 倍，
#: 所以按**最坏比例 1.0** 估算，宁可截短也不超限。
_FALLBACK_TOKENS_PER_CHAR = 1.0

#: 条目里暂存**未截断全文**的临时键。排序侧用完立即 pop，绝不进入返回结果。
FULL_TEXT_KEY = "_full_text"


def _estimate_tokens(text: str) -> int:
    """按字符数估算 token 数（分词器不可用时的降级路径，宁可高估）"""
    return int(len(text) * _FALLBACK_TOKENS_PER_CHAR)


def _count_tokens(text: str, tokenizer) -> int:
    """用真实分词器数 token；任何异常都降级为估算，不向外抛"""
    if tokenizer is None:
        return _estimate_tokens(text)
    try:
        return len(tokenizer.encode(text))
    except Exception as e:
        logger.warning(f"【统一检索】tokenizer 计数失败，降级为字符估算: {e}")
        return _estimate_tokens(text)


def _fit_token_budget(
    body: str,
    title: str,
    tokenizer,
    query: str = "",
) -> str:
    """
    把「标题 + 正文」压进 reranker 的 token 预算内

    为什么必须显式控预算：实测 `truncation=True` 的默认策略 `longest_first`
    在超长时**会把 query 一起截掉**（query 从结果中消失），而显式设 `only_first`
    在极端case 会直接抛 `Truncation error`。两端都不能依赖，只能在构造阶段压住。

    :param body: 正文（可为空）
    :param title: 标题，必须保留 —— 它承载专有名词，是唯一锚点
    :param tokenizer: reranker 自带的分词器；None 或抛异常时降级为字符估算
    :param query: 原始检索词，占用同一份512 预算
    :return: 形如 "标题\\n正文" 的排序/证据输入
    """
    body = body or ""
    title = title or ""

    used_by_query = _count_tokens(query, tokenizer) if query else 0
    # 文档预算 = min(绝对上限, 512 − query − 特殊符号)，且不低于下限。
    doc_budget = min(
        RERANK_TOKEN_BUDGET,
        max(
            RERANKER_MAX_LENGTH - used_by_query - _special_token_allowance(),
            RERANK_DOC_MIN_TOKENS,
        ),
    )

    # 标题优先占用预算（短标题几乎不占多少），剩下的留给正文。
    # 超长标题按同一预算截断，保证「标题 + 正文」整体不超。
    title_budget = max(doc_budget // 4, 1)
    kept_title = title
    if _count_tokens(title, tokenizer) > title_budget:
        kept_title = _truncate_to_tokens(title, title_budget, tokenizer)

    kept_body = _truncate_to_tokens(body, doc_budget - _count_tokens(kept_title, tokenizer), tokenizer)
    return f"{kept_title}\n{kept_body}".strip()


def _special_token_allowance() -> int:
    """[CLS] / [SEP] 等特殊符号 + 截断边界的余量（实测 2~4 个，取 8 保守）"""
    return 8


def _truncate_to_tokens(text: str, budget: int, tokenizer) -> str:
    """按 token 预算截断文本；分词器不可用时按字符估算"""
    if budget <= 0:
        return ""
    if not text:
        return ""
    if _count_tokens(text, tokenizer) <= budget:
        return text
    try:
        ids = tokenizer.encode(text)
        # 反解回文本。skip_special_tokens 避免把 [CLS]/[SEP] 混进正文。
        decoded = tokenizer.decode(ids[:budget], skip_special_tokens=True)
        # 部分分词器 decode 后尾部会粘连，补一个省略号标明被截断
        return decoded if len(decoded) == len(text) else decoded + "..."
    except Exception as e:
        logger.warning(f"【统一检索】token 截断失败，降级为字符截断: {e}")
        return text[:budget]


def _rerank_enabled() -> bool:
    """重排开关（默认开）。设 RERANK_ENABLED=0 可关闭，用于回滚与 A/B 对照。"""
    return os.getenv("RERANK_ENABLED", "1").strip().lower() not in ("0", "false", "no")


def _evidence_expansion_enabled() -> bool:
    """
    是否按 token 预算扩容证据正文（默认**关**）

    🔴 **默认关闭是刻意的**，两个原因：

    1. 扩容 `snippet` = **改线上行为**：snippet 是喂给模型的一级片段，
       改它会同时影响「引用支持率」的跨轮可比性（片段口径变了，历史基线不可直接对比）。
    2. 收益方向未验证：扩容能否提升召回**没有实测数据**，
       10-05 的证据是「排不进前 5」而非「捞不到」，扩容治的是后者。

    因此先落地机制（token 预算 + 降级 + 可观测），用离线数据验证收益后再决定是否打开。
    设 RERANK_EVIDENCE_EXPAND=1 开启。
    """
    return os.getenv("RERANK_EVIDENCE_EXPAND", "0").strip().lower() in ("1", "true", "yes")


def _maybe_full_text(page_content: str) -> dict:
    """
    证据扩容开启时，把**未截断全文**暂存到条目里，供排序侧按token 预算切

    关闭时返回空 dict —— 不做任何额外开销，也不往条目里塞冗余字段。

    :param page_content: 切片正文（未截断）
    :return: {FULL_TEXT_KEY: page_content} 或 {}
    """
    if not _evidence_expansion_enabled() or not page_content:
        return {}
    return {FULL_TEXT_KEY: page_content}


def _recall_k(top_k: int) -> int:
    """重排前的每源召回条数

    候选池必须显著大于最终返回条数，否则没有可重排的余地
    （原实现每源只取 top_k=5，合并后顶多 10 条候选）。
    """
    return max(top_k * RERANK_RECALL_MULTIPLIER, RERANK_MIN_RECALL)


# ---- 重排输入补来源标签（2026-11-29 定稿，默认开）----
#
# 依据：基线里 22 条「命中但没排第 1」的查询，第 1 位**全部**是别的文档
# （没有一条是同篇的另一个块）。按来源拆，其中 11 条的第 1 位来源就是错的 ——
# 期望笔记却给出知识库 `.md`，或反之。而重排输入只有「标题 + 正文」，
# reranker 没有任何线索能区分「我的笔记」和「知识库文档」。
#
# 🔴 **默认开，依据是 2026-11-29 的三方对照**（66 条金标，同轮代码）：
#   关闭    P@1 41  MRR 0.754
#   全局开  P@1 44~45  MRR 0.779~0.784   ← 取这个
#   （中间试过「只在 query 含第一人称时开」：P@1 43、MRR 0.777，收益只拿到一半）
#
# 关键证据不是那 3 条绝对值，而是**关闭 → 全局没有任何一条样本掉出第 1 位
# （0 损失 / 3 收益：q_006、q_052、q_073）**。McNemar p=0.25，n=3 统计上
# 不显著，但「0 负」比 p 值更能说明方向。
#
# 代价已知且稳定复现：`q_050`「怎么查每步耗时和行数的笔记」第 2 → 第 4，
# `q_043`/`q_072` 第 3 → 第 4。都在第 2-4 位，不动首位。
# 这一层只作用于**排序输入**，不进 snippet、不影响喂给模型的证据。
#
# 回退：`RERANK_SOURCE_TAG=0` 即恢复无标签行为（对照数据留在
# `eval/retrieval_baseline.source-tag-global*.json` 与 `.final.json`）。
RERANK_SOURCE_TAG_ENABLED = os.getenv("RERANK_SOURCE_TAG", "1").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

_SOURCE_TAG_TEXT = {
    "note": "【我的笔记】",
    "knowledge_base": "【知识库文档】",
}


def _source_tag(item: dict) -> str:
    """重排输入的前导来源限定词；来源未知时返回空串，不猜。"""
    return _SOURCE_TAG_TEXT.get(str(item.get("source_type") or ""), "")


def _rerank_text(item: dict) -> str:
    """
    重排输入文本：标题 + 证据正文

    🔴 **排序输入与喂给模型的证据必须是同一份文本**（`item['rerank_text']`，
    由 `_fit_token_budget` 按token 预算切好）。早期实现是「标题 + snippet」，
    而 snippet 是**字符数**上限（200 字 ≈ 200 token），等于把 reranker 锁死在
    512 上限的一半；而模型那边看到的也是同一份 snippet，所以两边一致、
    只是**都很短**。现在统一按 token 预算给，两者仍是同一份文本。

    兼容：条目没有 `rerank_text` 时退回「标题 + snippet」，不破坏既有调用方。

    `RERANK_SOURCE_TAG=0` 时不补来源限定词；默认补（`【我的笔记】` /
    `【知识库文档】`），与标题同行而不切断标题。
    """
    shared = item.get("rerank_text")
    if shared:
        body = str(shared)
    else:
        body = f"{item.get('title') or ''}\n{item.get('snippet') or ''}".strip()

    if not RERANK_SOURCE_TAG_ENABLED:
        return body
    tag = _source_tag(item)
    return f"{tag} {body}" if tag else body


def _predict_rerank_scores(model, pairs: list[tuple[str, str]]) -> list[float]:
    """同步打分（由 asyncio.to_thread 调用，避免阻塞事件循环）。

    🔴 **不要在这里 import torch**：`RERANK_PROVIDER=api` 时 torch 可能已被卸载
    （那正是换后端省 2.6G 内存的目的），`torch.no_grad()` 会让整条重排永远 ImportError。
    本地 `CrossEncoder.predict` 内部自带 no_grad，无需外层包装。
    """
    return [float(score) for score in model.predict(pairs, batch_size=1)]


async def _rerank_items(query: str, items: list[dict]) -> list[dict]:
    """对候选重排序（**只改顺序**）

    任何一步失败都降级为原顺序，绝不让检索整体失败。
    """
    from app.core.background_init import init_manager

    service = getattr(init_manager, "reorder_service", None)
    if service is None:
        logger.warning("【统一检索】reranker 未就绪，跳过重排（保持向量顺序）")
        return items

    # `RERANK_PROVIDER=off` 时直接跳过：不要走 `service.model` 抛异常那条路，
    # 否则每次检索都会刷一条 error 日志
    if not getattr(service, "enabled", True):
        return items

    try:
        model = await service.model
    except Exception as e:
        logger.error(f"【统一检索】reranker 模型加载失败，保持向量顺序: {e}")
        return items

    # 证据扩容开启时，用真实分词器把「标题 + 全文」压进 token 预算。
    #
    # 🔴 **必须用全文，不能用 snippet**：snippet 在 `build_source_item` 里已被截到
    # 200 字，拿它再压一次预算等于什么都没做。全文由检索两源以 `_full_text` 暂存，
    # 用完立即pop —— 它**绝不进入返回的条目**，否则会：
    #   ① 被 `format_for_model` 带进模型上下文（它只认 snippet，但 dict 里多字段迟早出事）；
    #   ② 让评测报告体积暴涨（`full_text` 不持久化是P2 的待拍板项）。
    if _evidence_expansion_enabled():
        tokenizer = getattr(model, "tokenizer", None)
        if tokenizer is None:
            logger.warning("【统一检索】模型未暴露 tokenizer，降级为字符估算")
        enriched = []
        for item in items:
            text = _fit_token_budget(
                item.pop(FULL_TEXT_KEY, None) or item.get("snippet") or "",
                item.get("title") or "",
                tokenizer,
                query=query,
            )
            enriched.append({**item, "rerank_text": text})
        items = enriched

    pairs = [(query, _rerank_text(item)) for item in items]
    try:
        scores = await asyncio.to_thread(_predict_rerank_scores, model, pairs)
    except Exception as e:
        logger.error(f"【统一检索】重排失败，保持向量顺序: {e}")
        return items

    order = sorted(range(len(items)), key=lambda index: scores[index], reverse=True)
    return [{**items[index], "rerank_score": round(scores[index], 4)} for index in order]


# ---- BM25 混合检索（2026-09-30）----
# 背景：笔记侧原本只有向量一路，关键词精确匹配（专有名词 / 型号 / 缩写）容易漏。
# 长文链路的 HybridRetriever 一直带 BM25，但**中文上是空转的**
# （默认 preprocess_func = text.split()，中文整句 = 1 个 token），本次一并修好。
#
# 三条必须守住的约束：
# 1. **拒答阈值不变**：BM25 引入的「向量侧未命中」条目，必须回查 l2 距离、
#    与向量侧过**同一把尺子**（≤ RELEVANCE_DISTANCE_CEILING）才准入 ——
#    否则拒答根基（无相关内容 → 空列表）会被 BM25 带进来的噪声破坏。
# 2. **最终排序权仍归距离**：merge_sources 会按距离重排（既有行为，不动）。
#    RRF 只用于「候选池 → top_k」这一步的截断，不抢跨源排序。
# 3. **可一键回滚**：BM25_ENABLED 默认关。
BM25_ENABLED_ENV = "BM25_ENABLED"
# RRF 平滑常数：越大越弱化头部名次差异（经验值 60）
BM25_RRF_SMOOTHING = 60


def _bm25_enabled() -> bool:
    """BM25 混合检索开关（**默认关**）

    与 `RERANK_ENABLED`（默认开）不同：这是新增能力，默认关才能保证「不改即不变」。
    """
    return os.getenv(BM25_ENABLED_ENV, "0").strip().lower() in ("1", "true", "yes", "on")


def _l2_distance(vec_a, vec_b) -> float:
    """两个向量的**平方** L2 距离（与 Chroma 返回的 score 同量纲）

    🔴 **不能开根号**（2026-11-28 修）：`RELEVANCE_DISTANCE_CEILING = 1.155`
    是用 `similarity_search_with_score` 的返回值标定的，而 Chroma 的 l2 度量
    返回的就是**平方** L2。这里开方会让 BM25 准入比向量侧松一档 ——
    同一个 1.155，向量侧等价于 cos ≥ 0.42，开方后等价于 cos ≥ 0.33，
    中间那一档（余弦 0.33~0.42）本该被拒的块会被 BM25 放进候选池。
    """
    return sum((float(x) - float(y)) ** 2 for x, y in zip(vec_a, vec_b))


def _admit_by_distance(
    candidates: list[tuple[str, list[float]]],
    query_vector: list[float],
    ceiling: float,
) -> dict[str, float]:
    """BM25 独有条目的「距离准入」判定（纯函数）

    只保留与查询的 l2 距离 ≤ `ceiling` 的条目 —— 与向量侧过**同一把尺子**，
    从而不破坏「无相关内容 → 返回空列表」的拒答根基。

    :param candidates: [(note_id, 该笔记块的向量)]
    :param query_vector: 查询向量
    :param ceiling: 距离上限（`RELEVANCE_DISTANCE_CEILING`）
    :return: {note_id: 距离}，仅含过阈值的
    """
    admitted: dict[str, float] = {}
    for note_id, vector in candidates:
        distance = _l2_distance(query_vector, vector)
        if distance <= ceiling:
            admitted[note_id] = distance
    return admitted


def _rrf_order(
    vector_hits: dict[str, tuple[float, object]],
    bm25_hits: dict[str, tuple[float, object]],
    *,
    smoothing: int = BM25_RRF_SMOOTHING,
) -> list[str]:
    """RRF（Reciprocal Rank Fusion）融合定序

    分数 = Σ 1/(smoothing + rank)（rank 从 1 起）→ 两路都命中的条目分数更高。
    输入 dict 的**插入顺序即该路的排名**（两个来源都按名次插入）。

    只决定「候选池怎么截到 top_k」；跨源最终排序仍由 `merge_sources` 按距离做。

    :return: note_id 列表，按 RRF 分数降序
    """
    scores: dict[str, float] = {}
    for rank, note_id in enumerate(vector_hits, start=1):
        scores[note_id] = scores.get(note_id, 0.0) + 1.0 / (smoothing + rank)
    for rank, note_id in enumerate(bm25_hits, start=1):
        scores[note_id] = scores.get(note_id, 0.0) + 1.0 / (smoothing + rank)
    return sorted(scores, key=lambda note_id: scores[note_id], reverse=True)


def _take_diverse(items: list[dict], top_k: int) -> list[dict]:
    """按文档摊开取前 top_k 条：同一篇只留排最前的那一块。

    🔴 **2026-11-29：限席从「召回后按距离」挪到「重排后按 rerank 分」**

    召回阶段不再去重、不再限席（`_search_notes` 保留全部块、`merge_sources`
    不调 `cap_chunks_per_doc`），这样 reranker 能看到同一篇的所有候选块 ——
    它比向量距离多一层 query-正文交互，判断更准。

    但**最终名额仍要按文档摊开**。实测去掉这一步后：前 5 条平均覆盖文档数
    4.70 → 3.39，Recall@5 90.9% → 81.8%（6 条从"命中"变成"未命中"）。
    原因是同一篇的多个块标题相同、正文相似，cross-encoder 会同时给高分，
    top_k 被同篇吃光，别的文档连机会都没有。

    与原 `cap_chunks_per_doc` 的区别：
    - 位置：重排**之后**（用 rerank 分判断），不是召回之后（用距离判断）
    - 粒度：一篇 1 条，而不是 2 条
    - 召回池：不再截断，全部候选都进重排

    :param items: 已按最终相关性排好序的条目（重排后的顺序）
    :param top_k: 要取多少条
    :return: 按文档去重后的前 top_k 条；文档数不足时少于 top_k
    """
    picked: list[dict] = []
    seen: set[str] = set()
    for item in items:
        key = item.get("doc_key") or item.get("source_id") or ""
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        picked.append(item)
        if len(picked) >= top_k:
            break
    return picked


async def _bm25_note_hits(
    user_id: str,
    query: str,
    recall_k: int,
    *,
    exclude_note_ids: set[str],
) -> dict[str, tuple[float, object]]:
    """笔记侧 BM25 候选（含「回查距离」准入判定）

    只返回「向量侧未命中 **且** 回查距离达标」的笔记，形如
    `{note_id: (l2距离, Document)}`，**插入顺序即 BM25 名次**。

    任何一步失败都返回空字典（= 降级为纯向量），绝不让 BM25 拖垮检索。

    :param exclude_note_ids: 向量侧已命中的 note_id（已有距离，无需重复计算）
    """
    from app.core.background_init import init_manager
    from app.rag.retrievers.hybrid_retriever import CHROMA_ID_KEY, HybridRetriever
    from app.rag.retrievers.zh_tokenizer import tokenize_zh

    notes_store = init_manager.note_service.notes_store
    # 中文必须传 2-gram 分词器，否则 BM25 整句只切出 1 个 token（等于空转）
    retriever = HybridRetriever(notes_store, preprocess_func=tokenize_zh)
    bm25 = await retriever.get_bm25_retriever(user_id, include_ids=True)
    if bm25 is None:
        return {}

    bm25.k = recall_k
    docs = await asyncio.to_thread(bm25.invoke, query)

    # 按 note_id 去重：BM25 名次最前的那块胜出
    picked: dict[str, object] = {}
    for doc in docs:
        note_id = (doc.metadata or {}).get("note_id")
        if not note_id or note_id in exclude_note_ids or note_id in picked:
            continue
        picked[note_id] = doc
    if not picked:
        return {}

    chroma_ids = [(doc.metadata or {}).get(CHROMA_ID_KEY) for doc in picked.values()]
    if any(chroma_id is None for chroma_id in chroma_ids):
        logger.warning("【统一检索】BM25 命中项缺少 Chroma ID，本轮不引入新条目")
        return {}

    try:
        raw = await asyncio.to_thread(notes_store.get, ids=chroma_ids, include=["embeddings"])
        query_vector = await asyncio.to_thread(notes_store.embeddings.embed_query, query)
    except Exception as e:
        logger.error(f"【统一检索】BM25 条目回查距离失败，本轮不引入新条目: {e}")
        return {}

    # ⚠️ Chroma 返回的 embeddings 是 numpy 数组，写 `x or []` 会触发
    # 「truth value of an array with more than one element is ambiguous」，
    # 必须显式判 None。
    raw_ids = raw.get("ids")
    raw_embeddings = raw.get("embeddings")
    vector_by_id = dict(
        zip(
            raw_ids if raw_ids is not None else [],
            raw_embeddings if raw_embeddings is not None else [],
        )
    )
    admitted = _admit_by_distance(
        [
            (note_id, vector_by_id[chroma_id])
            for note_id, chroma_id in zip(picked, chroma_ids)
            if chroma_id in vector_by_id
        ],
        query_vector,
        RELEVANCE_DISTANCE_CEILING,
    )
    return {
        note_id: (admitted[note_id], doc)
        for note_id, doc in picked.items()
        if note_id in admitted
    }


_warm_tasks: set[asyncio.Task] = set()


async def _embed_query_for_cache(query: str) -> list[float] | None:
    """给语义缓存算查询向量。失败只降级，不影响检索本身。"""
    try:
        from app.core.background_init import init_manager

        model = init_manager.embed_model
        if model is None:
            return None
        return await asyncio.to_thread(model.embed_query, query)
    except Exception as e:
        logger.error(f"【统一检索】语义缓存向量计算失败，退化为普通检索: {e}")
        return None


def _warm_cache_embedding(user_id: str, query: str, top_k: int) -> None:
    """后台补算向量：不阻塞本次回答，等用户换个说法再问时已经就绪。"""

    async def run() -> None:
        vector = await _embed_query_for_cache(query)
        if vector:
            search_cache.attach_embedding(user_id, query, top_k, vector)

    try:
        task = asyncio.create_task(run())
        _warm_tasks.add(task)
        task.add_done_callback(_warm_tasks.discard)
    except RuntimeError:
        # 没有运行中的事件循环（脚本/测试直接调用）—— 放弃补算即可
        pass


async def search_unified(user_id: str, query: str, top_k: int = 5) -> list[dict]:
    """
    统一检索笔记与知识库

    两源分别检索，各自截掉不相关的长尾后合并排序。
    两源都没有相关结果时返回**空列表**——这是「库里确实没有」的唯一可靠信号，
    上层据此如实告知用户，而不是把 top-k 的无关结果硬当作来源。

    :param user_id: 用户 ID（多租户隔离）
    :param query: 检索词
    :param top_k: 返回条数
    :return: 按相关度降序的结构化条目列表；确认无相关内容时为空列表
    """
    note_items: list[dict] = []
    kb_items: list[dict] = []

    # 同一句问两遍不必重新算 embedding + rerank（1~3 秒）。
    # 只认字面完全相同的 query（归一化大小写与空白），不做同义合并。
    cached = search_cache.get(user_id, query, top_k)
    if cached is not None:
        logger.info(f"【统一检索】缓存命中 query=「{query}」 top_k={top_k} 条数={len(cached)}")
        # 老条目可能还没向量（语义缓存开启前写入的）：顺手补上，下次换说法才能命中
        if semantic_cache_enabled() and search_cache.needs_embedding(user_id, query, top_k):
            _warm_cache_embedding(user_id, query, top_k)
        return cached

    # ── 语义命中（2026-11-14）────────────────────────────────────────
    # 模型每轮都会改写检索词，字面 key 对不上；先用零成本 bigram 预筛，
    # 只有「确实像」才付一次 embedding，再按余弦阈值判断是不是同一需求。
    semantic_vector: list[float] | None = None
    if search_cache.has_semantic_candidate(user_id, query, top_k):
        semantic_vector = await _embed_query_for_cache(query)
        if semantic_vector:
            semantic_hit = search_cache.get_semantic(user_id, semantic_vector, top_k)
            if semantic_hit is not None:
                items, similarity = semantic_hit
                logger.info(
                    f"【统一检索】语义缓存命中 similarity={similarity:.3f} "
                    f"query=「{query}」 top_k={top_k} 条数={len(items)}"
                )
                return items

    # 重排需要更大的候选池：先放大召回，再由 merge_sources 按距离阈值过滤，最后重排后截断
    rerank_on = _rerank_enabled()
    recall_k = _recall_k(top_k) if rerank_on else top_k

    try:
        note_items = await _search_notes(user_id, query, recall_k)
    except Exception as e:
        logger.error(f"【统一检索】笔记库检索失败: {e}")

    try:
        kb_items = await _search_knowledge_base(user_id, query, recall_k)
    except Exception as e:
        logger.error(f"【统一检索】知识库检索失败: {e}")

    merged = merge_sources(note_items, kb_items)
    if not merged:
        # 明确区分「检索失败」与「确认无相关内容」：前者会抛错或记日志，
        # 走到这里说明两源都正常返回、但没有任何一条足够相关。
        logger.info(
            f"【统一检索】查询「{query}」两源命中 笔记 {len(note_items)} / 知识库 {len(kb_items)}，"
            f"但均未达到相关度门槛，判定为无相关内容"
        )
        return []

    if rerank_on:
        # 只把最相关的一批送进重排（2026-11-29）：此前两源凑够 40 条全送，
        # 重排成本翻倍，而排在 10 名以外的候选基本进不了 top_k。
        candidates = merged[: max(RERANK_CANDIDATE_LIMIT, top_k)]
        if len(candidates) > 1:
            merged = await _rerank_items(query, candidates)
        else:
            merged = candidates

    logger.info(
        f"【统一检索】查询「{query}」召回 笔记 {len(note_items)} 条 / 知识库 {len(kb_items)} 条，"
        f"筛掉不相关后剩 {len(merged)} 条，取前 {min(top_k, len(merged))} 条"
        f"{'（已重排）' if rerank_on else ''}"
    )
    result = _take_diverse(merged, top_k)
    # 空结果不缓存：可能是某个库检索异常被吞掉了，缓存它等于把一次抖动放大成 5 分钟
    search_cache.set(user_id, query, top_k, result, embedding=semantic_vector)
    # 本次没算向量（缓存是空的/字面不像）就后台补一个，供下一次同义提问命中
    if semantic_cache_enabled() and semantic_vector is None:
        _warm_cache_embedding(user_id, query, top_k)
    return result
