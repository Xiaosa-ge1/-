"""
回顾服务层 —— 艾宾浩斯间隔重复算法 + 回顾问题生成。
"""
import json
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger_handler import logger
from app.models.note import Note, is_note_row, not_deleted
from app.models.review_log import ReviewLog
from app.models.review_record import ReviewRecord
from app.models.review_settings import ReviewSettings
from app.schemas.models import ReviewSettingsUpdate
from app.utils.input_sanitizer import strip_highlight_tags

# 艾宾浩斯间隔重复数组（天）
INTERVALS = [1, 2, 4, 7, 15, 30]

#: 没配置过时使用的内置规则。🔴 2026-11-22 改定：**默认全不复习**。
#: 此前的「学习/技术 + 关键词兜底」是 AI 替用户做决定 —— 标签打得准不准
#: 用户根本不知道，队列里混进一堆不需要背的东西。现在复习完全由用户
#: 逐篇开关（笔记列表 / 编辑器都有入口），规则页只留「每篇出几道题」。
#: `should_review_by_default` 保留：它决定**新建笔记**的初始开关，
#: 内置默认为空 = 全 False；老用户如果留过非空配置，仍按他的配置来。
DEFAULT_REVIEW_SETTINGS = {
    "enabled_categories": [],
    "enabled_tags": [],
    "enabled_keywords": [],
    "default_question_count": 3,
}


def should_review_by_default(
    category: str | None,
    tags: list[str] | None,
    title: str,
    settings: dict,
) -> bool:
    """按用户规则判断一篇**新建**笔记是否默认进复习。纯函数，便于单测。

    三层命中：分类 → 标签 → 关键词（对标题+标签做包含匹配）。
    关键词用包含而不是相等，因为标签常是「RAG 检索」这种带修饰的写法。
    """
    cat = (category or "").strip().lower()
    wanted_cats = {str(c).strip().lower() for c in (settings.get("enabled_categories") or [])}
    if cat and cat in wanted_cats:
        return True

    tag_list = [str(t).strip().lower() for t in (tags or []) if str(t).strip()]
    wanted_tags = {str(t).strip().lower() for t in (settings.get("enabled_tags") or [])}
    if any(t in wanted_tags for t in tag_list):
        return True

    haystack = " ".join([title or "", *(str(t) for t in (tags or []))]).lower()
    keywords = [str(k).strip().lower() for k in (settings.get("enabled_keywords") or []) if str(k).strip()]
    return any(k in haystack for k in keywords)


def get_next_interval(review_count: int) -> int:
    """
    根据回顾次数返回下一次回顾间隔天数。
    超出预定义数组后固定使用 30 天间隔。
    """
    if review_count < len(INTERVALS):
        return INTERVALS[review_count]
    return INTERVALS[-1]


def _parse_question_payload(raw: str, count: int) -> list[dict]:
    """把 LLM 的多题输出解析成结构化题目。纯函数，不依赖模型，便于单测。

    做三件防御：剥掉 markdown 代码块与前言、兼容模型偶尔返回单个对象、
    丢掉答案不在选项里的题（那题判不了分，给用户等于坑他）。
    """
    text = (raw or "").strip()
    if "```json" in text:
        text = text.split("```json", 1)[1].split("```", 1)[0].strip()
    elif "```" in text:
        text = text.split("```", 1)[1].split("```", 1)[0].strip()

    starts = [i for i in (text.find("["), text.find("{")) if i >= 0]
    if not starts:
        raise ValueError("输出里没有 JSON")
    data = json.loads(text[min(starts):])
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("题目不是数组")

    questions = []
    for item in data[:count]:
        if not isinstance(item, dict):
            continue
        choices_raw = item.get("choices")
        if not isinstance(choices_raw, list):
            continue
        question = str(item.get("question") or "").strip()
        choices = [str(c).strip() for c in choices_raw if str(c).strip()]
        answer = str(item.get("answer") or "").strip()
        if not question or not answer or len(choices) < 2 or answer not in choices:
            continue
        questions.append({
            "question": question,
            "choices": choices,
            "answer": answer,
            "evidence": str(item.get("evidence") or "").strip(),
        })
    return questions


