import datetime
import re
import uuid
from contextvars import ContextVar

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from app.core.background_init import init_manager
from app.core.logger_handler import logger
from app.db.db_config import AsyncSessionLocal
from app.rag.knowledge_search import (
    format_for_model,
    get_document_detail,
    parse_source_id,
    search_unified,
)
from app.services.review_service import review_service
from app.utils.markdown_text import strip_outer_fence

current_user_id_var: ContextVar[str] = ContextVar('current_user_id', default=None)

#: `_get_note_content` 返回的全文以「笔记《标题》」开头，详情工具从这里取标题，
#: 避免为了一个标题再查一次库。
#:
#: 🔴 **必须贪婪**（2026-11-17 修）：标题自身常带书名号，如
#: 「读《非暴力沟通》：把指责翻译成需求」。用 `[^》]+` 会在标题内第一个「》」
#: 处停下，得到「读《非暴力沟通」—— 于是详情工具吐出一行畸形的来源行
#: （`笔记《读《非暴力沟通》`），下游 `parse_sources_from_text` 解析出的标题
#: 也对不上，前端卡片显示错标题、评测的召回判定直接把命中算成未命中。
#: 用 `[^\n]+` 靠「行尾最后一个『》』」收口，才能兼容标题里含《》的情况
#: （与 `knowledge_search.SOURCE_LINE_PATTERN` 的写法保持一致）。
_DETAIL_TITLE_RE = re.compile(r"^笔记《([^\n]+)》")

def set_current_user_id(user_id: str):
    """设置当前用户ID到上下文"""
    current_user_id_var.set(user_id)

def get_current_user_id_from_context() -> str:
    """从上下文获取当前用户ID"""
    return current_user_id_var.get()

@tool(description="用于获取当前年月日时分的工具")
async def what_time_is_now() -> str:
    """获取当前年月日时分的工具"""
    return f"当前时间是：{datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}"

def _assign_source_indexes(items: list[dict], config: RunnableConfig | None) -> list[int]:
    """给本批条目分配「本轮唯一」的引用编号。

    🔴 为什么不能每批从 1 起号（2026-11-06 修）：
    一轮里模型常换关键词检索两次，两批都从 [1] 起时，回答里的 `[2]`
    同时指两篇不同资料 —— 用户看到的来源卡片只有一组编号，无法对上；
    引用裁判也会把「内容确实在某条来源里、但编号指向别处」判成不支持
    （历史 29 条不支持引用里 9 条属于此类）。

    同一 source_id 在后续检索里**复用首次拿到的编号**，否则同一篇笔记
    第二次被检索到会拿到新号，前端按编号找卡片同样对不上。

    编号表挂在 `RunnableConfig.configurable` 上，由 agent.py 每次请求新建，
    天然按轮隔离。这里不用 ContextVar：它跨不过 LangGraph 的子任务边界。
    """
    if not config:
        return list(range(1, len(items) + 1))

    configurable = config.get("configurable")
    if configurable is None:
        return list(range(1, len(items) + 1))

    registry: dict[str, int] = configurable.setdefault("source_index", {})

    indexes: list[int] = []
    for item in items:
        source_id = item.get("source_id") or ""
        if source_id and source_id in registry:
            indexes.append(registry[source_id])
            continue
        number = max(registry.values(), default=0) + 1
        if source_id:
            registry[source_id] = number
        indexes.append(number)
    return indexes


# ── 语义检索为空时的字面兜底（2026-11-14）────────────────────────────
#
# 🔴 解决的具体故障：用户刚把一份 PDF 解析进笔记，正文已落库，但向量化是
# 后台异步的（一篇 2000 字 30~75 秒）。这期间问「我刚上传的 PDF 讲了什么」，
# 语义检索返回空，模型据此答「资料库里没有」—— 而正文一直躺在 MySQL 里。
# 这里不碰向量库，直接按标题/正文做 LIKE；命中就说明「有，只是还没索引好」。

# 问句里的高频虚词：拿它们做 LIKE 只会命中一堆无关笔记，把兜底变成噪音
_LITERAL_STOPWORDS = {
    "什么", "怎么", "如何", "为什么", "哪些", "哪个", "主要", "讲了", "说了",
    "一下", "帮我", "请", "可以", "能否", "我们", "你们", "这个", "那个",
    "笔记", "内容", "文章", "资料", "关于", "有没有", "没有", "是不是",
    "上面", "上述", "刚刚", "刚才", "是什么", "有什么", "怎么样", "多少",
}

# 「我刚上传/刚记的」这类指代：这时候不该按词面找，直接看最近改动的笔记更可靠
_RECENT_HINTS = ("刚上传", "刚传", "刚记", "刚存", "刚写", "刚才上传", "刚才记", "附件")


def _literal_terms(query: str) -> list[str]:
    """把一句自然语言切成可做 LIKE 的实词，长词优先（更具体）。"""
    parts = re.split(r"[\s，。？！、；：,.?!;:\"'“”‘’（）()《》【】\[\]/\\]+", query or "")
    terms: list[str] = []
    for part in parts:
        token = part.strip()
        if not (2 <= len(token) <= 30):
            continue
        if token in _LITERAL_STOPWORDS:
            continue
        if re.fullmatch(r"[0-9]+", token):
            continue
        terms.append(token)
    seen: set[str] = set()
    ordered: list[str] = []
    for token in sorted(terms, key=len, reverse=True):
        if token not in seen:
            seen.add(token)
            ordered.append(token)
    return ordered[:3]


async def _literal_note_fallback(user_id: str, query: str) -> list[dict]:
    """语义检索为空时的字面兜底，只查 MySQL。

    返回结构与 `search_unified` 一致（build_source_item 产物），
    因此来源卡片、引用编号、`get_document_detail_tool` 二级取全文都能照常工作。
    """
    from sqlalchemy import or_, select

    from app.core.background_init import init_manager
    from app.models.note import Note, is_note_row, not_deleted
    from app.rag.source_formatter import build_source_item
    from app.services.database_session_manager import AsyncSessionLocal

    if init_manager.note_service is None:
        return []

    wants_recent = any(hint in (query or "") for hint in _RECENT_HINTS)
    stmt = select(Note.id, Note.title, Note.content).where(
        Note.user_id == user_id, is_note_row(), not_deleted()
    )

    if wants_recent:
        # 指代型提问（「刚上传的那份」）：按最近改动取，不按词面
        stmt = stmt.order_by(Note.updated_at.desc()).limit(3)
    else:
        terms = _literal_terms(query)
        if not terms:
            return []
        patterns = []
        for term in terms:
            escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            patterns.append(Note.title.like(pattern, escape="\\"))
            patterns.append(Note.content.like(pattern, escape="\\"))
        stmt = stmt.where(or_(*patterns)).order_by(Note.updated_at.desc()).limit(3)

    try:
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(stmt)).all()
    except Exception as e:
        # 兜底本身失败不能影响主流程：调用方会退回「未找到相关内容」
        logger.error(f"字面回退查询失败: {e}")
        return []

    return [
        build_source_item(
            row.content or "",
            {"note_id": row.id, "title": row.title, "source_type": "note"},
        )
        for row in rows
    ]


