"""按天的两段文本：AI 写的「今日小结」+ 用户手写的「我的想法」。

分工不能混：
- 小结 = 今天新增了哪些笔记、复习了几篇、计划完成几条（事实，AI 能读到）
- 想法 = 计划为什么没做完、思路要不要改（判断，只有用户有）

小结要落库缓存 —— 原来 `build_daily_summary` 只生成不保存，
前端一刷新就没了，等于每打开一次都烧一次模型调用。
"""
import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.background_init import init_manager
from app.core.logger_handler import logger
from app.models.day_note import DayNote
from app.models.day_summary import DaySummary

#: 用户想法的长度上限。写成长文说明该去建笔记，而不是塞在这里。
MAX_DAY_NOTE_CHARS = 2000


class DayService:
    # ------------------------------------------------------------------
    # 我的想法（用户手写）
    # ------------------------------------------------------------------

    async def get_note(self, db: AsyncSession, user_id: str, day: date) -> dict:
        row = (await db.execute(
            select(DayNote).where(DayNote.user_id == user_id, DayNote.day == day)
        )).scalar_one_or_none()
        return {
            "date": day.isoformat(),
            "content": row.content if row else "",
            "updated_at": row.updated_at.isoformat() if row and row.updated_at else None,
        }

    async def save_note(self, db: AsyncSession, user_id: str, day: date, content: str) -> dict:
        text = (content or "").strip()
        if len(text) > MAX_DAY_NOTE_CHARS:
            text = text[:MAX_DAY_NOTE_CHARS]

        row = (await db.execute(
            select(DayNote).where(DayNote.user_id == user_id, DayNote.day == day)
        )).scalar_one_or_none()

        if row is None:
            if not text:
                # 空内容不建行：否则每天都会留下一条空白记录，
                # 「哪些天写过想法」这件事就没法用了。
                return {"date": day.isoformat(), "content": "", "saved": False}
            db.add(DayNote(
                id=str(uuid.uuid4()), user_id=user_id, day=day, content=text,
            ))
        else:
            row.content = text
        await db.commit()
        return {"date": day.isoformat(), "content": text, "saved": True}

    # ------------------------------------------------------------------
    # 今日小结（AI 生成 + 缓存）
    # ------------------------------------------------------------------

    async def get_summary(
        self, db: AsyncSession, user_id: str, day: date, refresh: bool = False
    ) -> dict:
        """取当天小结。有缓存直接返回，不重新调模型。

        :param refresh: True 时才重新生成（对应界面上的「重新生成」）
        """
        if not refresh:
            cached = (await db.execute(
                select(DaySummary).where(DaySummary.user_id == user_id, DaySummary.day == day)
            )).scalar_one_or_none()
            if cached is not None:
                return {
                    "summary": cached.content,
                    "generated": True,
                    "cached": True,
                    "date": day.isoformat(),
                    "counts": cached.counts or {},
                    "message": "",
                }

        result = await init_manager.note_service.build_daily_summary(db, user_id, day)
        summary = (result.get("summary") or "").strip()

        # 只有真的生成了才缓存。空字符串不写库 —— 否则「今天没干活」会被固化，
        # 下午补了笔记再打开也看不到新总结。
        if summary:
            await self._upsert_summary(db, user_id, day, summary, result.get("counts") or {})

        return {**result, "cached": False}

    async def _upsert_summary(
        self, db: AsyncSession, user_id: str, day: date, content: str, counts: dict
    ) -> None:
        row = (await db.execute(
            select(DaySummary).where(DaySummary.user_id == user_id, DaySummary.day == day)
        )).scalar_one_or_none()

        if row is None:
            db.add(DaySummary(
                id=str(uuid.uuid4()), user_id=user_id, day=day, content=content, counts=counts,
            ))
        else:
            row.content = content
            row.counts = counts
        await db.commit()
        logger.info("【每日小结】已缓存 date=%s", day)


day_service = DayService()