class ReviewService:
    """
    回顾服务 —— 负责今日回顾查询、标记已回顾、生成 LLM 回顾问题。
    """

    # ------------------------------------------------------------------
    # 复习默认规则（用户级配置）
    # ------------------------------------------------------------------

    async def get_settings(self, db: AsyncSession, user_id: str) -> dict:
        """没配置过就返回内置默认，不落库 —— 新用户零迁移成本。"""
        row = (await db.execute(
            select(ReviewSettings).where(ReviewSettings.user_id == user_id)
        )).scalar_one_or_none()
        if not row:
            return {**DEFAULT_REVIEW_SETTINGS, "is_custom": False}
        return {
            "enabled_categories": list(row.enabled_categories or []),
            "enabled_tags": list(row.enabled_tags or []),
            "enabled_keywords": list(row.enabled_keywords or []),
            "default_question_count": row.default_question_count or 3,
            "is_custom": True,
        }

    async def update_settings(
        self, db: AsyncSession, user_id: str, payload: ReviewSettingsUpdate
    ) -> dict:
        """只改传进来的字段；空列表是合法值（等于「这类都不默认加入」）。"""
        data = payload.model_dump(exclude_none=True)
        row = (await db.execute(
            select(ReviewSettings).where(ReviewSettings.user_id == user_id)
        )).scalar_one_or_none()
        if row is None:
            row = ReviewSettings(user_id=user_id, **{**DEFAULT_REVIEW_SETTINGS, **data})
            db.add(row)
        else:
            for key, value in data.items():
                # JSON 列必须整体赋值：原地 append 不会被 ORM 追踪
                setattr(row, key, value)
        await db.commit()
        return await self.get_settings(db, user_id)

    async def default_review_enabled(
        self,
        db: AsyncSession,
        user_id: str,
        title: str,
        category: str | None,
        tags: list[str] | None,
    ) -> bool:
        """新建笔记时按规则定开关。显式传过开关的笔记不走这里。"""
        settings = await self.get_settings(db, user_id)
        return should_review_by_default(category, tags, title, settings)

    async def effective_question_count(
        self, db: AsyncSession, user_id: str, per_note: int | None
    ) -> int:
        """本篇覆盖值优先，没设就取全局默认。"""
        if per_note is not None:
            return per_note
        settings = await self.get_settings(db, user_id)
        return int(settings.get("default_question_count") or 3)

    async def recompute(self, db: AsyncSession, user_id: str, dry_run: bool = True) -> dict:
        """按当前规则**补齐**已有笔记，供设置页显式调用。

        两条刻意的设计：
        - **只开不关**：命中且当前关闭 → 打开；未命中或已打开的绝不动。
          否则一次点击会把用户逐篇挑出来的结果全打乱。
        - **分散到期**：这些笔记的记录大多停在 11-05 已逾期，一次性放行
          会让 36 篇同时涌进今天。按 index % 7 摊到未来一周。
        """
        settings = await self.get_settings(db, user_id)
        rows = (await db.execute(
            select(Note.id, Note.title, Note.category, Note.tags, Note.review_enabled)
            .where(
                Note.user_id == user_id,
                is_note_row(),
                not_deleted(),
                Note.content.isnot(None),
                func.trim(Note.content) != "",
                # 用户手动关掉的笔记不补齐 —— 那条是明确表达，不该被规则覆盖。
                # 历史行 source 为 NULL，视为「系统定的」，可以补。
                or_(Note.review_source.is_(None), Note.review_source != "manual"),
            )
        )).all()
        matched = [
            r for r in rows
            if should_review_by_default(r.category, r.tags, r.title or "", settings)
        ]
        to_enable = [r for r in matched if not bool(r.review_enabled)]
        ids = [r.id for r in to_enable]

        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        overdue = 0
        if ids:
            overdue = (await db.execute(
                select(func.count()).select_from(ReviewRecord).where(
                    ReviewRecord.note_id.in_(ids),
                    ReviewRecord.next_review_at < today,
                )
            )).scalar_one() or 0

        result = {
            "dry_run": dry_run,
            "matched": len(matched),
            "would_enable": len(to_enable),
            "overdue_spread": int(overdue),
            "enabled": 0,
            "spread": 0,
            "sample": [(r.title or "")[:30] for r in to_enable[:5]],
        }
        if dry_run or not ids:
            return result

        await db.execute(
            update(Note).where(Note.id.in_(ids)).values(review_enabled=True)
        )
        existing = (await db.execute(
            select(ReviewRecord).where(ReviewRecord.note_id.in_(ids))
        )).scalars().all()
        by_note = {rec.note_id: rec for rec in existing}

        spread = 0
        for index, note_id in enumerate(ids):
            next_at = today + timedelta(days=index % 7)
            rec = by_note.get(note_id)
            if rec is None:
                db.add(ReviewRecord(
                    id=str(uuid.uuid4()), note_id=note_id, user_id=user_id,
                    next_review_at=next_at, interval_days=INTERVALS[0], review_count=0,
                ))
                spread += 1
            elif rec.next_review_at and rec.next_review_at < today:
                rec.next_review_at = next_at
                spread += 1
        await db.commit()

        result["enabled"] = len(ids)
        result["spread"] = spread
        logger.info(
            f"【复习规则补齐】user_id={user_id} 打开 {len(ids)} 篇，分散 {spread} 条到期记录"
        )
        return result

    async def get_today_reviews(self, db: AsyncSession, user_id: str) -> list[dict]:
        """
        查询今日待回顾的笔记列表（next_review_at <= 当前时间）。
        同时关联查询笔记内容用于生成回顾问题。
        """
        now = datetime.now()

        # 查询待回顾的记录，关联笔记表获取标题和内容
        stmt = (
            select(ReviewRecord, Note.title, Note.content, Note.tags, Note.category)
            .join(Note, ReviewRecord.note_id == Note.id)
            .where(
                ReviewRecord.user_id == user_id,
                ReviewRecord.next_review_at <= now,
                # 计划不进复习队列：复习是记忆巩固，计划和它是两套节奏
                is_note_row(),
                # 🔴 回收站里的笔记不出题。软删**保留** review_records（恢复后进度还在），
                # 所以这里必须显式排掉，否则删掉的笔记每天照样推到回顾里。
                not_deleted(),
                # 🔴 只取开关打开的笔记。关掉开关时删记录、打开时补建记录，
                # 但「批量把已有笔记全关掉」这类迁移只改字段、不动记录 ——
                # 少了这一条，开关明明是关的，题目还是会照推（实测 42 条）。
                # 用 is_(True) 而不是 == True：历史行若拿到 NULL，按「不参与」处理，
                # 与 _doc_to_response 的口径一致。
                Note.review_enabled.is_(True),
            )
            .order_by(ReviewRecord.next_review_at.asc())
        )
        result = await db.execute(stmt)
        rows = result.all()

        reviews = []
        for record, title, content, tags, category in rows:
            reviews.append({
                "review_id": record.id,
                "note_id": record.note_id,
                "title": title,
                "content_preview": content[:200] if content else "",
                "tags": tags,
                "category": category,
                "review_count": record.review_count,
                "last_reviewed_at": str(record.last_reviewed_at) if record.last_reviewed_at else None,
                "interval_days": record.interval_days,
            })

        return reviews

    async def ensure_review_records(self, db: AsyncSession, user_id: str) -> dict:
        """
        为**缺少回顾记录**的笔记补建记录（幂等，可重复执行）。

        🔴 为什么需要它（2026-11-05 实测）：
        此前回顾记录只在 `create_note` 的后台任务里创建，而那个任务有两个漏洞——
        标签生成失败、或用户创建时自己选了分类，都会让回顾记录根本不建。
        结果 52 篇笔记只有 2 条 `review_records`，历史批量导入的 49 篇
        永远不会进入复习。「今日回顾」不是坏了，是数据从来没有建全。

        补建策略（避免一次性涌出几十篇）：
        - 基准是**笔记创建时间 + 1 天**，符合艾宾浩斯第一轮；
        - 若该日期已经过去，则把逾期笔记**按序号分散到未来 7 天**，
          每天最多约 `ceil(缺失数 / 7)` 篇，让队列一周内消化完；
        - `review_count` 一律置 0 —— 用户确实没复习过，不假装已经复习了几轮。
        - 🔴 2026-11-22 起**只补开关打开的笔记**：复习改由用户逐篇决定，
          补建逻辑再给全量笔记建记录，等于把「默认全不复习」架空 ——
          记录建了一堆，全靠队列查询里的开关条件兜底，脏数据越攒越多。

        :return: {"created": n, "skipped": m}  —— 补建数 / 已有记录跳过数
        """
        from sqlalchemy import func as sa_func

        # LEFT JOIN 找缺口。排除空正文的笔记：没有内容可回顾。
        rows = (await db.execute(
            select(Note.id, Note.created_at)
            .outerjoin(ReviewRecord, ReviewRecord.note_id == Note.id)
            .where(
                Note.user_id == user_id,
                ReviewRecord.id.is_(None),
                Note.content.isnot(None),
                sa_func.trim(Note.content) != "",
                # 计划不建回顾记录 —— 否则每天的计划都会变成「待复习」
                is_note_row(),
                # 回收站里的笔记不补建记录：恢复时会重新跑补建
                not_deleted(),
                # 🔴 只给开关打开的笔记补建（2026-11-22 复习改逐篇决定）
                Note.review_enabled.is_(True),
            )
            .order_by(Note.created_at.asc())
        )).all()

        if not rows:
            return {"created": 0, "skipped": 0}

        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        created = 0
        for index, (note_id, note_created_at) in enumerate(rows):
            base = note_created_at or today
            first_due = base + timedelta(days=INTERVALS[0])

            if first_due <= today:
                # 已逾期：分散到未来 7 天，避免几十篇同时到期
                next_at = today + timedelta(days=index % 7)
            else:
                next_at = first_due

            db.add(ReviewRecord(
                id=str(uuid.uuid4()),
                note_id=note_id,
                user_id=user_id,
                next_review_at=next_at,
                interval_days=INTERVALS[0],
                review_count=0,
            ))
            created += 1

        await db.commit()
        logger.info(f"【回顾补建】user_id={user_id} 新增 {created} 条，逾期分散到今天起 7 天内")
        return {"created": created, "skipped": 0}

    async def backfill_all_users(self, db: AsyncSession) -> dict:
        """启动时调用：为所有「有笔记但缺回顾记录」的用户补建。"""
        from sqlalchemy import select as sa_select

        user_ids = (await db.execute(sa_select(Note.user_id).distinct())).scalars().all()
        total_created = 0
        for uid in user_ids:
            result = await self.ensure_review_records(db, uid)
            total_created += result["created"]
        return {"users": len(user_ids), "created": total_created}

    async def mark_reviewed(
        self,
        db: AsyncSession,
        note_id: str,
        user_id: str,
        question_count: int = 0,
        correct_count: int = 0,
        source: str = "manual",
    ) -> dict:
        """
        标记笔记已回顾，更新 review_count 和 next_review_at。

        🔴 同时写一条 `review_logs` 流水（2026-11-12）。`review_records` 是排程表，
        每次覆盖 `last_reviewed_at`，只留最后一次 —— 日历热力图、连续天数、
        本周趋势都要「哪天做过」，不落流水就永远只有「每篇最后一次」。

        :param question_count: 这次做了几题（0 = 直接标记未做题）
        :param correct_count: 答对几题
        """
        # 查记录时一并取标题：工具回执要能说清「标的是哪一篇」，
        # 而不是只报「第 3 次回顾」让用户自己猜
        stmt = (
            select(ReviewRecord, Note.title)
            .join(Note, ReviewRecord.note_id == Note.id)
            .where(
                ReviewRecord.note_id == note_id,
                ReviewRecord.user_id == user_id,
            )
        )
        result = await db.execute(stmt)
        row = result.first()

        if not row:
            return {"success": False, "message": "回顾记录不存在"}

        record, note_title = row

        now = datetime.now()
        new_count = record.review_count + 1
        next_interval = get_next_interval(new_count)
        next_at = now + timedelta(days=next_interval)

        stmt = (
            update(ReviewRecord)
            .where(ReviewRecord.id == record.id)
            .values(
                review_count=new_count,
                interval_days=next_interval,
                last_reviewed_at=now,
                next_review_at=next_at,
            )
        )
        await db.execute(stmt)

        # 流水：只增不改，供日历/连击/趋势聚合。与上面的排程更新同一次 commit，
        # 避免「排程改了、流水没写」导致复习记录和统计对不上。
        db.add(ReviewLog(
            id=str(uuid.uuid4()),
            note_id=note_id,
            user_id=user_id,
            reviewed_at=now,
            question_count=max(0, int(question_count or 0)),
            correct_count=max(0, int(correct_count or 0)),
            source=(source or "manual")[:16],
        ))
        await db.commit()

        logger.info(
            f"标记回顾完成 note_id={note_id}, 第{new_count}次回顾, "
            f"下次间隔{next_interval}天, 本次 {correct_count}/{question_count} 题"
        )

        return {
            "success": True,
            "message": "已标记回顾",
            "title": note_title,
            "review_count": new_count,
            "interval_days": next_interval,
            "next_review_at": str(next_at),
        }

    async def generate_review_questions(self, content: str, count: int) -> list[dict]:
        """按目标数量生成回顾题，每题带原文依据。

        🔴 失败时返回空数组，**不再返回「请回顾这篇笔记的主要内容」那种通用假题**：
        用户答对一道跟内容无关的题，比没有题更糟 —— 它会记成一次有效复习。
        """
        raw = ""
        try:
            from langchain_core.messages import HumanMessage

            from app.core.background_init import init_manager
            from app.utils.prompt_loader import load_prompt

            chat_model = init_manager.chat_model
            prompt_template = load_prompt("review_question_prompt")
            # 原来截到 2000 字：长笔记后半段永远出不到题。放宽到 8000，
            # 仍留上限避免一次调用撑爆上下文。
            prompt = prompt_template.format(content=content[:8000], count=count)
            response = await chat_model.ainvoke([HumanMessage(content=prompt)])
            raw = response.content.strip()
            logger.debug(f"LLM 原始响应: {raw[:500]}")
            questions = _parse_question_payload(raw, count)
            logger.info(f"【回顾出题】请求 {count} 道，有效 {len(questions)} 道")
            return questions
        except Exception as e:
            logger.error(f"生成回顾问题失败: {e} | raw={raw[:300]}")
            return []

    async def get_review_question_for_note(
        self, db: AsyncSession, note_id: str, user_id: str
    ) -> dict:
        """按本篇题数（或全局默认）生成一组题，同时校验笔记归属。"""
        stmt = select(Note).where(Note.id == note_id, Note.user_id == user_id, not_deleted())
        result = await db.execute(stmt)
        note = result.scalar_one_or_none()
        if not note:
            return {"questions": [], "requested": 0, "generated": 0, "error": "笔记不存在"}
        if not (note.content or "").strip():
            return {"questions": [], "requested": 0, "generated": 0, "error": "这篇笔记没有正文，无法出题"}

        count = await self.effective_question_count(db, user_id, note.review_question_count)
        # 高亮标签不进题目 prompt：模型会把它当成正文的一部分去"考"
        questions = await self.generate_review_questions(strip_highlight_tags(note.content or ""), count)
        return {
            "questions": questions,
            "requested": count,
            "generated": len(questions),
            "error": None if questions else "题目生成失败，请重试",
        }


review_service = ReviewService()