@tool(description=(
    "找**内容**：回答「讲了什么 / 结论是什么 / 怎么做」时用它 —— "
    "即使能说出是哪一篇，也优先用它，一步就能拿到片段。"
    "说不清是哪篇、只能描述场景时更要用它；问「跟某篇思路接近的还有哪些」也用它。"
    "返回最相关的资料片段 + [n] 引用编号，可直接摘录引用。"
    "⚠️ 只保证相关、**不保证找全**，不要用它回答「有几篇」「都有哪些」；"
    "要清单 / 数量，或定了篇要取全文 / 改 / 删 / 合并 → find_notes_tool。"
    "参数 query 用关键词或短句，不要塞整段话；top_k 为返回条数（默认5）。"
    "返回带 [n] 编号，关键结论后标注它；编号本轮唯一，同一篇再次检索到时复用原号。"
    "信息不足时用 get_document_detail_tool 按 source_id 取全文。"
))
async def search_knowledge_tool(
    query: str, top_k: int = 5, config: RunnableConfig = None
) -> str:
    """
    统一知识检索工具：同时检索笔记与知识库

    检索无果时返回明确提示，让模型知道该换关键词重试或如实告知，
    而不是拿到空串后自由发挥。
    """
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    try:
        items = await search_unified(user_id, query, top_k)
    except Exception as e:
        logger.error(f"统一知识检索失败: {e}")
        return f"检索时出错: {str(e)}"

    if not items:
        # 语义为空 ≠ 没有：刚保存的笔记要 30~75 秒才建好向量，这段时间只能靠字面查
        fallback = await _literal_note_fallback(user_id, query)
        if fallback:
            logger.info(f"【统一检索】语义为空，字面回退命中 {len(fallback)} 篇: {query}")
            return (
                format_for_model(fallback, _assign_source_indexes(fallback, config))
                + "\n\n（以上来自标题/正文的字面匹配。这篇资料可能刚保存、向量索引还在后台生成，"
                "稍等再检索一次会更准确。）"
            )
        return "未找到相关内容"

    # 返回文本内嵌 source_id，供调用方解析回结构化来源（ContextVar 跨不过 LangGraph 子任务边界）
    return format_for_model(items, _assign_source_indexes(items, config))


@tool(description=(
    "根据 source_id 取回某条资料的完整内容。"
    "当检索到的片段信息不足、需要看全文上下文时使用（如片段被截断、结论缺少依据）。"
    "参数 source_id 取自检索结果中标注的 source_id 值，形如 note:xxx 或 kb:xxx。"
))
async def get_document_detail_tool(
    source_id: str, config: RunnableConfig = None
) -> str:
    """
    二级检索工具：按 source_id 取资料全文

    与 search_knowledge_tool 构成两级检索——一级便宜覆盖广，二级按需取全文。
    """
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    if parse_source_id(source_id) is None:
        return f"无效的 source_id: {source_id}"

    content = await get_document_detail(source_id, user_id)
    if not content:
        return "未找到该资料，可能已被删除"

    # 🔴 全文也要进来源清单，否则模型摘录了它、回答里标了编号，前端却没有对应卡片
    #    （历史 29 条「不支持引用」里有 8 条是这个原因）。
    #
    # 来源行放在**末尾**：解析器把来源行的下一行起当作 snippet，放末尾则 snippet 为空，
    # 整篇全文不会挤进来源卡片的片段预览。
    #
    # ⚠️ 只给笔记补：知识库这边只拿到 chunk_id，标题（文件名）在检索结果里，
    #    在这里编一个会导致前端按标题当文件名打开、点进去是空的。
    if source_id.startswith("note:"):
        index = _assign_source_indexes([{"source_id": source_id}], config)[0]
        title_match = _DETAIL_TITLE_RE.match(content)
        title = title_match.group(1) if title_match else "未命名笔记"
        return f"{content}\n\n[{index}] 笔记《{title}》 (source_id: {source_id})"

    return content


CATEGORY_LABELS = {"work": "工作", "study": "学习", "life": "生活", "project": "项目"}
CATEGORY_ORDER = ["work", "study", "life", "project"]


def _fmt_dist(dist: dict) -> str:
    """把 {category: count} 渲染成「工作 9 / 学习 14 / 生活 2 / 项目 0」。"""
    parts = [
        f"{CATEGORY_LABELS[key]} {dist.get(key, 0)}" for key in CATEGORY_ORDER
    ]
    if dist.get("uncategorized"):
        parts.append(f"未分类 {dist['uncategorized']}")
    return " / ".join(parts)


def _distribution_lines(
    total: int,
    title_hits: int | None,
    distribution: dict,
    title_distribution: dict | None,
) -> list[str]:
    """
    渲染分类分布，**两套口径必须分两行、各自带基数**。

    🔴 2026-11-05 实测的失败模式：
    此前只输出一行「分类分布：学习 14 / 工作 9 / 生活 2」（并集 25 条口径），
    紧跟在「标题命中 13 条」的表头后面，模型把并集里的 work=9 贴到了学习类上，
    写出「学习类（9 篇）」却只列了 8 条，末尾又自我纠正成 8 —— 同一条回答自相矛盾。
    分开两行并写明「全部 N 条」「仅标题命中 M 条」后，模型输出恢复正确。
    """
    if title_hits is None:
        return ["分类分布：" + _fmt_dist(distribution)]

    return [
        f"分类分布（全部 {total} 条）：{_fmt_dist(distribution)}",
        f"分类分布（仅标题命中 {title_hits} 条）：{_fmt_dist(title_distribution or {})}",
    ]


# `since`/`until` 接受的日期写法，按「带时间 → 不带时间」的顺序匹配
_DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")
# 模型常把「不填」写成这些字面量，一律当空处理
_EMPTY_TOKENS = {"", "none", "null", "无", "不限", "全部"}


def _parse_date_bound(value: str, *, end_of_day: bool) -> datetime.datetime | None:
    """
    把模型给的日期字符串解析成 datetime

    ⚠️ 解析失败**必须抛错**，不能静默当成「不限」——静默忽略过滤条件正是
    「问上周却返回全库」那类错误答案的成因。
    """
    text = (value or "").strip()
    if text.lower() in _EMPTY_TOKENS:
        return None

    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.datetime.strptime(text, fmt)
        except ValueError:
            continue
        # 只给到日期的上界，按「含当天」处理；否则 11-01 会排除掉当天的笔记
        if end_of_day and fmt == "%Y-%m-%d":
            parsed = parsed.replace(hour=23, minute=59, second=59)
        return parsed

    raise ValueError(f"日期格式无法识别：{value}，请用 YYYY-MM-DD")


