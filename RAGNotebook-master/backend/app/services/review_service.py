"""
回顾服务层 —— 艾宾浩斯间隔重复算法 + 回顾问题生成。
"""
import json
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger_handler import logger
from app.models.note import Note, is_note_row
from app.models.review_record import ReviewRecord

# 艾宾浩斯间隔重复数组（天）
INTERVALS = [1, 2, 4, 7, 15, 30]


def get_next_interval(review_count: int) -> int:
    """
    根据回顾次数返回下一次回顾间隔天数。
    超出预定义数组后固定使用 30 天间隔。
    """
    if review_count < len(INTERVALS):
        return INTERVALS[review_count]
    return INTERVALS[-1]


class ReviewService:
    """
    回顾服务 —— 负责今日回顾查询、标记已回顾、生成 LLM 回顾问题。
    """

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

    async def mark_reviewed(self, db: AsyncSession, note_id: str, user_id: str) -> dict:
        """
        标记笔记已回顾，更新 review_count 和 next_review_at。
        返回最新的间隔信息。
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
        await db.commit()

        logger.info(f"标记回顾完成 note_id={note_id}, 第{new_count}次回顾, 下次间隔{next_interval}天")

        return {
            "success": True,
            "message": "已标记回顾",
            "title": note_title,
            "review_count": new_count,
            "interval_days": next_interval,
            "next_review_at": str(next_at),
        }

    async def generate_review_question(self, content: str) -> dict:
        """
        调用 LLM 根据笔记内容生成回顾选择题。
        返回 {question, choices, answer} 结构。
        """
        raw = ""
        try:
            from langchain_core.messages import HumanMessage

            from app.core.background_init import init_manager
            from app.utils.prompt_loader import load_prompt

            chat_model = init_manager.chat_model
            prompt_template = load_prompt("review_question_prompt")
            prompt = prompt_template.format(content=content[:2000])
            response = await chat_model.ainvoke([HumanMessage(content=prompt)])
            raw = response.content.strip()
            logger.debug(f"LLM 原始响应: {raw[:500]}")

            # 尝试从 markdown 代码块中提取 JSON
            if "```json" in raw:
                raw = raw.split("```json")[1].split("```")[0].strip()
            elif "```" in raw:
                raw = raw.split("```")[1].split("```")[0].strip()
            # 如果还有前置文本，找到第一个 { 开始解析
            brace_start = raw.find("{")
            if brace_start > 0:
                raw = raw[brace_start:]
            data = json.loads(raw)
            logger.debug(f"解析后的JSON: {data}")

            return {
                "question": data["question"],
                "choices": data["choices"],
                "answer": data["answer"],
            }
        except Exception as e:
            logger.error(f"生成回顾问题失败: {e} | raw={raw[:300]}")
            return {
                "question": "请回顾这篇笔记的主要内容",
                "choices": ["不太确定", "需要复习", "基本掌握", "完全理解"],
                "answer": "基本掌握",
            }

    async def get_review_question_for_note(
        self, db: AsyncSession, note_id: str, user_id: str
    ) -> dict:
        """
        根据 note_id 查询笔记内容，生成回顾选择题。
        同时校验笔记归属。
        """
        stmt = select(Note).where(Note.id == note_id, Note.user_id == user_id)
        result = await db.execute(stmt)
        note = result.scalar_one_or_none()
        if not note:
            return {
                "question": "笔记不存在",
                "choices": [],
                "answer": "",
            }
        return await self.generate_review_question(note.content or "")


review_service = ReviewService()


def get_review_service() -> ReviewService:
    """依赖注入工厂函数。"""
    return review_service
