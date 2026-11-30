"""
笔记服务层 —— 包含 CRUD、向量双写、异步自动标签等核心业务逻辑。
"""
import asyncio
import calendar
import io
import json
import os
import re
import uuid
import zipfile
from datetime import date, datetime, time, timedelta

from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_core.messages import HumanMessage
from sqlalchemy import String, case, cast, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger_handler import logger
from app.db.db_config import AsyncSessionLocal
from app.models.note import Note, is_note_row, not_deleted, visible_in_note_list
from app.models.plan_rule import PlanRule
from app.models.review_record import ReviewRecord
from app.rag.embed_text import build_embed_text, should_embed_title
from app.rag.note_chunker import NOTE_RECALL_EXPANSION, chunk_note
from app.schemas.models import (
    NoteCreate,
    NoteResponse,
    NoteUpdate,
    PlanCreate,
    PlanRuleCreate,
    PlanRuleResponse,
    PlanRuleUpdate,
    PlanUpdate,
)
from app.services import tag_service
from app.services.prompt_override_service import render_prompt_template
from app.utils.config import chroma_config
from app.utils.input_sanitizer import sanitize_content, strip_highlight_tags
from app.utils.path_tool import get_abstract_path
from app.utils.prompt_loader import load_prompt


def _parse_clock(value: str | None) -> time | None:
    """把 "09:30" / "9:30" / "9点30" / "9点" 转成 `time`；解析不了返回 None。

    🔴 **解析不了就当没给，绝不猜**。语音和对话里会出现「下班前」「下午有空时」
    这类没有确切时刻的说法，模型若硬塞一个 18:00 就是编造。宁可这条计划没有
    时间、在列表里排在最后，也不要给用户一条看着精确其实是假的时间。
    """
    if not value:
        return None
    text = value.strip()
    for fmt in ("%H:%M", "%H:%M:%S", "%H点%M", "%H点"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    return None


NOTES_COLLECTION_NAME = "notes_collection"

#: 回收站保留天数。超过这个天数的笔记在「打开回收站 / 再次删除」时被顺手清掉
#: （惰性清理，不引入定时任务）。
TRASH_RETENTION_DAYS = 30

#: 润色的默认要求。用户在设置页改过就用用户的，没改就用这段。
#: 刻意把「不改什么」写全：只说「优化语言」时模型很容易顺手润色成另一种文风。
DEFAULT_POLISH_INSTRUCTION = (
    "只修错别字和语义不通顺的地方。不改变原意、不调整段落结构、不增删信息，"
    "保持原有语气与专业术语。"
)

#: 润色要求最多 200 字。再长一半是贴了整篇示例，写进每次请求只是浪费 token。
MAX_ASSIST_INSTRUCTION = 200

_ASSIST_INSTRUCTIONS = {
    "expand": "在保留原意的前提下扩写：补充细节、例子或推导，长度约为原文的 1.5–2 倍。",
    "summarize": "压缩到原文的三分之一左右：只保留核心结论、关键事实与必要前提，删掉例子和重复。",
    # ── 网页学习（2026-11-27）：结果存成笔记，不进复习 ──
    "study_summary": (
        "把内容整理成 3-7 条知识要点，每条一句话、按重要性排序。"
        "只写原文有的内容，不要补充外部知识。"
    ),
    "study_qa": (
        "根据内容出 5 道问答题。每题先写「Q1. 问题」，下一行写「A1. 答案」；"
        "答案只依据原文，不要编造。问题要能覆盖主干，不要只考细节。"
    ),
    "study_cloze": (
        "根据内容出 5 道填空题。每句用 ____ 挖空一个关键概念，"
        "句子下面另起一行写「答案：xxx」。只挖原文出现过的词，不要改写事实。"
    ),
}


def resolve_assist_instruction(action: str, instruction: str = "") -> str:
    """把动作翻译成中文要求；润色与学习类动作允许用户追加要求（纯函数，便于单测）。

    🔴 不再把 `expand` 这类英文动作名直接塞进提示词：模型对动作名的理解
    不稳定，同一个词在不同模型上会跑成不同长度。
    """
    extra = (instruction or "").strip()[:MAX_ASSIST_INSTRUCTION]
    if action == "polish":
        return extra or DEFAULT_POLISH_INSTRUCTION
    base = _ASSIST_INSTRUCTIONS.get(action, _ASSIST_INSTRUCTIONS["expand"])
    if extra and action.startswith("study_"):
        return f"{base}\n额外要求：{extra}"
    return base


def _minutes_of(t: time | None) -> int | None:
    """time → 当天第几分钟。便于做加减，避免 time 对象跨小时进位。"""
    return None if t is None else t.hour * 60 + t.minute


def _fmt_minutes(minutes: int | None) -> str | None:
    """当天第几分钟 → "HH:MM"。越界一律夹到 [00:00, 23:59]。"""
    if minutes is None:
        return None
    minutes = max(0, min(int(minutes), 23 * 60 + 59))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _plan_end_minutes(note: Note) -> int | None:
    """计划的结束时刻（当天第几分钟）。

    🔴 `plan_end` 列已废弃，一律现算。没设时长就返回 None —— 不拿默认值糊上去，
    否则前端会把「没设时长」显示成「09:00–09:30」，看着精确其实是编的。
    """
    start = _minutes_of(note.plan_start)
    if start is None or not note.plan_duration:
        return None
    return start + note.plan_duration


def _duration_from_range(start: time | None, end: time | None, duration: int | None) -> int | None:
    """把「开始 + 结束」折算成时长；显式给了 duration 就以它为准。

    入口仍然收 `end`，因为 Agent 听到的是区间（「九点到十点半开会」），不是时长。
    但存的时候只留时长 —— 两份都存，改了其中一个另一个就变成错的，而且不会报错。
    """
    if duration is not None:
        return duration if duration > 0 else None
    s, e = _minutes_of(start), _minutes_of(end)
    if s is None or e is None:
        return None
    return e - s if e > s else None


def plan_remind_due(
    plan: Note, now: datetime, window_hours: int = 12
) -> datetime | None:
    """这条计划现在该不该提醒；该提醒就返回应提醒的时刻。

    判定口径（2026-11-27 拍板）：
    - 提醒时刻 = `plan_remind_at`，为空时回退 `plan_start`；
    - 两者都空 → 不提醒（开启状态本身会在写入时被兜底关掉）；
    - 还没到点 → 不提醒；
    - 超过 `window_hours` → 不提醒（进程关了一周再开，不该一次刷十几条）。

    抽成纯函数是为了能直接测边界，不必构造数据库。
    """
    if not plan.plan_remind or plan.plan_done or plan.plan_date is None:
        return None
    clock = plan.plan_remind_at or plan.plan_start
    if clock is None:
        return None
    due = datetime.combine(plan.plan_date, clock)
    if now < due or now - due > timedelta(hours=window_hours):
        return None
    return due


def _sse_event(payload: dict) -> str:
    """把字典编码成一帧 SSE 事件。

    🔴 一律走 JSON，不要拼裸文本：模型输出里的换行会破坏 SSE 的分帧
    （一个 data 字段到换行为止，空行还会提前结束事件），表现为「短句正常、
    多段落缺行」。`json.dumps` 把换行转义进一行，才安全。
    """
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

# 🔴 **项 3a · 标题进 embedding 的开关**（2026-10-21，**默认开**）。
#
# 打开后，笔记块的**向量**由「标题 + 正文」算出，让「用标题里的词提问」的查询能召回；
# 但 `page_content`（也就是 snippet / 模型看到的原文）**仍然只存纯正文**，
# 因此 Layer 3 的口径完全不变，A/B 里 Layer 3 的变化能干净归因于检索排序。
#
# **A/B 实测**（99 条，`docs/archive/eval-next-steps-log.md` §15.5）：
#   P@1 47.54% → 54.10%（+6.56pt）、MRR 0.6145 → 0.6582、Recall@5 80.33% → 83.61%；
#   逐样本 **Recall@5 +2 / −0**、P@1 +4 / −0 —— 零召回回归。
#   代价：3 条**指代题**标准来源被挤出 top5（Recall(any) −1.64pt），
#   故开关保留 —— 指代题占比上升时需重评。
#
# 🔴🔴 **开关与距离阈值强耦合，不能单独回退**：
# `RELEVANCE_DISTANCE_CEILING = 1.155`（`source_formatter.py`）是**在 3a 开启状态下**
# 标定的（正例中位 0.728 / 负例中位 1.189，平坦区 1.135~1.175）。
# 关掉本开关而**不**把阈值回退 1.1，拒答口径即失配 —— 实测沿用 1.1 会漏判 2/60 正例。
# ⇒ **关 3a 必须同时回退阈值。**
NOTE_EMBED_TITLE = os.getenv("NOTE_EMBED_TITLE", "true").lower() == "true"

# 艾宾浩斯间隔重复数组（天）
INTERVALS = [1, 2, 4, 7, 15, 30]

# 后台任务强引用集合。
# 🔴 `asyncio.create_task` 的返回值如果不保存，事件循环只持弱引用，
# 任务可能在执行途中被 GC 掉（Python 官方文档明确警告）。
# 这里持有引用，任务完成后自动丢弃，不累积。
_BACKGROUND_TASKS: set[asyncio.Task] = set()


def _spawn(coro) -> asyncio.Task:
    """启动后台任务并持有强引用，避免任务被 GC 中断。"""
    task = asyncio.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


# ── 索引状态（2026-11-14）──────────────────────────────────────────────
# 正在后台建索引的 note_id。只用于给前端/Agent 一个「刚存、还要等一会才能搜到」
# 的准信号，不参与任何业务判断；进程重启即清空 —— 重启后本来也没人知道进度，
# 而重启前没写完的向量任务已经丢了，报「索引中」反而是错的。
#
# 🔴 为什么必须有这个信号：向量化是后台异步的（一篇 2000 字要 30~75 秒），
#    在此之前检索必然为空。用户不知道这件事，就会得到「资料库里没有」的结论，
#    而正文其实好端端地躺在 MySQL 里。
#
# 用**计数**而不是集合：同一篇连续保存两次会起两个后台任务，前一个可能因为
# 「正文已更新」提前让位；用集合的话它一退出就把标记清了，后一个还在跑，
# 前端却已经显示「索引完成」。
_INDEXING_NOTES: dict[str, int] = {}


def is_note_indexing(note_id: str) -> bool:
    """这篇笔记的向量是否还在后台生成中。"""
    return _INDEXING_NOTES.get(note_id, 0) > 0


def _release_indexing(note_id: str) -> None:
    """一个向量任务结束（成功/失败/让位），把计数减一。"""
    remaining = _INDEXING_NOTES.get(note_id, 0) - 1
    if remaining > 0:
        _INDEXING_NOTES[note_id] = remaining
    else:
        _INDEXING_NOTES.pop(note_id, None)



def unique_note_ids(documents: list) -> list[str]:
    """
    从检索结果里按**首现顺序**取出不重复的 note_id

    一篇笔记现在存为多个块（见 `app/rag/note_chunker.py`），向量检索会把
    同一篇笔记的多个块一并返回。不去重就会出现「同一篇笔记返回多次、
    挤掉其他笔记」——用户看到的是重复，系统丢的是召回。

    :param documents: 带 `metadata['note_id']` 的文档列表
    :return: 去重后的 note_id 列表（保持首现顺序）
    """
    seen: set[str] = set()
    unique: list[str] = []
    for doc in documents:
        note_id = (getattr(doc, "metadata", None) or {}).get("note_id")
        if note_id and note_id not in seen:
            seen.add(note_id)
            unique.append(note_id)
    return unique


def _recent_window_days(days: int) -> int:
    """把「往前看几天」夹到合法区间。

    单独抽出来是为了能测：边界算错不会有任何报错，只会安静地少几天或多几天。
    下界 1（今天当天），上界 3650（十年）—— 再大就不是「最近」了，
    而且会让一次查询扫全表。
    """
    return max(1, min(int(days), 3650))


#: 每日总结里每条笔记最多带多少字正文。150 字够交代「写了什么、结论是什么」，
#: 再多就会让模型开始复述原文 —— 总结变成摘要，读起来比笔记还长。
_SUMMARY_EXCERPT_CHARS = 150

#: 每日总结最多列多少篇。一天写 30 篇的情况不存在，但改脚本批量导入会造出来。
_SUMMARY_MAX_NOTES = 15


def _summary_excerpt(text: str, limit: int = _SUMMARY_EXCERPT_CHARS) -> str:
    """把笔记正文压成一行，喂给总结模型。

    🔴 为什么不能只给标题：提示词要求「不要逐条罗列」，但材料里只有标题时，
    模型能做的只有复述标题 —— 生成出来是「今天写了《XX》《YY》」这种目录，
    读了对今天没有任何回忆价值。2026-11-16 用户说的「总结模板不完善」就是这个。

    只剥标记、不做摘要：这里不该调第二次模型（一次总结已经够慢），
    截断交给 `limit`，语义浓缩交给真正写总结的那一步。
    """
    # 高亮标签必须先剥：下面的字符类只删 `<>`，会把 mark / class="note-mark"
    # 这些词当正文留下来（"mark class=note-mark 重点 /mark"）
    cleaned = strip_highlight_tags(text or "")
    cleaned = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", cleaned)   # 图片整段丢掉
    cleaned = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cleaned)   # 链接只留文字
    cleaned = re.sub(r"[`*_>#|~-]+", " ", cleaned)               # markdown 标记
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit].rstrip() + "…"