@tool(description=(
    "找**条目**：回答「有哪几篇 / 几篇 / 是哪篇」时用 —— 标题里的词、时间范围、分类、篇数"
    "（「有几篇」「上周/这个月写了什么」「标题里带某词的有哪些」「某分类下有哪些笔记」）；"
    "也用于定了篇、接着要取全文 / 改 / 删 / 合并 / 建计划的定位（本工具给 note_id）。"
    "返回总条数 + 分类分布 + 清单（含 note_id）+ 末尾可解析的来源行。"
    "⚠️ 只给标题和 note_id，**答不了「结论是什么」**——问内容的改用 search_knowledge_tool；"
    "也**只能按字面命中**，说不清是哪篇、或问「跟某篇接近的还有哪些」，同样改用 search_knowledge_tool。"
    "参数：keyword 关键词（同时匹配标题、正文与标签，按字面包含）；"
    "since/until 创建时间范围，格式 YYYY-MM-DD，含端点；"
    "category 分类，取值 work/study/life/project；limit 明细条数上限（默认20，不影响总条数）。"
    "返回值里「标题命中」是标题含该词的条数，「正文命中」是正文含该词的条数："
    "问「标题里带某词」看前者，问「提到某词」看后者。"
    "末尾「参考来源」里的 [n] 是引用编号（与检索工具共用同一套），"
    "需要引用具体某篇时在结论后标注；只回答「有几篇」这类数量问题时不必逐一标注。"
))
async def find_notes_tool(
    keyword: str = "",
    since: str = "",
    until: str = "",
    category: str = "",
    limit: int = 20,
    config: RunnableConfig = None,
) -> str:
    """
    精确查询工具：走 SQL，保证「不漏」

    与 `search_knowledge_tool` 是两条互补的路：
      - `search_knowledge_tool`：语义召回 top-k，回答「哪几条最像」
      - `find_notes_tool`：条件筛选全量，回答「符合条件的有几条」

    🔴 两处编号，用途不同，不能混：
      - **明细**用 `1.` 序号 —— 它是清单的阅读顺序，不进引用账本；
      - **末尾「参考来源」**用 `[n]` —— 只有这一块能被
        `parse_sources_from_text` 解析成来源（正则要求 `^\\[(\\d+)\\] 笔记《…》(source_id: …)`）。

    为什么必须补这一块（2026-11-17）：在此之前，走本工具的回答在评测里
    `sources` 恒为空 —— 召回、引用支持率、来源卡片一律当成「没找到」，
    哪怕它已经把正确那篇连同 note_id 交回去了（实测 q_062/064/065/071）。
    编号由 `_assign_source_indexes` 分配，与检索工具共用本轮注册表，
    同一篇笔记第二次出现时复用原编号。
    """
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    try:
        since_dt = _parse_date_bound(since, end_of_day=False)
        until_dt = _parse_date_bound(until, end_of_day=True)
    except ValueError as e:
        return f"参数错误: {e}"

    if since_dt and until_dt and since_dt > until_dt:
        return f"参数错误: since({since}) 晚于 until({until})，请检查时间范围"

    category = (category or "").strip().lower()
    if category and category not in CATEGORY_LABELS:
        return f"参数错误: category 只能是 {'/'.join(CATEGORY_ORDER)}，收到「{category}」"

    keyword = (keyword or "").strip()
    limit = max(1, min(int(limit or 20), 50))

    # 后台初始化尚未完成时 note_service 为 None，直接调用会抛
    # `'NoneType' object has no attribute 'find_notes'`，对模型和用户都不可读
    note_service = init_manager.note_service
    if note_service is None:
        return "笔记服务正在初始化，请稍后重试"

    async with AsyncSessionLocal() as db:
        try:
            result = await note_service.find_notes(
                db,
                user_id,
                keyword=keyword or None,
                since=since_dt,
                until=until_dt,
                category=category or None,
                limit=limit,
            )
        except Exception as e:
            logger.error(f"精确查询笔记失败: {e}")
            return f"查询笔记时出错: {str(e)}"

        # 0 条时顺手看一眼回收站：用户问的笔记可能刚被删。
        # 这条查询失败不影响主结果 —— 它只影响「怎么解释查不到」。
        trashed_matches: list[dict] = []
        if keyword and result["total"] == 0:
            try:
                trashed_matches = await note_service.find_trashed_notes(
                    db, user_id, keyword
                )
            except Exception as e:
                logger.error(f"回收站匹配查询失败（不影响主查询）: {e}")

    total = result["total"]
    if keyword:
        # 「共 N 条」是标题∪正文，必须和「标题命中」写在同一行，
        # 否则模型容易把并集当成标题命中数（实测过：13 条标题命中被读成 25 条）
        header = (
            f"共 {total} 条（标题命中「{keyword}」{result['title_hits']} 条 / "
            f"正文命中 {result['content_hits']} 条，共=两者并集）"
        )
    else:
        header = f"共 {total} 条"
    lines = [header]
    lines.extend(
        _distribution_lines(
            total,
            result["title_hits"],
            result["distribution"],
            result.get("title_distribution"),
        )
    )

    if total == 0:
        lines.append("（没有符合条件的笔记）")
        if trashed_matches:
            lines.append("")
            lines.append(f"⚠️ 回收站里有 {len(trashed_matches)} 篇匹配「{keyword}」：")
            for row in trashed_matches:
                when = (
                    row["deleted_at"].strftime("%Y-%m-%d %H:%M")
                    if row["deleted_at"]
                    else "未知时间"
                )
                lines.append(f"- 《{row['title'] or '无标题'}》 删除于 {when}（30 天内可恢复）")
            lines.append(
                "它被删除了，不是从来没有过。如实告诉用户「这篇已经删除」，"
                "不要回头否定自己之前的回答。"
            )
        return "\n".join(lines)

    rows = result["rows"]
    suffix = "，已截断" if result["truncated"] else ""
    order_desc = "标题命中优先，同组按创建时间倒序" if keyword else "按创建时间倒序"
    lines.append(f"明细（{order_desc}，显示 {len(rows)} 条{suffix}）")
    for index, row in enumerate(rows, 1):
        created = row["created_at"].strftime("%Y-%m-%d") if row["created_at"] else "未知日期"
        label = CATEGORY_LABELS.get(row["category"], "未分类")
        lines.append(
            f"{index}. 《{row['title']}》  {created}  [{label}]  source_id: note:{row['id']}"
        )

    # 可解析的来源行：评测抓 sources、前端出卡片、引用裁判找原文都认这一行。
    # 放在最后，是为了让每条的 snippet 为空 —— 正文已经在明细里，不必再塞一遍。
    if rows:
        items = [
            {
                "source_id": f"note:{row['id']}",
                "source_type": "note",
                "title": row["title"] or "无标题",
            }
            for row in rows
        ]
        indexes = _assign_source_indexes(items, config)
        lines.append("")
        lines.append("参考来源（编号与检索工具共用，引用具体某篇时标注）：")
        # ⚠️ 不要压缩这里换行：`SOURCE_LINE_PATTERN` 的 snippet 组是
        #   `(?:\n(?P<snippet>[\s\S]*?))?(?=\n\[\d+\]|\Z)` —— 两条来源紧邻（只隔一个
        #   `\n`）时，前一条会把后一条吞进 snippet，最终只解析出第一条。
        #   块之间那个空行是**解析契约的一部分**，不是排版。
        lines.append(format_for_model(items, indexes).strip())

    return "\n".join(lines)


