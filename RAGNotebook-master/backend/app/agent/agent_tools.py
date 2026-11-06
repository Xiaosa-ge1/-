import datetime
from contextvars import ContextVar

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

current_user_id_var: ContextVar[str] = ContextVar('current_user_id', default=None)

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

@tool(description=(
    "在用户的「全部知识」中做语义检索，同时覆盖笔记与知识库文档，返回最相关的资料片段。"
    "当用户的问题需要依据其个人资料回答时使用（如「我之前记过什么」「帮我查一下」）。"
    "参数 query 为检索词，建议用关键词而非整句话；top_k 为返回条数（默认5）。"
    "返回结果带 [1][2] 编号，回答时请在关键结论后标注对应编号。"
))
async def search_knowledge_tool(query: str, top_k: int = 5) -> str:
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
        return "未找到相关内容"

    # 返回文本内嵌 source_id，供调用方解析回结构化来源（ContextVar 跨不过 LangGraph 子任务边界）
    return format_for_model(items)


@tool(description=(
    "根据 source_id 取回某条资料的完整内容。"
    "当检索到的片段信息不足、需要看全文上下文时使用（如片段被截断、结论缺少依据）。"
    "参数 source_id 取自检索结果中标注的 source_id 值，形如 note:xxx 或 kb:xxx。"
))
async def get_document_detail_tool(source_id: str) -> str:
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
    "按条件精确查询笔记，返回「符合条件的总条数、分类分布、明细列表」。"
    "用户问「有几篇」「上周/这个月写了什么」「标题里带某词的有哪些」「某分类下有哪些笔记」时"
    "必须用本工具，**不要用 search_knowledge_tool** —— 后者是语义相似度检索，只保证相关、不保证找全。"
    "参数：keyword 关键词（同时匹配标题与正文，按字面包含）；"
    "since/until 创建时间范围，格式 YYYY-MM-DD，含端点；"
    "category 分类，取值 work/study/life/project；limit 明细条数上限（默认20，不影响总条数）。"
    "返回值里「标题命中」是标题含该词的条数，「正文命中」是正文含该词的条数："
    "问「标题里带某词」看前者，问「提到某词」看后者。"
))
async def find_notes_tool(
    keyword: str = "",
    since: str = "",
    until: str = "",
    category: str = "",
    limit: int = 20,
) -> str:
    """
    精确查询工具：走 SQL，保证「不漏」

    与 `search_knowledge_tool` 是两条互补的路：
      - `search_knowledge_tool`：语义召回 top-k，回答「哪几条最像」
      - `find_notes_tool`：条件筛选全量，回答「符合条件的有几条」

    🔴 返回格式刻意用 `1.` 而不是 `[1]`：
    `parse_sources_from_text` 的正则是 `^\\[(\\d+)\\] 笔记《…》(source_id: …)`，
    用 `[1]` 会让清单被当成「引用来源」进账本 —— 计数问题会凭空多出一批
    没有 snippet 的来源，裁判只能判「不支持」，污染引用支持率。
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

@tool(description=(
    "创建一篇新笔记。参数 title 为笔记标题，content 为笔记内容"
    "（支持Markdown格式，可选，不传则只创建标题）。"
    "创建后会自动生成向量索引和智能标签。"
))
async def create_note_tool(title: str, content: str = "") -> str:
    """创建笔记工具"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"
    from app.schemas.models import NoteCreate
    async with AsyncSessionLocal() as db:
        try:
            payload = NoteCreate(title=title, content=content)
            note = await init_manager.note_service.create_note(db, user_id, payload)
            return f"✅ 笔记创建成功！\n- 标题: {note.title}\n- ID: {note.id}\n- 标签和分类正在后台生成中..."
        except Exception as e:
            logger.error(f"创建笔记失败: {e}")
            return f"创建笔记时出错: {str(e)}"

@tool(description=(
    "创建一条**单日计划**（待办事项）。title 是计划内容，必填；"
    "plan_date 是这条计划归属的日期，格式 YYYY-MM-DD，留空表示今天；"
    "content 可选，补充说明。"
    "start / end 是时段，格式 HH:MM（如 09:00、15:30），end 可留空表示只有开始时间；"
    "priority 只填 normal 或 urgent，用户说「急」「重要」「别忘了」时填 urgent。"
    "⚠️ 用户只说「下午」「下班前」这类没有确切时刻的说法时，start 一律留空，"
    "**不要自己编一个时间**。"
    "⚠️ 分清两种意图：用户说「记一下要做 X」「明天提醒我做 X」用本工具；"
    "用户要保存一段知识/资料时用 create_note_tool。"
))
async def create_plan_tool(
    title: str,
    plan_date: str = "",
    content: str = "",
    start: str = "",
    end: str = "",
    priority: str = "normal",
) -> str:
    """创建计划工具"""
    user_id = get_current_user_id_from_context()
    if not user_id:
        return "错误: 无法确定用户身份"

    cleaned = (title or "").strip()
    if not cleaned:
        return "参数错误: title 不能为空"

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
                    priority="urgent" if (priority or "").lower() == "urgent" else "normal",
                ),
            )
            when = f"{plan.plan_date}"
            if plan.plan_start:
                when += f" {plan.plan_start}" + (f"-{plan.plan_end}" if plan.plan_end else "")
            flag = "（紧急）" if plan.plan_priority == "urgent" else ""
            return f"✅ 已加入计划：{when}《{plan.title}》{flag}（未完成）"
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
            lines.append(f"- [{mark}] {when}{flag}{plan.title}")

    return "\n".join(lines)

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