class NoteService:
    """
    笔记服务 —— 单例模式（模块级实例 note_service）。

    职责：
    - 笔记 CRUD（MySQL 存储）
    - 向量双写（ChromaDB notes_collection）
    - 异步自动标签生成（LLM 后台任务）
    """

    def __init__(self, embed_model=None):
        """
        初始化 ChromaDB 笔记集合。复用现有 persist_directory 但使用独立 collection。
        :param embed_model: 嵌入模型实例（后台初始化完成后传入）
        """
        persist_dir = get_abstract_path(chroma_config['persist_directory'])
        # 🔴 必须持有引用：语义合并要用它算相邻块相似度，而 `Chroma` 只拿它做
        # 写入时的 embedding_function、不对外暴露。漏了这一句 → 语义合并静默不生效
        # （实测踩过：块数停在纯细切的 388 块、最长块 150，一眼可辨）。
        self._embed_model = embed_model
        self._notes_store = Chroma(
            collection_name=NOTES_COLLECTION_NAME,
            embedding_function=embed_model,
            persist_directory=persist_dir,
        )

    @property
    def notes_store(self):
        return self._notes_store

    def _doc_to_response(self, note: Note) -> NoteResponse:
        """
        将 SQLAlchemy ORM 对象转换为 Pydantic 响应模型。
        """
        return NoteResponse(
            id=note.id,
            user_id=note.user_id,
            title=note.title,
            content=note.content,
            tags=note.tags if note.tags else None,
            category=note.category,
            is_pinned=note.is_pinned if note.is_pinned else False,
            note_type=note.note_type or "note",
            plan_date=note.plan_date.isoformat() if note.plan_date else None,
            plan_done=bool(note.plan_done),
            # TIME 列表直接用 "HH:MM"（前端 <input type="time"> 也吃这个格式）
            plan_start=note.plan_start.strftime("%H:%M") if note.plan_start else None,
            # 现算，不读 plan_end（那一列已废弃，历史值和 duration 可能打架）
            plan_end=_fmt_minutes(_plan_end_minutes(note)),
            plan_priority=note.plan_priority or "normal",
            plan_duration=note.plan_duration,
            plan_break=note.plan_break or 0,
            plan_deferred_from=(
                note.plan_deferred_from.isoformat() if note.plan_deferred_from else None
            ),
            plan_order=note.plan_order,
            plan_remind=bool(note.plan_remind),
            plan_remind_at=(
                note.plan_remind_at.strftime("%H:%M") if note.plan_remind_at else None
            ),
            plan_reminded_at=(
                note.plan_reminded_at.isoformat() if note.plan_reminded_at else None
            ),
            # 历史行若因迁移细节拿到 NULL，按「不展示」处理 —— 与新默认值一致。
            # getattr 兜底：这个函数也被若干「瘦对象」（测试替身）调用，
            # 老对象没有这个新字段时不能直接抛 AttributeError。
            plan_in_note=bool(getattr(note, "plan_in_note", False)),
            last_opened_at=note.last_opened_at.isoformat() if note.last_opened_at else None,
            # 历史行若因迁移细节拿到 NULL，按「不参与」处理 —— 必须和新默认值一致。
            # 原来反着来（NULL 当 True），那是「宁可多复习一篇」的时代；现在默认关，
            # 再把 NULL 当 True 会出现「列表说没开、回顾页却在推」的自相矛盾。
            review_enabled=bool(note.review_enabled) if note.review_enabled is not None else False,
            review_question_count=note.review_question_count,
            # 回收站页面靠它算「删了多久、还剩几天」，正常笔记一律为 None
            deleted_at=note.deleted_at.isoformat() if note.deleted_at else None,
            indexing=is_note_indexing(note.id),
            created_at=str(note.created_at) if note.created_at else None,
            updated_at=str(note.updated_at) if note.updated_at else None,
        )

    def _write_note_vectors(self, user_id: str, note_id: str, title: str, content: str) -> int:
        """
        把一篇笔记写成**多块向量**（同步执行，由 `asyncio.to_thread` 调用）

        先按 `note_id` 清掉旧块再写：块数变少时（如 5 块 → 3 块）能删掉多余的
        孤儿向量 —— 否则它们会永远留在库里，参与检索却不对应任何现存内容。

        :return: 实际写入的块数
        """
        # 细切 150 → 语义合并（阈值 / 上限取 note_chunker 的常量）。
        # 🔴 传 `embed_fn` 是语义合并生效的唯一开关 —— 不传会静默退回纯字符切分。
        # 内核要批量签名，这里把单条 `embed_query` 包一层；
        # 拿不到模型时 `_embed_batch` 返回 None → 自动降级为纯细切。
        embed_fn = self._embed_batch if getattr(self, "_embed_model", None) is not None else None
        chunks = chunk_note(sanitize_content(content), embed_fn=embed_fn)
        self._notes_store.delete(where={"note_id": note_id})
        if not chunks:
            return 0

        metadatas = [
            {
                "user_id": user_id,
                "note_id": note_id,
                "doc_type": "note",
                "title": title,
                "chunk_index": index,
                "chunk_count": len(chunks),
            }
            for index in range(len(chunks))
        ]
        ids = [f"{note_id}__c{index}" for index in range(len(chunks))]

        # ---- 项 3a：标题进 embedding，但 **page_content 保持纯正文** ----
        # 走底层 `upsert` 而非 `add_documents`：后者会无条件用 `page_content` 重算向量，
        # 没有「向量用标题、原文用正文」的口子（`langchain_chroma` 1.x 无 `add_embeddings`）。
        if should_embed_title(title, NOTE_EMBED_TITLE):
            embed_texts = [build_embed_text(title, chunk) for chunk in chunks]
            vectors = self._embed_batch(embed_texts)
            # 🔴 拿不到向量时**退回 `add_documents`**（旧行为），而不是抛异常或写空向量：
            # 写入失败会留下「笔记已在MySQL、向量没写」的不一致状态。
            # 退回后该篇笔记的向量口径与旧链路一致，不会出现半篇带标题半篇不带。
            if vectors:
                self._notes_store._collection.upsert(
                    ids=ids,
                    embeddings=vectors,
                    metadatas=metadatas,
                    documents=chunks,
                )
                return len(chunks)

        documents = [
            Document(page_content=chunk, metadata=meta)
            for chunk, meta in zip(chunks, metadatas)
        ]
        self._notes_store.add_documents(documents, ids=ids)
        return len(chunks)

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        """批量向量化，供切分内核算相邻块相似度。

        🔴 内核要求签名 ``(list[str]) -> list[list[float]]``（批量），
        所以这里必须走 `embed_documents` 的批量口，**不能逐条 `embed_query`**：
        语义合并阶段每对相邻块都要回调一次，一篇 2000 字笔记能触发几十次，
        逐条就是几十次 HTTP 往返 —— 实测一次保存要 30~75 秒（2026-11-12 修）。
        `DashScopeEmbeddingsWrapper.embed_documents` 内部已按 10 条一批合并请求，
        且与 `embed_query` 对同一文本输出完全一致（余弦 1.00000000，已实测）。

        ⚠️ 用 `getattr` 而非直接访问：拿不到模型时**返回 None**，
        让调用方退回「纯细切」这条退路，而不是抛异常把整个建笔记请求打断
        （笔记正文已经落库 MySQL 了，为切分失败而报错会留下不一致状态）。
        """
        model = getattr(self, "_embed_model", None)
        if model is None:
            return None
        return model.embed_documents(texts)

    def _spawn_vectorize(self, note_id: str, user_id: str, title: str, content: str) -> None:
        """启动后台向量化，并登记「索引中」状态。

        登记必须在 `_spawn` **之前**同步完成：`create_task` 只是把协程排进队列，
        等这一轮事件循环跑到时 `create_note` 早就 return 了，晚一步登记就等于没登记。

        ⚠️ 不因 `_embed_model` 为空就跳过：`_write_note_vectors` 在拿不到模型时
        会退回纯字符切分，向量照样写库 —— 早退会让这些环境彻底没有索引。
        """
        _INDEXING_NOTES[note_id] = _INDEXING_NOTES.get(note_id, 0) + 1
        task = _spawn(self._vectorize_note(note_id, user_id, title, content))
        # fake _spawn（测试桩）可能返回 None —— 不能因为拿不到回调就抛异常
        if task is not None and hasattr(task, "add_done_callback"):
            task.add_done_callback(lambda _t: _release_indexing(note_id))

    async def _vectorize_note(self, note_id: str, user_id: str, title: str, content: str) -> None:
        """后台向量化一篇笔记（不阻塞建/改笔记的响应）。

        🔴 为什么必须放到后台（2026-11-12）：切块要对相邻块逐对算相似度，
        走的是远程 embedding，一篇 2000 字笔记实测 30~75 秒。此前 `create_note`
        用 `await` 等它，而前端 axios 超时是 30 秒 —— 后端已经 commit、前端收到
        超时报「保存失败」；用户重试就又多一条，同一篇笔记能堆出四五条重复。

        🔴 为什么写之前要回查正文：后台任务天然乱序，连续保存两次时先发的可能
        后完成，把旧正文的向量盖在新正文上；笔记被删掉后到达，还会留下检索得到、
        正文却不存在的孤儿块。用「库里当前的正文」做最终判据，不一致就直接让位。
        """
        try:
            async with AsyncSessionLocal() as session:
                row = (await session.execute(
                    select(
                        Note.content, Note.deleted_at, Note.note_type, Note.plan_in_note
                    ).where(Note.id == note_id)
                )).first()
            if row is None:
                logger.info(f"【笔记向量化】note_id={note_id} 已删除，跳过")
                return
            current, trashed, note_type, plan_in_note = row
            if trashed is not None:
                # 软删后到达的任务：不能把向量写回去，否则已删笔记还能被检索到
                logger.info(f"【笔记向量化】note_id={note_id} 在回收站里，跳过")
                return
            if note_type == "plan" and not plan_in_note:
                # 开关在这期间被关掉（或从来就没开）：不能写。
                # 否则会出现「笔记列表看不到、检索却搜得到」的孤儿向量。
                logger.info(f"【笔记向量化】note_id={note_id} 计划未开启笔记展示，跳过")
                return
            if current != content:
                logger.info(f"【笔记向量化】note_id={note_id} 正文已更新，跳过过期任务")
                return
            chunk_count = await asyncio.to_thread(
                self._write_note_vectors, user_id, note_id, title, content
            )
            logger.info(f"【笔记向量化】note_id={note_id} 写入 {chunk_count} 块")
        except Exception as e:
            logger.error(f"笔记向量化失败 note_id={note_id}: {e}")

    @staticmethod
    def _invalidate_search_cache(user_id: str, reason: str) -> None:
        """写操作后清掉这个用户的检索缓存。

        🔴 不清的后果很具体：用户刚写完一篇笔记，紧接着问「我刚记的那篇」，
        命中 5 分钟前的旧结果 ⇒ 回答「资料里没有」。这比慢几秒糟得多。

        失败只记日志：缓存是优化，不能因为它坏掉就让写操作报错。
        """
        try:
            from app.rag.search_cache import invalidate

            invalidate(user_id, reason)
        except Exception as e:
            logger.error(f"清理检索缓存失败 reason={reason}: {e}")

    async def create_note(self, db: AsyncSession, user_id: str, payload: NoteCreate) -> NoteResponse:
        """
        创建笔记：
        1. MySQL 写入笔记（若用户提供了 tags/category 直接写入）
        2. ChromaDB 写入向量
        3. 立即返回笔记 ID
        4. 若用户未提供 tags/category，后台异步任务自动生成
        """
        note_id = str(uuid.uuid4())
        if payload.review_enabled is None:
            # 没显式传开关 → 按用户的默认规则定。惰性导入避开模块级循环。
            from app.services.review_service import review_service as _review_service

            enabled = await _review_service.default_review_enabled(
                db, user_id, payload.title, payload.category, payload.tags
            )
            review_source = "rule"
        else:
            enabled = payload.review_enabled
            review_source = "manual"

        note = Note(
            id=note_id,
            user_id=user_id,
            title=payload.title,
            content=payload.content,
            tags=payload.tags,
            category=payload.category,
            # 显式写死：ORM 的 default 只在「不传该字段」时生效，
            # 显式传能保证任何调用路径都不会漏掉这个判据
            note_type="note",
            review_enabled=enabled,
            review_source=review_source,
            review_question_count=payload.review_question_count,
        )
        db.add(note)
        await db.commit()
        await db.refresh(note)
        self._invalidate_search_cache(user_id, "create_note")

        # 向量化写入 ChromaDB：按段/句切块，让每个子主题各自拥有向量
        # （为什么要切块、参数怎么定的，见 app/rag/note_chunker.py 与 docs/archive/note-chunking-plan.md）
        # 🔴 放后台：正文此刻已 commit，向量化慢不该拖住响应（见 _vectorize_note）
        self._spawn_vectorize(note_id, user_id, payload.title, payload.content)

        # 🔴 打标签与排复习是两件无关的事，必须分别调起（2026-11-05）。
        # 此前两者捆在 `_auto_tag_and_review` 一个任务里，且还有一道
        # `if not user_provided_meta` 的闸门 —— 结果是：
        #   ① 打标签失败（如 prompt 文件权限错误）→ 回顾记录也不建；
        #   ② 用户创建时自己选了分类 → 整个任务跳过 → 同样不建。
        # 实测 52 篇笔记只有 2 条 review_records，就是这么来的。
        # 🔴 按字段独立判断（2026-11-15）：此前是「tags 或 category 任一非空
        # 就整段跳过」，于是用户填了标签 → 分类永远不生成；选了分类 →
        # 标签永远为空。两个字段由两次判断各自负责。
        need_tags = not payload.tags
        need_category = not payload.category
        if need_tags or need_category:
            _spawn(self._auto_tag(
                note_id, user_id, payload.content,
                need_tags=need_tags, need_category=need_category,
            ))
        # 回顾记录无条件补建（只要正文非空），不看标签是否生成
        if (payload.content or "").strip():
            _spawn(self._ensure_review_record(note_id, user_id, note.created_at))

        return self._doc_to_response(note)

    async def update_note(self, db: AsyncSession, note_id: str, user_id: str, payload: NoteUpdate) -> NoteResponse | None:
        """
        更新笔记：
        1. 更新 MySQL 中的 title/content/category/tags
        2. 如果 content 变更，删除旧向量并写入新向量（**计划除外**）
        """
        stmt = select(Note).where(Note.id == note_id, Note.user_id == user_id, not_deleted())
        result = await db.execute(stmt)
        note = result.scalar_one_or_none()
        if not note:
            return None

        content_changed = payload.content is not None
        # 🔴 计划的向量写入由 `plan_in_note` 决定（2026-11-29 放开）：
        #    - 开关关着：不写。待办进 notes_collection 会被检索出来当知识答，
        #      比如问「Redis 一致性怎么保证」命中「周五前把 Redis 扩容」。
        #    - 开关打开：当成笔记写。用户在计划里写了正文并主动标记「也在笔记里显示」，
        #      那它就该和笔记一样能被搜到。
        is_plan = note.note_type == "plan"
        was_in_note = bool(note.plan_in_note) if is_plan else False

        # 判断「真的变了」要在赋值之前：前端每次保存都发全量正文，
        # 只看 payload 是否为 None 会把「只改分类」也算成正文变更
        title_changed = payload.title is not None and payload.title != note.title
        content_differs = payload.content is not None and payload.content != note.content

        if payload.title is not None:
            note.title = payload.title
        if payload.content is not None:
            note.content = payload.content
        if payload.category is not None:
            note.category = payload.category
        if payload.tags is not None:
            note.tags = payload.tags
        if payload.is_pinned is not None:
            note.is_pinned = payload.is_pinned
        # 计划专属开关：是否同时出现在笔记列表。这里也放行，
        # 是因为编辑器页与计划行改的是同一行数据，两条入口都要能拨这个开关。
        if payload.plan_in_note is not None and note.note_type == "plan":
            note.plan_in_note = payload.plan_in_note

        # 复习开关：只改字段不够 —— 关掉时那条 review_record 还在，
        # 它照样会出现在「今日回顾」里，用户会以为开关没生效。
        review_toggled: bool | None = None
        if payload.review_enabled is not None and bool(note.review_enabled) != payload.review_enabled:
            note.review_enabled = payload.review_enabled
            # 前端每次保存都会带上 review_enabled，只有**值真的变了**才算用户手动改过。
            # 否则「保存正文」也会把它标成 manual，规则就不再对这篇生效。
            note.review_source = "manual"
            review_toggled = payload.review_enabled
        # 用 model_fields_set 区分「没传」和「传了 null」：
        # 后者是用户想改回「跟随全局默认」，不能当成不修改。
        if "review_question_count" in payload.model_fields_set:
            note.review_question_count = payload.review_question_count

        await db.commit()
        await db.refresh(note)
        # 只有正文/标题真的变了才影响检索结果；改分类、改置顶不必清
        if content_differs or title_changed:
            self._invalidate_search_cache(user_id, "update_note")

        if review_toggled is False:
            await db.execute(
                delete(ReviewRecord).where(
                    ReviewRecord.note_id == note_id,
                    ReviewRecord.user_id == user_id,
                )
            )
            await db.commit()
            logger.info(f"【复习开关】关闭 note_id={note_id}，已移除回顾记录")
        elif review_toggled is True:
            # 重新打开：补建记录（幂等，已有则跳过）
            _spawn(self._ensure_review_record(note_id, user_id, note.created_at))
            logger.info(f"【复习开关】打开 note_id={note_id}，已排队补建回顾记录")

        # 向量：内容变了就重写（清除旧块内含在 _write_note_vectors 里，
        # 块数变少时不会留下孤儿向量）。计划的入口由 `plan_in_note` 把着 ——
        # 关着不写（待办不进检索），开着才当成笔记写。
        # 🔴 放后台：保存一篇长笔记不该卡住 30 秒以上（见 _vectorize_note）
        now_in_note = bool(note.plan_in_note) if is_plan else False
        if content_changed and (not is_plan or now_in_note):
            self._spawn_vectorize(note_id, user_id, note.title, note.content)
        elif was_in_note and not now_in_note:
            # 刚关掉开关：向量必须一起删，否则笔记列表看不到、检索却照样搜得到
            _spawn(self._drop_note_vectors(note_id))
            self._invalidate_search_cache(user_id, "plan_in_note_off")

        return self._doc_to_response(note)

    async def _drop_note_vectors(self, note_id: str) -> None:
        """删掉一篇笔记在 ChromaDB 里的所有块（软删、物理删、清空回收站共用）"""
        try:
            await asyncio.to_thread(
                lambda: self._notes_store.delete(where={"note_id": note_id})
            )
        except Exception as e:
            logger.error(f"删除笔记向量失败 note_id={note_id}: {e}")

    async def delete_note(self, db: AsyncSession, note_id: str, user_id: str) -> bool:
        """把一篇笔记**移入回收站**（软删，2026-11-12）。

        🔴 不再物理删除：删错了找不回来，是最伤的一类误操作。
        真正抹掉数据只发生在回收站的「彻底删除 / 清空」里，由用户明确点。

        🔴 向量必须当场删：软删只改 MySQL，Chroma 里还留着块的话，
        语义搜索会继续把它检索出来 —— 用户会看到一篇"已经删了"的笔记。

        🔴 `review_records` **保留**：恢复后原来的复习进度还在。
        代价是回顾侧必须排掉 `deleted_at` 非空的行，否则会给已删笔记出题。
        """
        stmt = select(Note).where(Note.id == note_id, Note.user_id == user_id, not_deleted())
        result = await db.execute(stmt)
        note = result.scalar_one_or_none()
        if not note:
            return False

        note.deleted_at = datetime.now()
        await db.commit()

        await self._drop_note_vectors(note_id)
        await self._purge_memory_of_note(db, user_id, note_id)
        self._invalidate_search_cache(user_id, "delete_note")
        # 删除动作也是清理时机：别让回收站无限增长
        await self.purge_expired(db, user_id)
        return True

    async def _purge_memory_of_note(self, db: AsyncSession, user_id: str, note_id: str) -> None:
        """血缘清理：这篇笔记没了，引用它作证据的记忆也要失效。

        🔴 为什么要在这里做，而不是等审计发现：
        审计是**事后**的（高易变优先、按批抽样），一条记忆可能带着失效证据
        再被反复召回很多天。删除时顺手处理才是当场止损。

        🔴 失败只记日志，绝不影响删除本身 —— 笔记删除是主操作，
        记忆清理是附带动作，不能因为它报错让用户删不掉笔记。
        """
        try:
            from app.services.memory_service import memory_service
            hit = await memory_service.purge_by_source(db, user_id, "note", note_id)
            if hit:
                logger.info(f"【记忆血缘】note_id={note_id[:8]} 关联记忆 {hit} 条已标记失效")
        except Exception as e:
            logger.error(f"记忆血缘清理失败（不影响删除） note_id={note_id}: {e}")

    # ------------------------------------------------------------------
    # 回收站（2026-11-12）
    # ------------------------------------------------------------------

    async def list_trash(
        self, db: AsyncSession, user_id: str, page: int = 1, page_size: int = 20
    ) -> tuple[list[NoteResponse], int]:
        """回收站列表（笔记 + 碎片，按删除时间倒序）。

        🔴 顺手清掉超过保留期的笔记：不引入定时任务，打开回收站就是清理时机。
        """
        await self.purge_expired(db, user_id)

        conditions = [Note.user_id == user_id, Note.deleted_at.is_not(None)]
        total = (await db.execute(
            select(func.count(Note.id)).where(*conditions)
        )).scalar() or 0

        rows = (await db.execute(
            select(Note)
            .where(*conditions)
            .order_by(Note.deleted_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )).scalars().all()

        return [self._doc_to_response(n) for n in rows], total

    async def get_trashed_note(
        self, db: AsyncSession, note_id: str, user_id: str
    ) -> NoteResponse | None:
        """取回收站里的单篇（恢复前预览用；正常入口看不到它）"""
        stmt = select(Note).where(
            Note.id == note_id, Note.user_id == user_id, Note.deleted_at.is_not(None)
        )
        note = (await db.execute(stmt)).scalar_one_or_none()
        return self._doc_to_response(note) if note else None

    async def restore_note(self, db: AsyncSession, note_id: str, user_id: str) -> bool:
        """从回收站恢复一篇笔记。

        🔴 必须重写向量：软删时已经把它从 Chroma 删掉了，不补回来这篇
        恢复后永远搜不到（列表里有、语义检索没有，很难排查）。
        """
        stmt = select(Note).where(
            Note.id == note_id, Note.user_id == user_id, Note.deleted_at.is_not(None)
        )
        note = (await db.execute(stmt)).scalar_one_or_none()
        if not note:
            return False

        note.deleted_at = None
        await db.commit()

        # 只有真正的笔记有向量；碎片本来就没写过
        if (note.note_type or "note") == "note" and (note.content or "").strip():
            self._spawn_vectorize(note.id, user_id, note.title, note.content)

        # 反向激活：删它时被连带标失效的记忆，现在跟着回来
        await self._reactivate_memory_of_note(db, user_id, note_id)
        self._invalidate_search_cache(user_id, "restore_note")
        return True

    async def _reactivate_memory_of_note(self, db: AsyncSession, user_id: str, note_id: str) -> None:
        """恢复笔记时把因它失效的记忆拉回 active。失败不影响恢复。"""
        try:
            from app.services.memory_service import memory_service
            hit = await memory_service.reactivate_by_source(db, user_id, "note", [note_id])
            if hit:
                logger.info(f"【记忆血缘】note_id={note_id[:8]} 恢复 → {hit} 条记忆回到 active")
        except Exception as e:
            logger.error(f"记忆反向激活失败（不影响恢复） note_id={note_id}: {e}")

    async def purge_note(self, db: AsyncSession, note_id: str, user_id: str) -> bool:
        """彻底删除一篇（只允许对回收站里的执行，物理删除不可恢复）"""
        stmt = select(Note).where(
            Note.id == note_id, Note.user_id == user_id, Note.deleted_at.is_not(None)
        )
        note = (await db.execute(stmt)).scalar_one_or_none()
        if not note:
            return False

        # review_records 走 FK CASCADE 一起清掉
        await db.execute(delete(Note).where(Note.id == note_id, Note.user_id == user_id))
        await db.commit()

        await self._drop_note_vectors(note_id)
        self._invalidate_search_cache(user_id, "purge_note")
        return True

    async def purge_all(self, db: AsyncSession, user_id: str) -> int:
        """清空回收站，返回真正删掉的数量"""
        ids = [
            row[0] for row in (await db.execute(
                select(Note.id).where(
                    Note.user_id == user_id, Note.deleted_at.is_not(None)
                )
            )).all()
        ]
        if not ids:
            return 0

        await db.execute(delete(Note).where(Note.id.in_(ids), Note.user_id == user_id))
        await db.commit()

        for nid in ids:
            await self._drop_note_vectors(nid)
        self._invalidate_search_cache(user_id, "purge_all")
        return len(ids)

    async def purge_expired(
        self, db: AsyncSession, user_id: str | None = None, days: int | None = None
    ) -> int:
        """清掉超过保留期的回收站笔记（惰性，由 list_trash / 删除动作触发）。"""
        keep_days = days or TRASH_RETENTION_DAYS
        cutoff = datetime.now() - timedelta(days=keep_days)

        conditions = [Note.deleted_at.is_not(None), Note.deleted_at < cutoff]
        if user_id:
            conditions.append(Note.user_id == user_id)

        ids = [
            row[0] for row in (await db.execute(select(Note.id).where(*conditions))).all()
        ]
        if not ids:
            return 0

        await db.execute(delete(Note).where(Note.id.in_(ids)))
        await db.commit()

        # 向量清理丢后台：打开回收站不该因为顺手清几十篇而卡住
        for nid in ids:
            _spawn(self._drop_note_vectors(nid))

        logger.info(f"【回收站】清理超过 {keep_days} 天的笔记 {len(ids)} 篇")
        return len(ids)

    async def get_note(self, db: AsyncSession, note_id: str, user_id: str) -> NoteResponse | None:
        """
        根据笔记 ID 和用户 ID 获取笔记详情。

        ⚠️ 回收站里的笔记取不到：直接访问 `/notes/<id>` 会 404，
        要看得走 `get_trashed_note`（回收站自己的入口）。
        """
        stmt = select(Note).where(Note.id == note_id, Note.user_id == user_id, not_deleted())
        result = await db.execute(stmt)
        note = result.scalar_one_or_none()
        if not note:
            return None
        return self._doc_to_response(note)

    async def list_notes(
        self,
        db: AsyncSession,
        user_id: str,
        page: int = 1,
        page_size: int = 20,
        category: str | None = None,
        tag: str | None = None,
        sort_by: str = "updated_at",
    ) -> tuple[list[NoteResponse], int]:
        """
        分页查询笔记列表，支持按分类 / 标签筛选和排序。

        🔴 标签过滤必须在 SQL 里做（2026-11-15）。此前是「先分页再内存过滤」，
        选中一个标签后第一页经常只剩两三条，`total` 却还是全量 —— 翻页对不上，
        「共 N 篇」也是错的。
        """
        conditions = [
            Note.user_id == user_id,
            # 笔记 + 用户主动标记「也在笔记里显示」的计划。
            # 计划与笔记共用一行数据：同一篇在两个入口点进去都是它，
            # 不存在「两份内容要同步」。可见范围见 visible_in_note_list()。
            visible_in_note_list(),
            not_deleted(),
        ]
        if category:
            conditions.append(Note.category == category)
        if tag:
            # JSON_CONTAINS 是精确匹配数组元素，不能退化成 LIKE：
            # 「RAG」会误命中「RAG 检索」，那样筛选结果没法解释
            conditions.append(
                func.json_contains(Note.tags, json.dumps(tag, ensure_ascii=False))
            )

        # 先查总数
        count_stmt = select(func.count(Note.id)).where(*conditions)
        result = await db.execute(count_stmt)
        total = result.scalar() or 0

        sort_column = {
            "updated_at": Note.updated_at,
            "created_at": Note.created_at,
            "title": Note.title,
        }.get(sort_by, Note.updated_at)

        if sort_by == "title":
            order = sort_column.asc()
        else:
            order = sort_column.desc()

        # 分页查询，置顶优先 + 指定排序
        stmt = (
            select(Note)
            .where(*conditions)
            .order_by(Note.is_pinned.desc(), order)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        result = await db.execute(stmt)
        notes = result.scalars().all()

        note_list = [self._doc_to_response(n) for n in notes]

        return note_list, total

    # ------------------------------------------------------------------
    # 计划：与笔记共用 notes 表，靠 note_type='plan' 区分
    # ------------------------------------------------------------------

    async def create_plan(self, db: AsyncSession, user_id: str, payload: PlanCreate) -> NoteResponse:
        """创建一条计划。

        🔴 **默认不写向量库**：计划是「当天要做的事」，不是知识。一旦进 Chroma，
        问「Redis 一致性怎么保证」就可能检索出「周五前把 Redis 扩容」，
        拿待办当知识依据回答。

        例外（2026-11-29 放开）：用户把这条计划的「笔记列表」开关拨到显示后，
        它就被当成笔记写进向量库 —— 那是用户明确说「这是笔记」的信号。
        新建时开关恒为关（`PlanCreate` 不收这个字段），所以这里仍然不需要向量处理。
        """
        start = _parse_clock(payload.start)
        plan_date = payload.plan_date or date.today()
        # 新条目排到当天末尾（2026-11-27）：顺序由 plan_order 主导，
        # 新建不该插到别人中间，也不该因为「没填时间」就被排到最前面。
        max_order = (await db.execute(
            select(func.max(Note.plan_order)).where(
                Note.user_id == user_id,
                Note.note_type == "plan",
                Note.plan_date == plan_date,
            )
        )).scalar()
        remind_at = _parse_clock(payload.remind_at)
        # 兜底：开了提醒但既没有独立时刻、也没有开始时间 → 关掉。
        # 否则它永远不响（调度器算不出时刻），用户还以为设好了。
        remind = bool(payload.remind) and (remind_at is not None or start is not None)
        plan = Note(
            id=str(uuid.uuid4()),
            user_id=user_id,
            title=(payload.title or "").strip() or "未命名计划",
            content=payload.content or "",
            note_type="plan",
            plan_date=plan_date,
            plan_done=False,
            plan_start=start,
            # 🔴 不再写 plan_end：结束时刻永远由 start + duration 现算。
            #    两处都存的话，改了时长忘了改结束，一天里两条计划就重叠了，而且不报错。
            plan_end=None,
            plan_duration=_duration_from_range(start, _parse_clock(payload.end), payload.duration),
            plan_break=max(0, payload.break_min or 0),
            plan_priority=payload.priority or "normal",
            plan_order=(max_order + 1) if max_order is not None else 0,
            # 提醒时刻独立存；留空时运行时回退 plan_start ——
            # 用户后来改了开始时间，提醒跟着走，而不是停在旧时刻上。
            plan_remind=remind,
            plan_remind_at=remind_at,
        )
        db.add(plan)
        await db.commit()
        await db.refresh(plan)
        return self._doc_to_response(plan)

    async def list_plans(
        self,
        db: AsyncSession,
        user_id: str,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> list[NoteResponse]:
        """按日期区间取计划。

        默认窗口 = 今天前 30 天 ~ 今天后 60 天：能回看上月、也能提前排两个月，
        又不会因为攒了几年而一次拖全表。
        """
        today = date.today()
        if date_from is None:
            date_from = today - timedelta(days=30)
        if date_to is None:
            date_to = today + timedelta(days=60)

        stmt = (
            select(Note)
            .where(
                Note.user_id == user_id,
                Note.note_type == "plan",
                Note.plan_date.isnot(None),
                Note.plan_date >= date_from,
                Note.plan_date <= date_to,
            )
            # 同日：未完成在前 → 手动顺序 → 有具体时间的按时间升序 → 再按创建先后。
            # 🔴 `plan_order IS NULL` 必须先排（2026-11-27）：老数据没有顺序，
            #    整段回退到 plan_start 排序，行为和改前完全一致。
            # 🔴 `plan_start IS NULL` 同样要先排：MySQL 里 NULL 最小，不显式处理
            #    会让「没定时间」的条目全部跑到「九点开会」前面。
            .order_by(
                Note.plan_date.asc(),
                Note.plan_done.asc(),
                Note.plan_order.is_(None).asc(),
                Note.plan_order.asc(),
                Note.plan_start.is_(None).asc(),
                Note.plan_start.asc(),
                Note.created_at.asc(),
            )
        )
        plans = (await db.execute(stmt)).scalars().all()
        return [self._doc_to_response(p) for p in plans]

    async def update_plan(
        self, db: AsyncSession, plan_id: str, user_id: str, payload: PlanUpdate
    ) -> NoteResponse | None:
        """改标题 / 挪日期 / 勾完成。只认 `note_type='plan'`，笔记不会被误改。"""
        stmt = select(Note).where(
            Note.id == plan_id,
            Note.user_id == user_id,
            Note.note_type == "plan",
        )
        plan = (await db.execute(stmt)).scalar_one_or_none()
        if plan is None:
            return None

        # 笔记展示开关的状态流转要在赋值前记下来：
        # 开→关要删向量，关→开要补写，开着改正文/标题要重写。
        was_in_note = bool(plan.plan_in_note)
        body_changed = payload.content is not None and payload.content != plan.content
        next_title = (
            (payload.title.strip() or plan.title) if payload.title is not None else plan.title
        )
        title_changed = next_title != plan.title

        if payload.title is not None:
            plan.title = payload.title.strip() or plan.title
        if payload.content is not None:
            plan.content = payload.content
        if payload.plan_date is not None:
            plan.plan_date = payload.plan_date
        if payload.plan_done is not None:
            plan.plan_done = payload.plan_done
        if payload.start is not None:
            plan.plan_start = _parse_clock(payload.start)
        # 时长和结束时刻是同一件事的两种说法，落库只留时长（`duration=0` 表示清空）。
        # 注意用 `payload.duration is not None` 判断「这次要不要动」——
        # 传 0 也算动，只是动成 None。
        if payload.duration is not None or payload.end is not None:
            end = _parse_clock(payload.end) if payload.end is not None else None
            plan.plan_duration = _duration_from_range(plan.plan_start, end, payload.duration)
        if payload.break_min is not None:
            plan.plan_break = max(0, payload.break_min)
        if payload.priority is not None:
            plan.plan_priority = payload.priority
        # 提醒（2026-11-27）：重新打开时清掉「已提醒」标记，
        # 否则用户当天关掉再开，会因为 plan_reminded_at 有值而再也不响。
        if payload.remind is not None:
            plan.plan_remind = payload.remind
            if payload.remind:
                plan.plan_reminded_at = None
        if payload.remind_at is not None:
            # 空串 = 清空（回退 plan_start），和 start / duration 的既有约定一致
            plan.plan_remind_at = _parse_clock(payload.remind_at)

        # 是否同时作为笔记展示：只改标记，不动 note_type ——
        # 改了类型这篇就从计划页消失了，而用户要的是两边都能进。
        if payload.plan_in_note is not None:
            plan.plan_in_note = payload.plan_in_note

        # 兜底：开了提醒但既没有独立时刻、也没有开始时间 → 关掉，否则永远不响
        if plan.plan_remind and plan.plan_remind_at is None and plan.plan_start is None:
            plan.plan_remind = False

        await db.commit()
        await db.refresh(plan)

        # 向量同步（2026-11-29 放开）：开关拨到「显示」后，这篇计划就是笔记了，
        # 必须能被检索到，否则会出现「笔记列表看得到、搜不到」。
        now_in_note = bool(plan.plan_in_note)
        if now_in_note and (not was_in_note or body_changed or title_changed):
            # 新开启 / 正文变了 / 标题变了 → 写（或重写）。重写内含清旧块。
            self._spawn_vectorize(plan.id, user_id, plan.title, plan.content)
            self._invalidate_search_cache(user_id, "plan_in_note_on")
        elif was_in_note and not now_in_note:
            # 关掉：向量一起删，否则笔记列表看不到、检索却照样搜得到
            _spawn(self._drop_note_vectors(plan.id))
            self._invalidate_search_cache(user_id, "plan_in_note_off")

        return self._doc_to_response(plan)

    async def delete_plan(self, db: AsyncSession, plan_id: str, user_id: str) -> bool:
        stmt = select(Note).where(
            Note.id == plan_id,
            Note.user_id == user_id,
            Note.note_type == "plan",
        )
        plan = (await db.execute(stmt)).scalar_one_or_none()
        if plan is None:
            return False

        await db.delete(plan)
        await db.commit()
        # 计划是物理删除（不进回收站），向量必须跟着删 ——
        # 尤其开了「也在笔记里显示」的那些，不删就留下检索得到、正文不存在的孤儿块。
        _spawn(self._drop_note_vectors(plan_id))
        self._invalidate_search_cache(user_id, "delete_plan")
        return True

    async def schedule_plan(
        self,
        db: AsyncSession,
        user_id: str,
        plan_id: str,
        plan_date: date,
        after_id: str | None = None,
        before_id: str | None = None,
    ) -> NoteResponse | None:
        """把一条计划放到某一天的某个位置 —— **只改顺序，不动时间**。

        🔴 2026-11-27 重写。改前这里会按相邻计划推出一个具体开始时刻并落库，
        没设时长还补 30 分钟（因为列表按 `plan_start` 排序，不写时间松手就弹回）。
        用户明确要求「计划之间不要强制链接」：
        - 没定时间的，拖完还是没定；
        - 有时间的，不因为被拖就改；
        - 不会把后面那条往后推。

        顺序由 `plan_order` 承担；同一天整组重排成 0,1,2…，避免长期拖动攒出空洞。
        """
        stmt = select(Note).where(
            Note.id == plan_id,
            Note.user_id == user_id,
            Note.note_type == "plan",
        )
        plan = (await db.execute(stmt)).scalar_one_or_none()
        if plan is None:
            return None

        from_date = plan.plan_date
        plan.plan_date = plan_date

        # 目标日除自己以外的计划，顺序必须和列表一致，否则插入位置对不上
        others = (await db.execute(
            select(Note).where(
                Note.user_id == user_id,
                Note.note_type == "plan",
                Note.plan_date == plan_date,
                Note.id != plan_id,
            ).order_by(*self._plan_order_by())
        )).scalars().all()

        index = self._insert_index(others, after_id, before_id)
        ordered = list(others)
        ordered.insert(min(index, len(ordered)), plan)
        for i, item in enumerate(ordered):
            item.plan_order = i

        # 跨天拖动：源日也重排一次，把留下的空位补上（不影响正确性，只是更整齐）
        if from_date is not None and from_date != plan_date:
            siblings = (await db.execute(
                select(Note).where(
                    Note.user_id == user_id,
                    Note.note_type == "plan",
                    Note.plan_date == from_date,
                ).order_by(*self._plan_order_by())
            )).scalars().all()
            for i, item in enumerate(siblings):
                item.plan_order = i

        await db.commit()
        await db.refresh(plan)
        return self._doc_to_response(plan)

    async def reorder_by_time(
        self, db: AsyncSession, user_id: str, plan_date: date
    ) -> int:
        """把某一天的顺序按开始时间重排（前端「按时间重排」按钮）。

        没定时间的排最后；同一时刻按创建先后。返回重排条数。
        """
        rows = (await db.execute(
            select(Note).where(
                Note.user_id == user_id,
                Note.note_type == "plan",
                Note.plan_date == plan_date,
            ).order_by(
                Note.plan_done.asc(),
                Note.plan_start.is_(None).asc(),
                Note.plan_start.asc(),
                Note.created_at.asc(),
            )
        )).scalars().all()
        for i, item in enumerate(rows):
            item.plan_order = i
        await db.commit()
        return len(rows)

    async def due_plan_reminders(
        self,
        db: AsyncSession,
        user_id: str | None = None,
        now: datetime | None = None,
        window_hours: int = 12,
    ) -> list[dict]:
        """到点但还没提醒过的计划。

        判定时刻 = `plan_date` + (`plan_remind_at` 或 `plan_start`)。
        用户拍板「没开始时间也能开闹钟」，所以独立时刻优先、start 兜底；
        两者都为空的开启状态会在写入时被兜底关掉，这里再挡一次。

        只补 `window_hours` 内的：进程关了一周再打开，不该一次性弹十几条陈年提醒。
        `user_id=None` 供调度器扫全量；接口侧传当前用户。
        """
        now = now or datetime.now()
        conds = [
            Note.note_type == "plan",
            Note.plan_remind.is_(True),
            Note.plan_done.is_(False),
            Note.plan_reminded_at.is_(None),
            not_deleted(),
            # 只扫今天和昨天：更早的提醒已经失去意义
            Note.plan_date >= now.date() - timedelta(days=1),
            Note.plan_date <= now.date(),
        ]
        if user_id is not None:
            conds.append(Note.user_id == user_id)
        rows = (await db.execute(select(Note).where(*conds))).scalars().all()

        items: list[dict] = []
        for plan in rows:
            due = plan_remind_due(plan, now, window_hours)
            if due is None:
                continue
            items.append({
                "kind": "plan",
                "id": plan.id,
                "title": plan.title,
                "detail": due.strftime("%H:%M"),
                "plan_date": plan.plan_date.isoformat(),
            })
        # 越早到点的排前面
        items.sort(key=lambda x: (x["plan_date"], x["detail"]))
        return items

    async def mark_plan_reminded(self, db: AsyncSession, plan_ids: list[str]) -> None:
        """记下已提醒。只改 `plan_reminded_at`，不动其他字段。"""
        if not plan_ids:
            return
        await db.execute(
            update(Note)
            .where(Note.id.in_(plan_ids))
            .values(plan_reminded_at=datetime.now())
        )
        await db.commit()

    async def due_review_nudges(
        self,
        db: AsyncSession,
        now: datetime | None = None,
        limit: int = 3,
        idle_days: int = 14,
        cooldown_days: int = 7,
    ) -> list[dict]:
        """长期没碰过的笔记与碎片。

        口径（2026-11-27 拍板）：
        - 笔记：`last_opened_at` 为空时按 `created_at` 算，超过 14 天没打开；
        - 碎片：没有「打开」动作，按创建超过 14 天且仍是碎片算；
        - 同一条推过后 7 天内不再推；
        - 每天最多 3 条（调度器每次只取 3，配合 6 小时一次 = 一天最多 12，
          但同一批推完会写 `last_review_nudge_at`，实际不会无限刷）。

        🔴 只由调度器调用。用户手动进每日回顾不算「推送」。
        """
        now = now or datetime.now()
        idle_before = now - timedelta(days=idle_days)
        cooldown_before = now - timedelta(days=cooldown_days)
        # 最后一次「被用户看见」的时刻：打开过就按打开时间，没打开过按创建时间
        touched = func.coalesce(Note.last_opened_at, Note.created_at)

        rows = (await db.execute(
            select(Note)
            .where(
                or_(Note.note_type.is_(None), Note.note_type.in_(("note", "fragment"))),
                not_deleted(),
                Note.content != "",
                touched.isnot(None),
                touched <= idle_before,
                or_(
                    Note.last_review_nudge_at.is_(None),
                    Note.last_review_nudge_at <= cooldown_before,
                ),
            )
            .order_by(touched.asc())
            .limit(limit)
        )).scalars().all()

        return [
            {
                "kind": "review",
                "id": n.id,
                "title": n.title,
                "detail": "碎片，还没变成笔记" if n.note_type == "fragment" else "很久没打开了",
                "plan_date": None,
            }
            for n in rows
        ]

    async def mark_review_nudged(self, db: AsyncSession, note_ids: list[str]) -> None:
        if not note_ids:
            return
        await db.execute(
            update(Note)
            .where(Note.id.in_(note_ids))
            .values(last_review_nudge_at=datetime.now())
        )
        await db.commit()

    async def touch_opened(self, db: AsyncSession, note_id: str, user_id: str) -> bool:
        """记录「用户打开了这篇」。只认笔记与碎片，计划不算。

        由前端编辑器上报，Agent 内部读正文不走这里 ——
        否则模型每次检索都把 `last_opened_at` 刷新一遍，「长期没打开」永远不成立。
        """
        result = await db.execute(
            update(Note)
            .where(
                Note.id == note_id,
                Note.user_id == user_id,
                or_(Note.note_type.is_(None), Note.note_type.in_(("note", "fragment"))),
                not_deleted(),
            )
            .values(last_opened_at=datetime.now())
        )
        await db.commit()
        return (result.rowcount or 0) > 0

    @staticmethod
    def _plan_order_by():
        """计划列表的统一排序，`list_plans` / 拖动 / 重排三处必须一致。

        未完成在前 → 手动顺序（NULL 回退到时间）→ 时间 → 创建先后。
        """
        return (
            Note.plan_done.asc(),
            Note.plan_order.is_(None).asc(),
            Note.plan_order.asc(),
            Note.plan_start.is_(None).asc(),
            Note.plan_start.asc(),
            Note.created_at.asc(),
        )

    @staticmethod
    def _insert_index(others: list[Note], after_id: str | None, before_id: str | None) -> int:
        """把「插在哪条之后/之前」翻译成数组下标。

        锚点可能在拖动过程中被删了，也可能属于别的日期 —— 两种都退化为「放到末尾」，
        不报错：用户只是拖了一下，不该收到一个失败弹窗。
        """
        if after_id:
            for i, item in enumerate(others):
                if item.id == after_id:
                    return i + 1
        if before_id:
            for i, item in enumerate(others):
                if item.id == before_id:
                    return i
        return len(others)

    # ------------------------------------------------------------------
    # 日常任务规则（2026-11-07）：规则长期存在，每天/每周/每月生成一条普通计划
    # ------------------------------------------------------------------

    @staticmethod
    def _rule_hits(rule: PlanRule, day: date) -> bool:
        """这一天该不该为这条规则生成实例。纯函数，便于单测闰年/月末边界。"""
        if rule.repeat_type == "daily":
            return True
        if rule.repeat_type == "weekly":
            return rule.weekday is not None and day.weekday() == rule.weekday
        if rule.repeat_type == "monthly":
            # 31 号在 2 月落到 28/29 号。不这么处理的话，这条规则一年会漏两个月。
            last_day = calendar.monthrange(day.year, day.month)[1]
            return day.day == min(rule.day_of_month or 1, last_day)
        return False

    @staticmethod
    def _rule_to_response(rule: PlanRule) -> PlanRuleResponse:
        return PlanRuleResponse(
            id=rule.id,
            title=rule.title,
            content=rule.content or "",
            repeat_type=rule.repeat_type,
            weekday=rule.weekday,
            day_of_month=rule.day_of_month,
            start=rule.plan_start.strftime("%H:%M") if rule.plan_start else None,
            duration=rule.plan_duration,
            break_min=rule.plan_break or 0,
            priority=rule.priority or "normal",
            active=bool(rule.active),
            last_generated=rule.last_generated.isoformat() if rule.last_generated else None,
        )

    async def list_plan_rules(self, db: AsyncSession, user_id: str) -> list[PlanRuleResponse]:
        rows = (await db.execute(
            select(PlanRule).where(PlanRule.user_id == user_id).order_by(PlanRule.created_at.asc())
        )).scalars().all()
        return [self._rule_to_response(r) for r in rows]

    async def create_plan_rule(
        self, db: AsyncSession, user_id: str, payload: PlanRuleCreate
    ) -> PlanRuleResponse:
        rule = PlanRule(
            id=str(uuid.uuid4()),
            user_id=user_id,
            title=(payload.title or "").strip() or "未命名日常",
            content=payload.content or "",
            repeat_type=payload.repeat_type,
            weekday=payload.weekday,
            day_of_month=payload.day_of_month,
            plan_start=_parse_clock(payload.start),
            plan_duration=payload.duration if payload.duration and payload.duration > 0 else None,
            plan_break=max(0, payload.break_min or 0),
            priority=payload.priority or "normal",
            active=True,
            # 不预设 last_generated：今天命中就立即生成一条，用户刚建完就能看见效果。
            # 起点由 created_at 兜住，不会回补到规则建立之前的日子。
            last_generated=None,
        )
        db.add(rule)
        await db.commit()
        await db.refresh(rule)
        return self._rule_to_response(rule)

    async def update_plan_rule(
        self, db: AsyncSession, rule_id: str, user_id: str, payload: PlanRuleUpdate
    ) -> PlanRuleResponse | None:
        rule = (await db.execute(
            select(PlanRule).where(PlanRule.id == rule_id, PlanRule.user_id == user_id)
        )).scalar_one_or_none()
        if rule is None:
            return None

        if payload.title is not None:
            rule.title = payload.title.strip() or rule.title
        if payload.content is not None:
            rule.content = payload.content
        if payload.repeat_type is not None:
            rule.repeat_type = payload.repeat_type
        if payload.weekday is not None:
            rule.weekday = payload.weekday
        if payload.day_of_month is not None:
            rule.day_of_month = payload.day_of_month
        if payload.start is not None:
            rule.plan_start = _parse_clock(payload.start)
        if payload.duration is not None:
            rule.plan_duration = payload.duration if payload.duration > 0 else None
        if payload.break_min is not None:
            rule.plan_break = max(0, payload.break_min)
        if payload.priority is not None:
            rule.priority = payload.priority
        if payload.active is not None:
            rule.active = payload.active

        await db.commit()
        await db.refresh(rule)
        return self._rule_to_response(rule)

    async def delete_plan_rule(self, db: AsyncSession, rule_id: str, user_id: str) -> bool:
        rule = (await db.execute(
            select(PlanRule).where(PlanRule.id == rule_id, PlanRule.user_id == user_id)
        )).scalar_one_or_none()
        if rule is None:
            return False
        # 只删规则、不删已生成的实例：那些是真实发生过的安排，不该跟着规则一起消失
        await db.delete(rule)
        await db.commit()
        return True

    async def materialize_rules(
        self,
        db: AsyncSession,
        user_id: str,
        today: date | None = None,
        lookback_days: int = 7,
    ) -> int:
        """把日常规则生成成普通计划。打开计划页时调用，返回新建条数。

        🔴 幂等靠 `(plan_rule_id, plan_date)` 这一对，不是靠标题 —— 用户改过标题就失效了。
        回补窗口默认 7 天：补一个月会突然塞 30 条已过期的任务，除了制造焦虑没别的用。

        为什么在打开页面时触发而不是定时任务：桌面壳关掉就没有常驻进程，
        定时任务根本不会跑。页面打开时补生成，是这个形态下唯一可靠的时机。
        """
        today = today or date.today()
        window_start = today - timedelta(days=max(1, lookback_days) - 1)

        rules = (await db.execute(
            select(PlanRule).where(PlanRule.user_id == user_id, PlanRule.active.is_(True))
        )).scalars().all()
        if not rules:
            return 0

        # 已有实例一次性捞出来，别在 7 天 × N 条规则的循环里逐天打库
        existing = {
            (rule_id, day)
            for rule_id, day in (await db.execute(
                select(Note.plan_rule_id, Note.plan_date).where(
                    Note.user_id == user_id,
                    Note.plan_rule_id.in_([r.id for r in rules]),
                    Note.plan_date >= window_start,
                    Note.plan_date <= today,
                )
            )).all()
        }

        created = 0
        for rule in rules:
            begin = window_start
            if rule.last_generated:
                begin = max(begin, rule.last_generated + timedelta(days=1))
            if rule.created_at is not None:
                begin = max(begin, rule.created_at.date())
            if begin > today:
                continue

            cursor = begin
            while cursor <= today:
                if self._rule_hits(rule, cursor) and (rule.id, cursor) not in existing:
                    # 🔴 每条单独用 savepoint 包住：两个并发的 `GET /plans`
                    # （看板 + 归档）会同时走到这里，先查再插挡不住对方未提交的行。
                    # 撞上唯一索引 uq_notes_rule_date 就跳过这一条，不影响同批其他条目。
                    try:
                        async with db.begin_nested():
                            db.add(Note(
                                id=str(uuid.uuid4()),
                                user_id=user_id,
                                title=rule.title,
                                content=rule.content or "",
                                note_type="plan",
                                plan_date=cursor,
                                plan_done=False,
                                plan_start=rule.plan_start,
                                plan_end=None,
                                plan_duration=rule.plan_duration,
                                plan_break=rule.plan_break or 0,
                                plan_priority=rule.priority or "normal",
                                plan_rule_id=rule.id,
                                # 顺序留给用户：没手动排过的排在有 order 的条目后面，
                                # 同一批实例之间按时间排。拖一次就自动编号。
                                plan_order=None,
                            ))
                            await db.flush()
                        created += 1
                    except IntegrityError:
                        logger.info(
                            f"【日常任务】跳过已存在实例 rule={rule.id} date={cursor}（并发生成）"
                        )
                cursor += timedelta(days=1)

            rule.last_generated = today

        # 即使没生成新实例，last_generated 也要推进（比如规则是「每周一」而今天是周三）
        await db.commit()
        if created:
            logger.info(f"【日常任务】为 {len(rules)} 条规则生成 {created} 条计划实例")
        return created

    # ------------------------------------------------------------------
    # 碎片：随手记的一句话，尚未成为笔记（note_type="fragment"）
    # ------------------------------------------------------------------

    @staticmethod
    def _fragment_title(text: str) -> str:
        """碎片的标题取原文首行前 30 字。

        碎片本来就是一句话，让用户为它起标题等于把「随手记」变成「填表单」。
        转成笔记后如果需要正式标题，用户可以在编辑器里改。
        """
        first_line = ""
        for line in (text or "").splitlines():
            if line.strip():
                first_line = line.strip()
                break
        trimmed = first_line[:30].rstrip("，。；、,.;:： ")
        return trimmed or first_line[:30] or "未命名碎片"

    async def create_fragment(self, db: AsyncSession, user_id: str, text: str) -> NoteResponse:
        """存一句灵感。

        🔴 用 `note_type="fragment"` 而不是标签，因为碎片**不是笔记**：
        不进笔记列表、不进语义检索、不进复习队列。这三条不用写任何过滤 ——
        `is_note_row()` 只认 `NULL` 和 `"note"`，碎片天然落在外面。

        也因此刻意不做三件事：**不写向量**（还没转正）、**不打标签**
        （一句话分不出类，硬猜不如留空）、**不建回顾记录**（还没到该复习的东西）。
        """
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("碎片内容不能为空")

        fragment = Note(
            id=str(uuid.uuid4()),
            user_id=user_id,
            title=self._fragment_title(cleaned),
            content=cleaned,
            tags=["碎片"],
            note_type="fragment",
        )
        db.add(fragment)
        await db.commit()
        await db.refresh(fragment)
        return self._doc_to_response(fragment)

    async def list_fragments(
        self, db: AsyncSession, user_id: str, target_date: date | None = None
    ) -> list[NoteResponse]:
        """取某天记的碎片（默认今天），按记下的先后正序。"""
        day = target_date or date.today()
        start = datetime.combine(day, time.min)
        end = start + timedelta(days=1)

        stmt = (
            select(Note)
            .where(
                Note.user_id == user_id,
                Note.note_type == "fragment",
                not_deleted(),
                Note.created_at >= start,
                Note.created_at < end,
            )
            .order_by(Note.created_at.asc())
        )
        fragments = (await db.execute(stmt)).scalars().all()
        return [self._doc_to_response(item) for item in fragments]

    async def list_recent_fragments(
        self, db: AsyncSession, user_id: str, days: int = 30
    ) -> list[NoteResponse]:
        """最近 N 天的碎片，按时间**倒序**（最新的在最前）。

        为什么要这一条：原来只有「按某一天取」的接口，页面只能看到今天，
        昨天记的那句就再也翻不出来了 —— 用户的原话是「希望每天的碎片都被记录下来」。

        不做分页游标：碎片量级是「一天几条」，一年也就一千条上下，
        按时间窗取比按 id 翻页更符合「我想看上周记的」这个真实动作。
        """
        span = _recent_window_days(days)
        start = datetime.combine(date.today() - timedelta(days=span - 1), time.min)

        stmt = (
            select(Note)
            .where(
                Note.user_id == user_id,
                Note.note_type == "fragment",
                not_deleted(),
                Note.created_at >= start,
            )
            .order_by(Note.created_at.desc())
        )
        fragments = (await db.execute(stmt)).scalars().all()
        return [self._doc_to_response(item) for item in fragments]

    async def promote_fragment(
        self, db: AsyncSession, note_id: str, user_id: str
    ) -> NoteResponse | None:
        """把碎片转成正式笔记 —— **只有这一步之后它才进笔记列表、才被检索到**。

        转正要补三件事，缺一件就是「半成品」：
        ① 改 `note_type`（进入笔记的所有查询口径）；
        ② 写向量（能被语义检索）；
        ③ 补建回顾记录 + 自动打标签（正式笔记该有的都有）。
        """
        stmt = select(Note).where(
            Note.id == note_id,
            Note.user_id == user_id,
            Note.note_type == "fragment",
            not_deleted(),
        )
        fragment = (await db.execute(stmt)).scalar_one_or_none()
        if fragment is None:
            return None

        fragment.note_type = "note"
        await db.commit()
        await db.refresh(fragment)

        try:
            await asyncio.to_thread(
                self._write_note_vectors, user_id, note_id, fragment.title, fragment.content
            )
        except Exception as e:
            logger.error(f"碎片转笔记写向量失败 note_id={note_id}: {e}")

        _spawn(self._auto_tag(note_id, user_id, fragment.content))
        _spawn(self._ensure_review_record(note_id, user_id, fragment.created_at))

        return self._doc_to_response(fragment)

    # ------------------------------------------------------------------
    # 每日总结：一天结束时回看「今天干了什么」
    # ------------------------------------------------------------------

    async def build_daily_summary(
        self, db: AsyncSession, user_id: str, target_day: date | None = None
    ) -> dict:
        """生成当日总结（AI 写一段，不是统计报表）。

        🔴 与「每日回顾」的分工，别合并：
        - 每日回顾 = 做题巩固，问「记没记住」；
        - 每日总结 = 回看产出，问「今天干了什么」。

        素材只取**当天新建**的笔记与**当天**的计划，刻意不算「当天修改过的笔记」——
        改一个错字就进总结的话，噪音会盖过真正的产出。

        每篇笔记带 150 字摘要（`_summary_excerpt`），不只给标题：只有标题时
        模型只能复述目录，写不出「今天到底做了什么」。
        """
        day = target_day or date.today()
        start = datetime.combine(day, time.min)
        end = start + timedelta(days=1)

        notes = (await db.execute(
            select(Note).where(
                Note.user_id == user_id,
                Note.note_type == "note",
                not_deleted(),
                Note.created_at >= start,
                Note.created_at < end,
            ).order_by(Note.created_at.asc())
        )).scalars().all()

        plans = (await db.execute(
            select(Note).where(
                Note.user_id == user_id,
                Note.note_type == "plan",
                Note.plan_date == day,
            ).order_by(
                Note.plan_start.is_(None).asc(),
                Note.plan_start.asc(),
                Note.created_at.asc(),
            )
        )).scalars().all()

        fragment_contents = (await db.execute(
            select(Note.content).where(
                Note.user_id == user_id,
                Note.note_type == "fragment",
                not_deleted(),
                Note.created_at >= start,
                Note.created_at < end,
            ).order_by(Note.created_at.asc())
        )).scalars().all()
        fragment_count = len(fragment_contents)

        # 每条带一句摘要而不是只有标题：标题是「产品经理职责」，摘要是
        # 「拆了招聘 JD 里的三条要求」，后者才是能被写成总结的东西。
        note_lines = []
        for item in notes[:_SUMMARY_MAX_NOTES]:
            category = f"（{item.category}）" if item.category else ""
            excerpt = _summary_excerpt(item.content or "")
            head = f"- 《{item.title}》{category}"
            note_lines.append(f"{head}：{excerpt}" if excerpt else head)
        if len(notes) > _SUMMARY_MAX_NOTES:
            note_lines.append(f"- 另有 {len(notes) - _SUMMARY_MAX_NOTES} 篇没列出")

        plan_lines = []
        for plan in plans:
            clock = plan.plan_start.strftime("%H:%M") if plan.plan_start else ""
            state = "已完成" if plan.plan_done else "未完成"
            plan_lines.append(f"- {clock} {plan.title}（{state}）".replace("  ", " "))

        # 碎片只给前 5 条、每条 80 字：全塞进 prompt 会让总结变成复述，
        # 而完全不给又会让「只记了碎片」的那天被总结成「什么都没干」。
        fragment_lines = [f"- {_summary_excerpt(text, 80)}" for text in fragment_contents[:5]]

        counts = {
            "notes": len(notes),
            "plans": len(plans),
            "plans_done": sum(1 for item in plans if item.plan_done),
            "fragments": int(fragment_count or 0),
        }

        if not note_lines and not plan_lines and not counts["fragments"]:
            return {
                "summary": "",
                "generated": False,
                "date": day.isoformat(),
                "counts": counts,
                # 空态只说事实，不解释「为什么不用总结」——解释本身就是 AI 腔
                "message": "今天还没有记录。",
            }

        try:
            from langchain_core.messages import HumanMessage

            from app.core.background_init import init_manager
            from app.services.prompt_override_service import (
                prompt_override_service,
                render_prompt_template,
            )
            from app.utils.prompt_loader import load_prompt

            # 用户改过就用他的版本，没改回落内置文件（2026-11-23）。
            # 用 render_prompt_template 而不是 .format：用户提示词里可能有
            # 大括号举例，format 会 KeyError 把整次生成打挂。
            template = (
                await prompt_override_service.get(db, user_id, "daily_summary")
                or load_prompt("daily_summary_prompt")
            )
            prompt = render_prompt_template(
                template,
                day=day.isoformat(),
                notes="\n".join(note_lines) or "（今天没有新笔记）",
                fragments="\n".join(fragment_lines) or "（今天没有碎片）",
                plans="\n".join(plan_lines) or "（今天没有计划）",
            )
            response = await init_manager.chat_model.ainvoke([HumanMessage(content=prompt)])
            summary = (response.content or "").strip()
        except Exception as e:
            logger.error(f"生成每日总结失败: {e}")
            return {
                "summary": "",
                "generated": False,
                "date": day.isoformat(),
                "counts": counts,
                "message": f"生成失败：{e}",
            }

        return {
            "summary": summary,
            "generated": bool(summary),
            "date": day.isoformat(),
            "counts": counts,
            "message": "" if summary else "模型这次没返回内容，再试一次。",
        }

    async def find_notes(
        self,
        db: AsyncSession,
        user_id: str,
        keyword: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        category: str | None = None,
        limit: int = 20,
    ) -> dict:
        """
        精确查询笔记：按关键词、创建时间、分类筛选，**返回完备统计**。

        🔴 与 `search_notes`（语义检索）的分工，二者不可互相替代：

        | | `search_notes` | `find_notes`（本方法） |
        |---|---|---|
        | 回答的问题 | 「哪几条最像」 | 「符合条件的有几条」 |
        | 扫描范围 | top-k 候选 | 全量 SQL |
        | 完备性 | **不保证**（top-k 之外看不见） | **保证**（count 来自 SQL） |

        用户问「有几篇」「上周写了什么」「标题带某词的有哪些」时必须走这里。
        语义检索既拿不到 `created_at`（Chroma 的笔记 metadata 里根本没有这个字段）。
        也拿不到全量条数，用它只会得到一个「听起来确定、实际是抽样」的答案
        （2026-11-05 实测：「标题带笔记的有几篇」由语义检索答成 6 条，SQL 真值 13 条）。

        :param keyword: 关键词，同时匹配标题、正文与标签（LIKE 字面包含，
            `%`/`_` 已转义）。标签此前不参与检索，用户打了一堆词却搜不到，
            是「标签只写不读」的一部分。
        :param since: 创建时间下界（含）
        :param until: 创建时间上界（含）
        :param category: 分类 work/study/life/project
        :param limit: 明细返回条数上限（**不影响统计数**）
        :return: {total, title_hits, content_hits, distribution,
                  title_distribution, rows, truncated}
                 `title_hits` / `content_hits` / `title_distribution` 仅在传 keyword
                 时有值，否则为 None。
                 ⚠️ `distribution` 是**并集**（标题∪正文）口径，
                 `title_distribution` 是**仅标题命中**口径，二者不可混用。
        """
        # 与笔记列表保持同一口径：笔记 + 用户主动标记「也在笔记里显示」的计划。
        # 不这么改会出现「列表看得到、问 AI 说没找到」——比搜不到更让人困惑。
        base = [Note.user_id == user_id, visible_in_note_list(), not_deleted()]
        if since is not None:
            base.append(Note.created_at >= since)
        if until is not None:
            base.append(Note.created_at <= until)
        if category:
            base.append(Note.category == category)

        match_conditions = list(base)
        title_hits: int | None = None
        content_hits: int | None = None
        # 标题命中那一批的分类分布。必须和 `distribution`（并集口径）分开返回：
        # 两者口径不同，混成一个数会让模型把并集的分组数当成标题命中的分组数
        # （2026-11-05 实测：并集 work=9 被读成「学习类 9 篇」，而同组明细只有 8 条）
        title_distribution: dict | None = None

        if keyword:
            # 转义 LIKE 通配符：否则搜「100%」会命中全部，结果看似正常实则全错
            escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            title_like = Note.title.like(pattern, escape="\\")
            content_like = Note.content.like(pattern, escape="\\")
            # tags 是 JSON 数组，没有独立索引；转成字符串后 LIKE 是这个规模下
            # 最省事的做法（116 篇笔记，全表扫的代价可以忽略）。
            # 真要优化，得建 note_tags 关联表 —— 那是「标签数破两百」之后的事。
            tags_like = cast(Note.tags, String).like(pattern, escape="\\")
            match_conditions.append(or_(title_like, content_like, tags_like))

            # 一次 group by 同时拿到「标题命中总数」与「按分类的标题命中数」。
            # 拆成 count + group by 两次查询不仅多一次往返，
            # 两个数还可能来自不同快照，出现「总数 13 但分组加起来 14」的矛盾。
            title_dist_rows = (await db.execute(
                select(Note.category, func.count(Note.id))
                .where(*base, title_like)
                .group_by(Note.category)
            )).all()
            title_distribution = {
                (cat or "uncategorized"): count for cat, count in title_dist_rows
            }
            title_hits = sum(title_distribution.values())

            content_hits = (await db.execute(
                select(func.count(Note.id)).where(*base, content_like)
            )).scalar() or 0

        total = (await db.execute(
            select(func.count(Note.id)).where(*match_conditions)
        )).scalar() or 0

        dist_rows = (await db.execute(
            select(Note.category, func.count(Note.id))
            .where(*match_conditions)
            .group_by(Note.category)
        )).all()
        distribution = {(cat or "uncategorized"): count for cat, count in dist_rows}

        stmt = select(Note.id, Note.title, Note.category, Note.created_at).where(
            *match_conditions
        )
        if keyword:
            # 标题命中排前面：用户问「标题里带某词」时，明细本身就要能回答问题，
            # 而不是把仅正文命中的笔记按时间排到最前面
            stmt = stmt.order_by(case((title_like, 0), else_=1).asc())
        stmt = stmt.order_by(Note.created_at.desc()).limit(
            limit + 1  # 多取一条用于判断是否截断，避免再查一次 count
        )

        rows = (await db.execute(stmt)).all()
        truncated = len(rows) > limit

        return {
            "total": total,
            "title_hits": title_hits,
            "content_hits": content_hits,
            "distribution": distribution,
            "title_distribution": title_distribution,
            "rows": [
                {
                    "id": row.id,
                    "title": row.title,
                    "category": row.category,
                    "created_at": row.created_at,
                }
                for row in rows[:limit]
            ],
            "truncated": truncated,
        }

    async def find_trashed_notes(
        self, db: AsyncSession, user_id: str, keyword: str, limit: int = 5
    ) -> list[dict]:
        """在**回收站**里按关键词查（2026-11-14）。

        🔴 存在的理由：用户刚删掉一篇笔记、回头又问「那篇呢」时，`find_notes`
        只会回 0 条，模型拿到 0 条就会推断「之前是我编的」，甚至反过来否定自己
        上一轮正确的回答（实测见 2026-11-14 的会话：它确实找到过《测试》，
        用户彻底删除后再查，模型道歉说「那段数据不存在」）。

        🔴 只返回标题与删除时间，**不返回正文**：
        已经删掉的内容不该再进入回答，这里要的只是「它曾经存在、现在被删了」
        这一个事实。
        """
        escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        stmt = (
            select(Note.id, Note.title, Note.deleted_at)
            .where(
                Note.user_id == user_id,
                is_note_row(),
                Note.deleted_at.is_not(None),
                or_(
                    Note.title.like(pattern, escape="\\"),
                    Note.content.like(pattern, escape="\\"),
                ),
            )
            .order_by(Note.deleted_at.desc())
            .limit(limit)
        )
        rows = (await db.execute(stmt)).all()
        return [
            {"id": row.id, "title": row.title, "deleted_at": row.deleted_at}
            for row in rows
        ]

    async def search_notes(self, db: AsyncSession, user_id: str, query: str, top_k: int = 10) -> list[NoteResponse]:
        """
        语义搜索笔记：ChromaDB 向量检索 → MySQL 回填完整数据。
        只搜索当前用户的笔记（通过 metadata filter）。
        """
        try:
            docs = await asyncio.to_thread(
                self._notes_store.similarity_search,
                query,
                # 笔记是多块存储，抓取量要放大，去重后才不缩水
                k=top_k * NOTE_RECALL_EXPANSION,
                filter={"$and": [{"user_id": user_id}, {"doc_type": "note"}]},
            )
        except Exception as e:
            logger.error(f"笔记语义搜索失败: {e}")
            return []

        note_ids = unique_note_ids(docs)[:top_k]
        if not note_ids:
            return []

        # 从 MySQL 获取完整笔记信息并保持向量检索的顺序
        # 🔴 带上 not_deleted()：软删时虽然会删向量，但删失败（或删除前就发出的检索）
        #    仍可能把已删笔记的 id 带回来，回表这一步是最后一道闸
        stmt = select(Note).where(
            Note.id.in_(note_ids), Note.user_id == user_id, not_deleted()
        )
        result = await db.execute(stmt)
        notes_map = {n.id: n for n in result.scalars().all()}

        sorted_notes = []
        for nid in note_ids:
            if nid in notes_map:
                sorted_notes.append(self._doc_to_response(notes_map[nid]))

        return sorted_notes

    async def get_related_notes(
        self,
        db: AsyncSession,
        note_id: str,
        user_id: str,
        top_k: int = 3,
    ) -> list[dict]:
        """
        获取与当前笔记语义相似的其他笔记和知识库文档。

        检索流程：
        1. 用笔记内容同时在 notes_collection 和 rag_collection 检索
        2. 合并结果并使用 reorder_service 重排序
        3. 标注来源（note / knowledge_base）
        """
        note = await self.get_note(db, note_id, user_id)
        if not note:
            return []

        related_items = []

        # 从笔记库检索相似笔记（排除自身）
        try:
            note_docs = await asyncio.to_thread(
                self._notes_store.similarity_search_with_score,
                note.content,
                # 多块存储 → 放大抓取，去重后取最近的若干篇
                k=(top_k + 1) * NOTE_RECALL_EXPANSION,
            )
            # 同一篇笔记的多个块会一并返回，按 note_id 去重并保留**距离最小**的那块
            best: dict[str, tuple[float, object]] = {}
            for doc, score in note_docs:
                meta_note_id = doc.metadata.get("note_id", "")
                if not meta_note_id or meta_note_id == note_id:
                    continue
                if meta_note_id not in best or score < best[meta_note_id][0]:
                    best[meta_note_id] = (score, doc)

            # 🔴 这里直接拿 Chroma 的 metadata 构造结果、不回表，
            #    所以必须单独确认这些笔记还在（不在回收站里）——
            #    否则向量删除失败时，回收站里的笔记会出现在「关联片段」里。
            alive: set[str] = set()
            if best:
                alive = {
                    row[0]
                    for row in (await db.execute(
                        select(Note.id).where(
                            Note.id.in_(list(best.keys())),
                            Note.user_id == user_id,
                            not_deleted(),
                        )
                    )).all()
                }

            for meta_note_id, (score, doc) in best.items():
                if meta_note_id not in alive:
                    continue
                related_items.append({
                    "id": meta_note_id,
                    "title": doc.metadata.get("title", "无标题"),
                    "content_preview": doc.page_content[:150],
                    "content": doc.page_content,
                    "similarity": round(score, 4),
                    "source": "note",
                })
        except Exception as e:
            logger.error(f"从笔记库检索关联笔记失败: {e}")

        # 从知识库检索相关文档
        try:
            from app.rag.vector_store import VectorStoreService
            vector_store = VectorStoreService()
            # 直接使用 vectors_store 的 similarity_search_with_score
            kb_docs = await asyncio.to_thread(
                vector_store.vectors_store.similarity_search_with_score,
                note.content,
                k=top_k,
                filter={"user_id": user_id},
            )
            for doc, score in kb_docs:
                related_items.append({
                    "id": doc.metadata.get("source", doc.metadata.get("filename", "")),
                    "title": doc.metadata.get("original_filename", doc.metadata.get("source", "知识库文档")),
                    "content_preview": doc.page_content[:150],
                    "content": doc.page_content,  # 完整切片内容，供前端内联展开查看
                    "similarity": round(score, 4),
                    "source": "knowledge_base",
                })
        except Exception as e:
            logger.error(f"从知识库检索关联文档失败: {e}")

        # 按相似度降序排序（分数越低越相似），取 top_k
        related_items.sort(key=lambda x: x["similarity"])
        return related_items[:top_k]

    @staticmethod
    def _extract_json(text: str) -> str:
        """
        从 LLM 输出中提取 JSON 字符串。
        处理以下情况：
        - JSON 被 markdown 代码块包裹（```json ... ```）
        - JSON 前面有文字描述
        - JSON 后面有文字描述
        """
        import re

        # 尝试匹配 markdown 代码块中的 JSON
        match = re.search(r'```(?:json)?\s*\n(.*?)\n\s*```', text, re.DOTALL)
        if match:
            return match.group(1).strip()

        # 尝试从第一个 { 到最后一个 } 提取 JSON
        start = text.find('{')
        end = text.rfind('}')
        if start != -1 and end != -1 and end > start:
            return text[start:end + 1]

        return text

    async def _auto_tag(
        self,
        note_id: str,
        user_id: str,
        content: str,
        *,
        need_tags: bool = True,
        need_category: bool = True,
    ):
        """
        后台任务：LLM 分析笔记内容 → 生成标签和分类 → 写回 MySQL。

        **只负责打标签，不再顺带建回顾记录**（2026-11-05 拆分，见
        `_ensure_review_record` 的说明）。此方法在 create_note 结束后通过
        `_spawn` 执行，不阻塞保存响应，标签延迟出现是设计意图。

        2026-11-15 修两处：
        1. 此前用一个 `user_provided_meta` 布尔管两件事 —— 用户填了标签，
           分类就永远不生成；选了分类，标签就永远为空。现在按字段独立判断。
        2. 此前 `values(tags=tags)` 直接覆盖，用户在生成完成前手动加的标签
           会被冲掉。现在取并集。
        """
        raw_output = ""
        json_str = ""
        try:
            # 先拿「用户在用」的词表：它既要注入 prompt，也要用于生成后的归一化。
            # 单独开一个短 session，不在调模型期间占着连接。
            known: list[str] = []
            current_tags: list[str] = []
            current_category: str | None = None
            try:
                async with AsyncSessionLocal() as s0:
                    known = await tag_service.known_names(s0, user_id)
                    row0 = (await s0.execute(
                        select(Note.tags, Note.category).where(
                            Note.id == note_id, Note.user_id == user_id
                        )
                    )).first()
                if row0:
                    current_tags = [str(t) for t in (row0.tags or [])]
                    current_category = row0.category
            except Exception as e:
                # 词表拿不到只影响归一化质量，不该让整个打标签失败
                logger.error(f"读取常用标签失败 note_id={note_id}，继续生成: {e}")

            prompt_template = load_prompt("auto_tag_prompt")
            prompt = (
                prompt_template
                .replace("{known_tags}", "、".join(known) if known else "（暂无）")
                .replace("{content}", strip_highlight_tags(content))
            )

            # 惰性导入避免模块级循环依赖
            from app.core.background_init import init_manager
            chat_model = init_manager.chat_model

            response = await chat_model.ainvoke([HumanMessage(content=prompt)])
            raw_output = response.content.strip()

            # 提取 JSON：LLM 输出可能包含前言、markdown代码块等
            json_str = self._extract_json(raw_output)

            result = json.loads(json_str)
            generated = result.get("tags") or []
            category = (result.get("category") or "").strip()
            if category not in {"work", "study", "life", "project"}:
                category = ""

            # 归一化后与已有标签取并集：用户手填的词不许被覆盖掉
            normalized = tag_service.normalize_tags(generated, known) if need_tags else []
            final_tags = tag_service.merge_unique(current_tags, normalized)
            final_category = category if (need_category and category) else current_category

            logger.info(
                f"自动标签生成完成 note_id={note_id} generated={generated} "
                f"final={final_tags} category={final_category}"
            )

            async with AsyncSessionLocal() as session:
                stmt = (
                    update(Note)
                    .where(Note.id == note_id, Note.user_id == user_id)
                    .values(tags=final_tags, category=final_category)
                )
                await session.execute(stmt)
                await session.commit()

                # 🔴 打完标签才拿得到分类，默认规则必须在这里**重判一次**。
                # 新建时用户大多不选分类，若只在 create_note 判一次，
                # 「学习类默认加入」对最常见的创建路径等于没写。
                # 只重判 rule 来源的，用户手动改过的绝不覆盖。
                row = (await session.execute(
                    select(Note.title, Note.review_source, Note.review_enabled)
                    .where(Note.id == note_id, Note.user_id == user_id)
                )).first()
                if row and (row.review_source or "rule") != "manual":
                    from app.services.review_service import review_service as _rs

                    want = await _rs.default_review_enabled(
                        session, user_id, row.title or "", final_category or "", final_tags
                    )
                    if want != bool(row.review_enabled):
                        await session.execute(
                            update(Note)
                            .where(Note.id == note_id, Note.user_id == user_id)
                            .values(review_enabled=want)
                        )
                        await session.commit()
                        if want:
                            await self._ensure_review_record(note_id, user_id)
                        else:
                            await session.execute(
                                delete(ReviewRecord).where(
                                    ReviewRecord.note_id == note_id,
                                    ReviewRecord.user_id == user_id,
                                )
                            )
                            await session.commit()
                        logger.info(
                            f"【默认规则重判】note_id={note_id} 分类={final_category} → 复习开关={want}"
                        )

        except json.JSONDecodeError as e:
            logger.error(
                f"解析 LLM 标签输出失败 note_id={note_id}, "
                f"raw={raw_output[:200]}, extracted={json_str[:200]}: {e}"
            )
        except Exception as e:
            logger.error(f"自动标签后台任务失败 note_id={note_id}: {e}")

    def spawn_auto_tag(self, note_id: str, user_id: str, content: str) -> None:
        """手动重跑打标签的公开入口（`POST /note/{id}/auto-tag` 用）。

        只打标签，不顺带建回顾记录 —— 两条链已经解耦。
        """
        _spawn(self._auto_tag(note_id, user_id, content))

    async def _ensure_review_record(self, note_id: str, user_id: str, created_at=None):
        """
        后台任务：确保这篇笔记有回顾记录。**与打标签完全解耦**。

        🔴 为什么单独拆出来（2026-11-05 实测）：
        此前建回顾记录的代码藏在 `_auto_tag_and_review` 末尾，导致两种无感丢失——
          ① 打标签抛异常（日志实证：prompt 文件 `Permission denied`）⇒ 回顾记录不建；
          ② 用户在创建时自己选了分类 ⇒ `user_provided_meta` 为真，整个任务被跳过。
        结果：52 篇笔记只有 2 条 `review_records`，「今日回顾」永远只有两三条。

        幂等：已存在记录直接返回，不重复插入。配合 `note_id` 的唯一索引，
        即使并发触发也只会有一条。
        """
        from app.db.db_config import AsyncSessionLocal

        try:
            async with AsyncSessionLocal() as session:
                # 🔴 开关判断必须放在「已有记录」检查**之前**：
                # 反过来的话，用户关掉开关后如果有人触发补建，
                # 会因为记录已存在而直接 return，看起来像开关没生效。
                enabled = (await session.execute(
                    select(Note.review_enabled).where(Note.id == note_id)
                )).scalar_one_or_none()
                if enabled is not None and not enabled:
                    return

                existing = (await session.execute(
                    select(ReviewRecord.id)
                    .where(
                        ReviewRecord.note_id == note_id,
                        ReviewRecord.user_id == user_id,
                    )
                    .limit(1)
                )).scalar_one_or_none()
                if existing:
                    return

                # 基准时间用笔记创建时间，而不是「现在」：
                # 补建历史笔记时不会让它们全部堆在今天到期。
                base = created_at or datetime.now()
                session.add(ReviewRecord(
                    id=str(uuid.uuid4()),
                    note_id=note_id,
                    user_id=user_id,
                    next_review_at=base + timedelta(days=1),
                    interval_days=1,
                    review_count=0,
                ))
                await session.commit()
                logger.info(f"【回顾记录】已创建 note_id={note_id}, 首次到期={base + timedelta(days=1)}")

        except Exception as e:
            logger.error(f"创建回顾记录失败 note_id={note_id}: {e}")

    async def quick_assist(self, content: str, action: str) -> str:
        """选区解释 / 翻译：一次调用、非流式。

        为什么单独一个方法而不复用 assist_stream：浏览器浮条要的是
        「点一下、等一两秒、弹一张小卡」，走 SSE 还得在注入脚本里拼流。
        """
        from app.core.background_init import init_manager

        instructions = {
            "explain": (
                "用 2-3 句话说清这段内容在讲什么、为什么重要。不要复述原文，"
                "不要加「这段话的意思是」这类开场。"
            ),
            "translate": (
                "翻译成英文；如果原文是英文，则翻译成中文。只给译文，"
                "不要解释，不要保留原文。"
            ),
        }
        instruction = instructions.get(action, instructions["explain"])
        prompt = f"{instruction}\n\n内容：\n{content[:4000]}"
        response = await init_manager.chat_model.ainvoke([HumanMessage(content=prompt)])
        text = response.content
        if isinstance(text, list):
            text = "".join(str(item) for item in text)
        return str(text).strip()

    async def assist_stream(self, content: str, action: str, instruction: str = ""):
        """
        AI 写作辅助 SSE 流式输出 —— 扩写 / 缩写 / 润色。

        🔴 2026-11-27：动作不再原样塞进提示词。
        模板只留 `{instruction}` 一个口子，具体怎么改由 `resolve_assist_instruction`
        翻译成中文要求；润色这一条允许用户覆盖（设置页「润色要求」）。

        事件格式：
            {"delta": "增量文本"}   增量
            {"done": true}          正常结束
            {"error": "原因"}       出错
        """
        from langchain_core.messages import HumanMessage

        from app.core.background_init import init_manager
        chat_model = init_manager.chat_model

        prompt_template = load_prompt("write_assistant_prompt")
        prompt = render_prompt_template(
            prompt_template,
            instruction=resolve_assist_instruction(action, instruction),
            content=content,
        )

        try:
            async for chunk in chat_model.astream([HumanMessage(content=prompt)]):
                if chunk.content:
                    yield _sse_event({"delta": chunk.content})
            yield _sse_event({"done": True})
        except Exception as e:
            logger.error(f"写作辅助流式输出失败: {e}")
            yield _sse_event({"error": str(e)})

    async def get_category_stats(self, db: AsyncSession, user_id: str) -> dict:
        """
        获取用户的笔记分类统计 —— 动态查询所有存在的分类并计数。
        """
        stmt = select(Note.category, func.count(Note.id)).where(
            Note.user_id == user_id,
            Note.category.isnot(None),
            is_note_row(),
            not_deleted(),
        ).group_by(Note.category)
        result = await db.execute(stmt)
        categories = [{"category": cat, "count": count} for cat, count in result]

        count_stmt = select(func.count(Note.id)).where(
            Note.user_id == user_id,
            Note.category.is_(None),
            is_note_row(),
            not_deleted(),
        )
        result = await db.execute(count_stmt)
        uncategorized = result.scalar() or 0

        total_stmt = select(func.count(Note.id)).where(
            Note.user_id == user_id,
            is_note_row(),
            not_deleted(),
        )
        result = await db.execute(total_stmt)
        total = result.scalar() or 0

        return {
            "total": total,
            "categories": categories,
            "uncategorized": uncategorized,
        }

    async def delete_category(self, db: AsyncSession, user_id: str, category: str) -> int:
        """
        删除某个分类及其下所有笔记。

        🔴 2026-11-12 起改成**移入回收站**，与单条删除保持一致：
        删一个分类曾经是不可逆的批量物理删除，误点一下整个分类就没了。
        返回移入回收站的笔记数量。
        """
        stmt = select(Note).where(
            Note.user_id == user_id,
            Note.category == category,
            is_note_row(),
            not_deleted(),
        )
        result = await db.execute(stmt)
        note_ids = [n.id for n in result.scalars().all()]
        if not note_ids:
            return 0

        await db.execute(
            update(Note)
            .where(Note.id.in_(note_ids), Note.user_id == user_id)
            .values(deleted_at=datetime.now())
        )
        await db.commit()

        for nid in note_ids:
            await self._drop_note_vectors(nid)

        await self._purge_memory_of_notes(db, user_id, note_ids)
        self._invalidate_search_cache(user_id, "delete_category")
        return len(note_ids)

    async def export_note_markdown(self, db: AsyncSession, note_id: str, user_id: str) -> str | None:
        """
        导出单篇笔记为 Markdown 文本。
        包含 frontmatter 格式的元数据（标题、标签、分类、日期）。
        """
        note = await self.get_note(db, note_id, user_id)
        if not note:
            return None

        lines = ["---"]
        lines.append(f"title: {note.title}")
        if note.tags:
            lines.append(f"tags: [{', '.join(note.tags)}]")
        if note.category:
            lines.append(f"category: {note.category}")
        lines.append(f"created_at: {note.created_at}")
        lines.append(f"updated_at: {note.updated_at}")
        lines.append("---")
        lines.append("")
        lines.append(f"# {note.title}")
        lines.append("")
        lines.append(note.content)

        return "\n".join(lines)


    async def batch_delete_notes(self, db: AsyncSession, user_id: str, note_ids: list[str]) -> int:
        """
        批量把笔记移入回收站（软删，2026-11-12）。

        语义与单条删除完全一致：MySQL 只写 `deleted_at`，向量当场清掉，
        `review_records` 保留。返回实际移入回收站的数量。
        """
        if not note_ids:
            return 0

        stmt = select(Note).where(
            Note.id.in_(note_ids), Note.user_id == user_id, not_deleted()
        )
        result = await db.execute(stmt)
        existing_ids = [n.id for n in result.scalars().all()]

        if not existing_ids:
            return 0

        await db.execute(
            update(Note)
            .where(Note.id.in_(existing_ids), Note.user_id == user_id)
            .values(deleted_at=datetime.now())
        )
        await db.commit()

        for nid in existing_ids:
            await self._drop_note_vectors(nid)

        await self._purge_memory_of_notes(db, user_id, existing_ids)
        self._invalidate_search_cache(user_id, "batch_delete_notes")
        return len(existing_ids)

    async def _purge_memory_of_notes(self, db: AsyncSession, user_id: str, note_ids: list[str]) -> None:
        """批量血缘清理：一次查表，处理所有来源。失败不影响删除。"""
        if not note_ids:
            return
        try:
            from app.services.memory_service import memory_service
            hit = await memory_service.purge_by_sources(db, user_id, "note", note_ids)
            if hit:
                logger.info(f"【记忆血缘】{len(note_ids)} 篇笔记 → {hit} 条记忆标记失效")
        except Exception as e:
            logger.error(f"记忆血缘批量清理失败（不影响删除）: {e}")

    async def batch_update_category(
        self, db: AsyncSession, user_id: str, note_ids: list[str], category: str
    ) -> int:
        """
        批量更新笔记分类。
        返回实际更新的数量。
        """
        if not note_ids:
            return 0

        stmt = (
            update(Note)
            .where(Note.id.in_(note_ids), Note.user_id == user_id, not_deleted())
            .values(category=category)
        )
        result = await db.execute(stmt)
        await db.commit()
        return result.rowcount

    async def batch_export_zip(self, db: AsyncSession, user_id: str, note_ids: list[str]) -> bytes:
        """
        批量导出笔记为 ZIP 压缩包（内含 .md 文件）。
        """
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
            for nid in note_ids:
                note = await self.get_note(db, nid, user_id)
                if not note:
                    continue
                md = await self.export_note_markdown(db, nid, user_id)
                if not md:
                    continue
                safe_title = re.sub(r'[\\/:*?"<>|]', '_', note.title or nid)[:80]
                zf.writestr(f"{safe_title}.md", md.encode("utf-8"))
        buf.seek(0)
        return buf.getvalue()

    async def batch_update_pin(
        self, db: AsyncSession, user_id: str, note_ids: list[str], is_pinned: bool
    ) -> int:
        """
        批量置顶/取消置顶笔记。
        返回实际更新的数量。
        """
        if not note_ids:
            return 0

        stmt = (
            update(Note)
            .where(Note.id.in_(note_ids), Note.user_id == user_id, not_deleted())
            .values(is_pinned=is_pinned)
        )
        result = await db.execute(stmt)
        await db.commit()
        return result.rowcount