@tool(description="获取今日待回顾的笔记列表。返回每篇笔记的标题、内容预览和回顾次数，帮助用户进行间隔重复复习。")
async def get_today_reviews_tool() -> str:
    """获取今日回顾列表工具"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"
    async with AsyncSessionLocal() as db:
        try:
            reviews = await review_service.get_today_reviews(db, user_id)
            if not reviews:
                return "今日没有待回顾的笔记，继续保持！"
            lines = [f"📅 今日待回顾笔记（共 {len(reviews)} 篇）\n"]
            for i, rv in enumerate(reviews, 1):
                lines.append(f"{i}. **{rv['title']}**")
                # 🔴 note_id 必须给：`mark_reviewed_tool` 要的就是它。
                # 2026-11-05 之前这里只有标题和预览，模型拿不到 ID，
                # 「回顾完成后标记」这条指令根本无法执行 —— 闭环是断的。
                lines.append(f"   note_id: {rv['note_id']}")
                lines.append(f"   回顾次数: 第 {rv['review_count'] + 1} 次")
                lines.append(f"   内容预览: {rv['content_preview'][:100]}...\n")
            return "\n".join(lines)
        except Exception as e:
            logger.error(f"获取今日回顾失败: {e}")
            return f"获取今日回顾时出错: {str(e)}"

@tool(description="标记一篇笔记为已回顾。参数 note_id 为笔记ID。调用成功后笔记的下次回顾时间会自动按艾宾浩斯遗忘曲线延后。")
async def mark_reviewed_tool(note_id: str) -> str:
    """标记回顾完成工具"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"
    async with AsyncSessionLocal() as db:
        try:
            result = await review_service.mark_reviewed(db, note_id, user_id)
            if result["success"]:
                title = result.get("title") or "该笔记"
                return (
                    f"✅ 已标记《{title}》回顾完成。"
                    f"这是第 {result['review_count']} 次回顾，"
                    f"下次间隔 {result['interval_days']} 天"
                    f"（{str(result['next_review_at'])[:10]} 再复习）。"
                )
            else:
                return f"标记失败: {result['message']}"
        except Exception as e:
            logger.error(f"标记回顾失败: {e}")
            return f"标记回顾时出错: {str(e)}"

def _need_confirm(action: str) -> str:
    """副作用工具的确认闸（2026-11-27）。

    模型必须先向用户复述、拿到明确同意，再带 `confirmed=true` 重新调用。
    只靠提示词约束时，模型「觉得用户已经同意了」就会直接动手；
    参数必填能逼它显式走这一步，也让日志里能看出它有没有确认过。
    """
    return (
        f"⚠️ 未执行：{action}会改动数据。"
        "请先向用户确认要做什么，得到明确同意（「对」「可以」「删吧」）后，"
        "再带 confirmed=true 重新调用这个工具。"
    )


@tool(description=(
    "创建一篇新笔记。参数 title 为笔记标题，content 为笔记内容"
    "（支持Markdown格式，可选，不传则只创建标题）。"
    "创建后会自动生成向量索引和智能标签。"
    "🔴 只有用户明确要求记下来时才调用，且必须传 confirmed=true；"
    "用户只是在讨论、没让你存时不要建。"
))
async def create_note_tool(title: str, content: str = "", confirmed: bool = False) -> str:
    """创建笔记工具"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"
    if not confirmed:
        return _need_confirm("创建笔记")
    from app.schemas.models import NoteCreate
    async with AsyncSessionLocal() as db:
        try:
            # 模型有时把整篇正文包进 ``` 再交过来，存进去就是一块代码。
            # 只在这种「整篇一个围栏」的退化形态下剥壳，真代码笔记不受影响
            payload = NoteCreate(title=title, content=strip_outer_fence(content))
            note = await init_manager.note_service.create_note(db, user_id, payload)
            return f"✅ 笔记创建成功！\n- 标题: {note.title}\n- ID: {note.id}\n- 标签和分类正在后台生成中..."
        except Exception as e:
            logger.error(f"创建笔记失败: {e}")
            return f"创建笔记时出错: {str(e)}"


@tool(description=(
    "修改一篇**笔记**的标题或正文。note_id 必填，先用 find_notes_tool 查到确切 ID。"
    "改正文二选一：① content = 整篇替换（**会覆盖原文**，只在用户说「重写」「改成…」时用）；"
    "② append = 在原文末尾追加（用户说「加一句」「补充一点」「后面接上」时用这个，不丢原文）。"
    "只改标题就只传 title。"
    "⚠️ 改不了计划：计划用 update_plan_tool。"
    "🔴 content 是整篇替换，会覆盖原文，调用前必须让用户确认，并传 confirmed=true。"
))
async def update_note_tool(
    note_id: str,
    title: str | None = None,
    content: str | None = None,
    append: str | None = None,
    confirmed: bool = False,
) -> str:
    """修改笔记：改标题 / 整篇替换正文 / 末尾追加"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    note_id = (note_id or "").strip()
    if not note_id:
        return "参数错误: 需要 note_id，先用 find_notes_tool 查到要改的那一篇"
    if content is not None and append is not None:
        return "参数错误: content（整篇替换）和 append（末尾追加）只能传一个"
    if title is None and content is None and append is None:
        return "参数错误: 至少要给一项 —— title / content / append"
    if not confirmed:
        return _need_confirm("修改笔记")

    from app.schemas.models import NoteUpdate

    async with AsyncSessionLocal() as db:
        try:
            existing = await init_manager.note_service.get_note(db, note_id, user_id)
            if not existing:
                return f"没找到这篇笔记（note_id={note_id}），先用 find_notes_tool 确认一下。"
            if existing.note_type == "plan":
                return f"《{existing.title}》是一条计划，不是笔记。改计划请用 update_plan_tool。"

            fields: dict = {}
            if title is not None:
                fields["title"] = title
            if content is not None:
                fields["content"] = strip_outer_fence(content)
            elif append is not None:
                base = (existing.content or "").rstrip()
                extra = append.strip()
                fields["content"] = f"{base}\n\n{extra}" if base else extra
            updated = await init_manager.note_service.update_note(
                db, note_id, user_id, NoteUpdate(**fields)
            )
        except Exception as e:
            logger.error(f"修改笔记失败: {e}")
            return f"修改笔记时出错: {e}"

    if not updated:
        return f"没找到这篇笔记（note_id={note_id}），可能刚被删了。"
    changed = "、".join(
        name
        for name, value in (("标题", title), ("正文", fields.get("content")))
        if value is not None
    )
    return f"✅ 已更新《{updated.title}》的{changed}"


@tool(description=(
    "把一篇**笔记**移入回收站。note_id 必填，先用 find_notes_tool 查到确切 ID。"
    "⚠️ **一次只能删一篇**：用户说「删掉那些」「清理一下」时，先把候选列出来让他挑，不要连着删。"
    "⚠️ 删除是**移入回收站**，30 天内可以在「回收站」里恢复 —— 回执要这么说，"
    "不要讲成永久删除把用户吓一跳。"
    "用户明确说「删掉那篇」就直接删；不确定是哪一篇时先问一句。"
    "⚠️ 删不了计划：计划用 delete_plan_tool。"
))
async def delete_note_tool(note_id: str, confirmed: bool = False) -> str:
    """删除笔记（一次一篇）"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    note_id = (note_id or "").strip()
    if not note_id:
        return "参数错误: 需要 note_id，先用 find_notes_tool 查到要删的那一篇"
    if not confirmed:
        return _need_confirm("删除笔记")

    async with AsyncSessionLocal() as db:
        try:
            existing = await init_manager.note_service.get_note(db, note_id, user_id)
            if not existing:
                return f"没找到这篇笔记（note_id={note_id}），可能已经删过了。"
            if existing.note_type == "plan":
                return f"《{existing.title}》是一条计划，不是笔记。删计划请用 delete_plan_tool。"
            title = existing.title
            deleted = await init_manager.note_service.delete_note(db, note_id, user_id)
        except Exception as e:
            logger.error(f"删除笔记失败: {e}")
            return f"删除笔记时出错: {e}"

    if not deleted:
        return f"没找到这篇笔记（note_id={note_id}），可能已经删过了。"
    return f"✅ 已把《{title}》移入回收站，30 天内可以在回收站里恢复"


@tool(description=(
    "把多篇**笔记**合并成一篇新笔记。"
    "note_ids 必填（2~10 个，先用 find_notes_tool 查到），title 是新笔记的标题。"
    "按传入顺序拼接，每篇正文前加上它原来的标题作为小标题。"
    "⚠️ 默认**保留原笔记**；只有用户明确说「合并完把原来的删掉」才传 delete_originals=true。"
    "合并后的新笔记会重新生成向量索引，原笔记不动。"
))
async def merge_notes_tool(
    note_ids: list[str], title: str, delete_originals: bool = False, confirmed: bool = False
) -> str:
    """合并多篇笔记（默认保留原件，先建后删）"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    ids = [str(item).strip() for item in (note_ids or []) if str(item).strip()]
    if len(ids) < 2:
        return "参数错误: 至少要两篇才能合并，先用 find_notes_tool 确认 note_id"
    if len(ids) > 10:
        return f"参数错误: 一次最多合并 10 篇（收到 {len(ids)} 篇），先筛掉不要的"

    title = (title or "").strip()
    if not title:
        return "参数错误: 需要给合并后的笔记一个标题"
    if not confirmed:
        return _need_confirm("合并笔记")

    from app.schemas.models import NoteCreate

    async with AsyncSessionLocal() as db:
        try:
            found, missing, skipped = [], [], []
            for note_id in ids:
                note = await init_manager.note_service.get_note(db, note_id, user_id)
                if not note:
                    missing.append(note_id)
                elif note.note_type == "plan":
                    skipped.append(note.title)
                else:
                    found.append(note)
            if len(found) < 2:
                return (
                    f"只找到 {len(found)} 篇可合并的笔记，至少要两篇。"
                    f"没找到: {', '.join(missing) or '无'}；计划跳过: {', '.join(skipped) or '无'}"
                )

            sections = []
            for note in found:
                body = (note.content or "").strip()
                sections.append(f"## {note.title}\n\n{body}" if body else f"## {note.title}")
            merged = "\n\n".join(sections)
            # 🔴 先建后删：建失败时原件还在，不会出现「删了一半、新的没成」
            created = await init_manager.note_service.create_note(
                db, user_id, NoteCreate(title=title, content=merged)
            )
            deleted = 0
            if delete_originals:
                for note in found:
                    if await init_manager.note_service.delete_note(db, note.id, user_id):
                        deleted += 1
        except Exception as e:
            logger.error(f"合并笔记失败: {e}")
            return f"合并笔记时出错: {e}"

    lines = [f"✅ 已合并 {len(found)} 篇为《{created.title}》（{len(merged)} 字，ID: {created.id}）"]
    if missing:
        lines.append(f"⚠️ {len(missing)} 个 ID 没找到，已跳过：{', '.join(missing)}")
    if skipped:
        lines.append(f"⚠️ 跳过了 {len(skipped)} 条计划：{', '.join(skipped)}")
    if delete_originals:
        lines.append(f"原笔记已移入回收站 {deleted} 篇（30 天内可恢复）。")
    else:
        lines.append("原笔记**保留**未删，需要删掉再说一声。")
    return "\n".join(lines)


@tool(description=(
    "把用户随口说的一句话记成**今日碎片**（灵感、想法、待验证的点、临时要记住的事）。"
    "用户说「记一下：X」「记录个灵感」「帮我存一句」「随手记」时用本工具。"
    "只需要传 text —— **原话照录，不要改写、不要总结、不要替他起标题**。"
    "⚠️ 碎片**还不是笔记**：不进笔记列表、不被检索。用户之后可以在「每日回顾」页一键把它转成笔记，"
    "所以回执里必须说「已存为碎片」，**不要**说成「已存为笔记」。"
    "⚠️ 带时间安排的（「明天要做 X」「提醒我周五交」）用 create_plan_tool；"
    "用户明确要写一篇有结构的笔记（「帮我写一篇关于 X 的笔记」）时用 create_note_tool。"
))
async def save_fragment_tool(text: str) -> str:
    """把一句灵感存成今日碎片（转正后才成为笔记）"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    cleaned = (text or "").strip()
    if not cleaned:
        return "参数错误: text 不能为空，把用户说的那句原话传进来"

    async with AsyncSessionLocal() as db:
        try:
            fragment = await init_manager.note_service.create_fragment(db, user_id, cleaned)
        except Exception as e:
            logger.error(f"记录碎片失败: {e}")
            return f"记录碎片时出错: {e}"

    return (
        f"✅ 已记到今天的碎片里：《{fragment.title}》\n"
        "   它还不是笔记 —— 在「每日回顾」页可以一键转成笔记。"
    )


@tool(description=(
    "创建一条**单日计划**（待办事项）。title 是计划内容，必填；"
    "plan_date 是这条计划归属的日期，格式 YYYY-MM-DD，留空表示今天；"
    "content 可选，补充说明。"
    "start / end 是时段，格式 HH:MM（如 09:00、15:30）；"
    "duration 是**持续时长（分钟）**，用户说「这事要两个小时」「排 90 分钟」时填 120 / 90；"
    "说了起止区间（「九点到十点半」）就填 end，别同时填 duration —— 后端会按区间折算时长；"
    "两者都不填表示只有开始时间、没有预计结束。"
    "priority 只填 normal 或 urgent，用户说「急」「重要」「别忘了」时填 urgent。"
    "⚠️ 用户只说「下午」「下班前」这类没有确切时刻的说法时，start 一律留空，"
    "**不要自己编一个时间**。"
    "⚠️ 分清两种意图：用户说「记一下要做 X」「明天提醒我做 X」用本工具；"
    "用户要保存一段知识/资料时用 create_note_tool。"
    "🔴 **只在用户确认后才能调用**：口述里常有错字、日期和时段也容易听岔，"
    "必须先把「标题 / 日期 / 时段」复述出来让用户核对，得到明确同意（「对」「可以」「建吧」）"
    "再调用。用户只是在描述安排、还没表态时**不得调用**，也不要说「已记下」。"
    "一次口述里有多条时，逐条列清后一次性确认，超过 8 条分批。"
))
async def create_plan_tool(
    title: str,
    plan_date: str = "",
    content: str = "",
    start: str = "",
    end: str = "",
    duration: int = 0,
    priority: str = "normal",
    confirmed: bool = False,
) -> str:
    """创建计划工具"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    cleaned = (title or "").strip()
    if not cleaned:
        return "参数错误: title 不能为空"
    if not confirmed:
        return _need_confirm("创建计划")

    try:
        target = _parse_date_bound(plan_date, end_of_day=False)
    except ValueError as e:
        return f"参数错误: {e}"

    from app.schemas.models import PlanCreate

    async with AsyncSessionLocal() as db:
        try:
            plan = await init_manager.note_service.create_plan(
                db,
                user_id,
                PlanCreate(
                    title=cleaned,
                    plan_date=target.date() if target else None,
                    content=content or "",
                    start=start or None,
                    end=end or None,
                    # 0 是「没给」，不是「零分钟」—— 零分钟的计划没有意义
                    duration=duration if duration and duration > 0 else None,
                    priority="urgent" if (priority or "").lower() == "urgent" else "normal",
                ),
            )
            when = f"{plan.plan_date}"
            if plan.plan_start:
                when += f" {plan.plan_start}" + (f"-{plan.plan_end}" if plan.plan_end else "")
            flag = "（紧急）" if plan.plan_priority == "urgent" else ""
            receipt = f"✅ 已加入计划：{when}《{plan.title}》{flag}（未完成）"

            # 🔴 时段解析失败必须说出来。`_parse_clock` 对「下午三点」「下班前」一律
            #    返回 None（不猜），而 create_plan 又不报错 —— 不说的话用户看到
            #    「已加入计划」就以为时段记下了，实际库里是空的。
            dropped = []
            if (start or "").strip() and plan.plan_start is None:
                dropped.append(f"开始时间「{start}」没识别")
            if (end or "").strip() and plan.plan_end is None:
                dropped.append(f"结束时间「{end}」没识别")
            if dropped:
                receipt += (
                    f"\n⚠️ {'；'.join(dropped)}，已按「无时段」创建。"
                    "需要精确时间的话，问用户具体几点，再用 HH:MM 重建或改这条。"
                )
            return receipt
        except Exception as e:
            logger.error(f"创建计划失败: {e}")
            return f"创建计划时出错: {e}"

@tool(description=(
    "查看**计划**（待办）清单，按日期分组返回，并标注完成状态。"
    "date_from / date_to 为 YYYY-MM-DD，留空默认「今天前 30 天 ~ 今天后 60 天」。"
    "用户问「今天有什么安排」「这周的计划」「还有哪些没做完」时用本工具；"
    "问笔记内容或知识时不要用（那是 search_knowledge / find_notes 的活）。"
))
async def list_plans_tool(date_from: str = "", date_to: str = "") -> str:
    """查看计划清单工具"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    try:
        start = _parse_date_bound(date_from, end_of_day=False)
        end = _parse_date_bound(date_to, end_of_day=True)
    except ValueError as e:
        return f"参数错误: {e}"

    async with AsyncSessionLocal() as db:
        try:
            plans = await init_manager.note_service.list_plans(
                db,
                user_id,
                start.date() if start else None,
                end.date() if end else None,
            )
        except Exception as e:
            logger.error(f"查询计划失败: {e}")
            return f"查询计划时出错: {e}"

    if not plans:
        return "这段时间没有计划。要新建的话直接说「记一下今天要做 X」。"

    grouped: dict[str, list] = {}
    for plan in plans:
        grouped.setdefault(plan.plan_date or "未定日期", []).append(plan)

    done = sum(1 for p in plans if p.plan_done)
    lines = [f"共 {len(plans)} 条计划（已完成 {done} 条）"]
    today = datetime.date.today()

    for day, items in grouped.items():
        label = day
        try:
            parsed = datetime.date.fromisoformat(day)
        except ValueError:
            pass
        else:
            label = f"{day} 周{'一二三四五六日'[parsed.weekday()]}"
            if parsed == today:
                label += "（今天）"

        lines.append("")
        lines.append(label)
        for plan in items:
            mark = "x" if plan.plan_done else " "
            # 时间放标题前：模型转述成列表时自然按时间讲，不用自己再排一遍
            when = ""
            if plan.plan_start:
                when = f"{plan.plan_start}"
                if plan.plan_end:
                    when += f"-{plan.plan_end}"
                when += " "
            flag = "🔴紧急 " if plan.plan_priority == "urgent" else ""
            # 带 plan_id：改/删都要用它定位。模型记不住序号，第二次查询顺序又可能变，
            # 只给序号会让「把第 2 条挪到明天」改错行。
            lines.append(f"- [{mark}] {when}{flag}{plan.title}  (plan_id: {plan.id})")

    return "\n".join(lines)


@tool(description=(
    "修改一条已有**计划**（改标题 / 挪日期 / 改时段 / 改时长 / 改紧急度 / 勾完成）。"
    "plan_id 必填，先用 list_plans_tool 查到它。**只传要改的字段**，不传的保持原样。"
    "plan_date 用 YYYY-MM-DD；start/end 用 HH:MM；duration 是分钟数（「改成两小时」传 120）；"
    "priority 只填 normal 或 urgent；done 传 true/false。"
    "⚠️ 用户说「取消 / 删掉某条」不要用本工具，用 delete_plan_tool。"
    "⚠️ 只认计划，改不了笔记。"
))
async def update_plan_tool(
    plan_id: str,
    title: str = "",
    plan_date: str = "",
    start: str = "",
    end: str = "",
    duration: int = 0,
    priority: str = "",
    done: bool | None = None,
    confirmed: bool = False,
) -> str:
    """更新计划工具（勾完成 / 挪日期 / 改时段 / 改标题）"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    plan_id = (plan_id or "").strip()
    if not plan_id:
        return "参数错误: 需要 plan_id，先用 list_plans_tool 查到要改的那条"
    # 勾完成是高频低风险动作，不设闸；改标题/日期/时段会动到用户安排，必须确认
    if not confirmed and (title or plan_date or start or end or duration or priority):
        return _need_confirm("修改计划")

    target_date = None
    if (plan_date or "").strip():
        try:
            bound = _parse_date_bound(plan_date, end_of_day=False)
        except ValueError as e:
            return f"参数错误: {e}"
        target_date = bound.date() if bound else None

    cleaned_priority = (priority or "").strip().lower()
    from app.schemas.models import PlanUpdate

    payload = PlanUpdate(
        title=(title or "").strip() or None,
        plan_date=target_date,
        start=(start or "").strip() or None,
        end=(end or "").strip() or None,
        # 0 = 没给。工具不暴露「清空时长」，那是罕见操作，前端能做
        duration=duration if duration and duration > 0 else None,
        priority=cleaned_priority if cleaned_priority in ("normal", "urgent") else None,
        plan_done=done,
    )

    changed = [
        label
        for label, value in (
            ("标题", payload.title),
            ("日期", payload.plan_date),
            ("开始时间", payload.start),
            ("结束时间", payload.end),
            ("时长", payload.duration),
            ("紧急度", payload.priority),
            ("完成状态", payload.plan_done),
        )
        if value is not None
    ]
    if not changed:
        return "参数错误: 没有要改的字段（title / plan_date / start / end / duration / priority / done 至少传一个）"

    async with AsyncSessionLocal() as db:
        try:
            plan = await init_manager.note_service.update_plan(db, plan_id, user_id, payload)
        except Exception as e:
            logger.error(f"更新计划失败: {e}")
            return f"更新计划时出错: {e}"

    if plan is None:
        return (
            f"没找到这条计划（plan_id={plan_id}）。"
            "可能已被删除，或者它其实是笔记 —— 用 list_plans_tool 再确认一次。"
        )

    when = f"{plan.plan_date}"
    if plan.plan_start:
        when += f" {plan.plan_start}" + (f"-{plan.plan_end}" if plan.plan_end else "")
    flag = " 🔴紧急" if plan.plan_priority == "urgent" else ""
    state = "已完成" if plan.plan_done else "未完成"
    receipt = (
        f"✅ 已更新计划《{plan.title}》：{when}{flag}（{state}）\n"
        f"   改了：{'、'.join(changed)}"
    )

    # 与 create_plan_tool 同一口径：时段解析失败必须说出来，不能静默丢
    dropped = []
    if payload.start and plan.plan_start is None:
        dropped.append(f"开始时间「{payload.start}」没识别")
    if payload.end and plan.plan_end is None:
        dropped.append(f"结束时间「{payload.end}」没识别")
    if dropped:
        receipt += f"\n⚠️ {'；'.join(dropped)}，这条现在没有时段"
    return receipt


@tool(description=(
    "删除一条**计划**。plan_id 必填，先用 list_plans_tool 查到。"
    "⚠️ 只删计划，删不了笔记。"
    "用户已经明确说「删掉 / 取消那条」就直接删；只是抱怨或犹豫时先问一句再删。"
))
async def delete_plan_tool(plan_id: str, confirmed: bool = False) -> str:
    """删除计划工具"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    plan_id = (plan_id or "").strip()
    if not plan_id:
        return "参数错误: 需要 plan_id，先用 list_plans_tool 查到要删的那条"
    if not confirmed:
        return _need_confirm("删除计划")

    async with AsyncSessionLocal() as db:
        try:
            # 先取标题：删完就拿不到了，回执里得说清删的是哪条
            existing = await init_manager.note_service.get_note(db, plan_id, user_id)
            title = existing.title if existing else ""
            deleted = await init_manager.note_service.delete_plan(db, plan_id, user_id)
        except Exception as e:
            logger.error(f"删除计划失败: {e}")
            return f"删除计划时出错: {e}"

    if not deleted:
        return f"没找到这条计划（plan_id={plan_id}），可能已经删过了。"
    return f"✅ 已删除计划《{title}》" if title else "✅ 已删除这条计划"

@tool(description="获取某篇笔记的关联推荐，包括语义相似的笔记和知识库文档。参数 note_id 为笔记ID，top_k 为返回数量（默认3）。")
async def get_related_notes_tool(note_id: str, top_k: int = 3) -> str:
    """关联笔记推荐工具"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"
    async with AsyncSessionLocal() as db:
        try:
            related = await init_manager.note_service.get_related_notes(db, note_id, user_id, top_k=top_k)
            if not related:
                return "未找到关联笔记或知识库文档"
            lines = [f"🔗 关联推荐（共 {len(related)} 项）\n"]
            for i, item in enumerate(related, 1):
                source_label = "📝 笔记" if item['source'] == 'note' else "📚 知识库"
                lines.append(f"{i}. {source_label} — {item['title']}")
                lines.append(f"   相似度: {item['similarity']}")
                lines.append(f"   预览: {item['content_preview'][:100]}...\n")
            return "\n".join(lines)
        except Exception as e:
            logger.error(f"获取关联推荐失败: {e}")
            return f"获取关联推荐时出错: {str(e)}"


# ── 记忆工具（2026-11-12）───────────────────────────────────────────────
#
# 🔴 三个工具的 description 就是「准入规则」本身。
# 服务层不做事后过滤（关键词黑名单会误伤「排查余额扣减的 bug」这种真经验），
# 能不能守住边界，全看模型有没有被明确告知边界。


@tool(description=(
    "记住一条**靠试错才得到**的经验，供以后复用。\n"
    "✅ 只记四类：① 故障根因；② 提过但被证伪的假设；③ 文档里没写的隐性陷阱；④ 重要决策的理由。\n"
    "❌ **绝对不要记**：系统当前配置、账号余额、库存、表结构、文件清单、"
    "以及任何能用工具实时查到的状态 —— 存下来只会变成一份会过期的副本。\n"
    "purpose 写「这条用来避免什么」（例：避免再踩 Text 列不能有默认值的坑）；"
    "**不要写「遇到 X 就做 Y」这类步骤** —— 记忆提供判断依据，不是执行脚本。\n"
    "content 只写结论，不要抄原文。\n"
    "kind **必须选一个**：root_cause / refuted_hypothesis / trap / decision。\n"
    "它决定这条记忆以后能不能自动想起来 —— 根因和决定会进常驻层，坑和证伪留在观察层。\n"
    "⚠️ 余额、库存、配置这类实时状态即使不该记，也要先追问用户想干什么"
    "（存成快照 / 设提醒 / 只是告知），不要用一句「我不存」结束对话。"
))
async def remember_tool(
    purpose: str,
    content: str,
    kind: str = "trap",
    note_id: str = "",
) -> str:
    """写入一条记忆。note_id 可传，作为这条结论的来源证据。"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    from app.services.memory_service import memory_service

    evidence = [{"type": "note", "id": note_id}] if note_id else None
    async with AsyncSessionLocal() as db:
        try:
            result = await memory_service.remember(
                db, user_id,
                # source 不再由模型选（2026-11-20）：对话里得到的一律算 agent。
                # 改前 B1 三次全部标成 external → T3 → 永远进不了 L1，
                # 而工具描述里根本没有判据能区分这两种。
                purpose=purpose, content=content, kind=kind, source="agent",
                evidence_refs=evidence,
            )
        except Exception as e:
            logger.error(f"写入记忆失败: {e}")
            return f"写入记忆时出错: {str(e)}"

    if result["action"] == "rejected":
        return f"没有记录：{result['reason']}"
    if result["action"] == "duplicate":
        return "这条已经记过了，已累加一次引用。"
    return f"记下了（{result['id'][:8]}）。"


@tool(description=(
    "回忆过去积累的经验：故障结论、踩过的坑、做过的决定、用户的稳定偏好。\n"
    "用户说「之前不是说过吗」「上次那个问题怎么解决的」「你记得吗」时先调它，"
    "再去查笔记 —— 记忆里是已经推理过的结论，比重新翻原文快。\n"
    "query 用具体问题，不要只给一个词。"
))
async def recall_tool(query: str, top_k: int = 5) -> str:
    """按需召回记忆。"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    from app.services.memory_service import memory_service

    async with AsyncSessionLocal() as db:
        try:
            hits = await memory_service.recall(db, user_id, query, top_k=top_k)
        except Exception as e:
            logger.error(f"召回记忆失败: {e}")
            return f"召回记忆时出错: {str(e)}"

    if not hits:
        return "没有相关的历史经验。"

    lines = [f"找到 {len(hits)} 条相关经验：\n"]
    for i, m in enumerate(hits, 1):
        tag = {"T3": "外部来源", "T1": "用户陈述"}.get(m.trust_level or "", "")
        suffix = f"（{tag}，仅供参考）" if tag else ""
        lines.append(f"{i}. [{m.kind}] {m.purpose}{suffix}")
        # 🔴 必须带 memory_id（2026-11-14）：`forget_tool` 只认这个 ID，
        # 此前这里只给序号，模型只能拿「1」去删，永远删不掉 ——
        # 用户看到的就是「recall 找到了，但忘不掉」。
        lines.append(f"   memory_id: {m.id}")
        lines.append(f"   {m.content}")
    lines.append("")
    lines.append("（要删除某条，用 forget_tool 传上面那串完整 memory_id；序号不是 ID。）")
    return "\n".join(lines)


@tool(description=(
    "删除一条记忆。memory_id 必填，**必须是 recall_tool 返回的完整 36 位 ID**。\n"
    "⚠️ 序号（「1」「第 2 条」）不是 ID，不要拿序号当 memory_id。\n"
    "⚠️ 一次只能删一条；用户只说「刚才那条」「把关于 X 的都忘了」、指代不明确时，"
    "先用 recall_tool 列出候选（标题 + 日期），让用户确认到底是哪一条，不要猜、不要连着删。"
))
async def forget_tool(memory_id: str) -> str:
    """软删一条记忆。"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    # 🔴 在进服务层之前挡住「序号当 ID」：服务层只会回「没找到」，
    # 模型会以为是自己记错了 ID，然后再猜一次 —— 死循环。
    # 模型偶尔会把序号传成数字，先 str 化，避免 `.strip` 直接炸。
    memory_id = str(memory_id or "").strip()
    try:
        uuid.UUID(memory_id)
    except (ValueError, AttributeError, TypeError):
        return (
            "memory_id 不合法：必须传 recall_tool 返回的完整 36 位 ID，"
            "不能传序号（1 / 第2条）或自己拼的短 ID。请先 recall_tool 查到确切 ID。"
        )

    from app.services.memory_service import memory_service

    async with AsyncSessionLocal() as db:
        try:
            ok = await memory_service.forget(db, user_id, memory_id)
        except Exception as e:
            logger.error(f"删除记忆失败: {e}")
            return f"删除记忆时出错: {str(e)}"
    return "已删除。" if ok else f"没找到这条记忆（memory_id={memory_id}）。"


@tool(description=(
    "读取一个技能的完整操作说明。"
    "技能是「做事的口径」（周报怎么写、会议纪要抽哪几类、笔记怎么重排），"
    "不是新的取数能力 —— 步骤里要用的仍然是 find_notes_tool / search_knowledge_tool 等。"
    "当用户的需求属于某个技能、而本轮提示词里没有注入它的正文时使用。"
    "name 必须是提示词「可用技能」列表里的英文名（如 weekly-report），不要自己翻译成中文。"
))
async def load_skill_tool(name: str) -> str:
    """按名字返回技能正文（优先用当前用户改过的版本）。"""
    from app.services import skill_override_service
    from app.services.skill_service import skill_service

    user_id = get_current_user_id_from_context() or ""
    overrides = {}
    if user_id:
        try:
            async with AsyncSessionLocal() as db:
                overrides = await skill_override_service.as_map(db, user_id)
        except Exception as e:
            # 覆盖层读不到就退回内置：技能本身还能用，不该因为查库失败整轮失败
            logger.error(f"【技能】读取用户覆盖失败，已退回内置版本: {e}")

    skill = skill_service.get(name, overrides)
    if skill is None:
        available = ", ".join(s.name for s in skill_service.effective(overrides)) or "（无）"
        return f"没有这个技能：{name}。可用技能：{available}"

    # 用标签包起来：模型对「这是一段操作说明」和「这是用户说的话」区分得更清楚，
    # 也方便日志里一眼看出本轮加载了什么。
    return f"<skill name=\"{skill.name}\">\n{skill.body}\n</skill>"
