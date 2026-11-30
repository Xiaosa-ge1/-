"""按天的三块内容：今日足迹（事实流水）、AI 今日小结、用户手写的想法。

分工不能混：
- 足迹 = 今天写了什么、记了什么、做完了什么（查库即得，不调模型）
- 小结 = 一句话概括（调模型，可能失败，前端单独拉）
- 想法 = 为什么没做完、思路要不要改（只有用户能写）

小结要落库缓存 —— 原来 `build_daily_summary` 只生成不保存，
前端一刷新就没了，等于每打开一次都烧一次模型调用。
2026-11-23 起提示词可由用户覆盖（`user_prompt_overrides`），读不到回落内置文件。
"""
import uuid
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.background_init import init_manager
from app.core.logger_handler import logger
from app.models.day_note import DayNote
from app.models.day_summary import DaySummary
from app.models.note import Note, is_note_row, not_deleted
from app.models.review_log import ReviewLog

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
    # 今日足迹（事实流水，不调模型）
    # ------------------------------------------------------------------

    async def get_footprint(
        self, db: AsyncSession, user_id: str, day: date
    ) -> dict:
        """当天干了什么：新建的笔记、记的碎片、做完的计划、做完的复习。

        🔴 与「每日小结」的分工：
        - 足迹是**事实**，查库即得，不花钱、不改写、不会编；
        - 小结是**一句话概括**，调模型，可能失败 —— 所以它由前端单独拉
          `/review/day-summary`，不塞进这个接口里，免得模型超时把整页拖垮。

        刻意不算「当天修改过的笔记」进时间线（改个错字占一行，噪音盖过产出），
        只给一个数字 `notes_edited`。
        """
        start = datetime.combine(day, time.min)
        end = start + timedelta(days=1)

        note_rows = (await db.execute(
            select(Note.id, Note.title, Note.created_at, Note.category)
            .where(
                Note.user_id == user_id,
                is_note_row(),
                not_deleted(),
                Note.created_at >= start,
                Note.created_at < end,
            )
        )).all()

        # 今天改过、但不是今天新建的笔记 —— 只计数
        edited = (await db.execute(
            select(func.count()).select_from(Note).where(
                Note.user_id == user_id,
                is_note_row(),
                not_deleted(),
                Note.updated_at >= start,
                Note.updated_at < end,
                Note.created_at < start,
            )
        )).scalar_one() or 0

        fragment_rows = (await db.execute(
            select(Note.id, Note.content, Note.created_at)
            .where(
                Note.user_id == user_id,
                Note.note_type == "fragment",
                Note.deleted_at.is_(None),
                Note.created_at >= start,
                Note.created_at < end,
            )
        )).all()

        plan_rows = (await db.execute(
            select(Note.id, Note.title, Note.plan_start, Note.plan_done)
            .where(
                Note.user_id == user_id,
                Note.note_type == "plan",
                Note.deleted_at.is_(None),
                Note.plan_date == day,
            )
        )).all()

        review_rows = (await db.execute(
            select(ReviewLog.reviewed_at, Note.title, ReviewLog.question_count)
            .join(Note, ReviewLog.note_id == Note.id)
            .where(
                ReviewLog.user_id == user_id,
                ReviewLog.reviewed_at >= start,
                ReviewLog.reviewed_at < end,
            )
        )).all()

        timeline = self._build_timeline(note_rows, fragment_rows, plan_rows, review_rows)

        return {
            "date": day.isoformat(),
            "counts": {
                "notes": len(note_rows),
                "notes_edited": int(edited),
                "fragments": len(fragment_rows),
                "plans": len(plan_rows),
                "plans_done": sum(1 for row in plan_rows if row.plan_done),
                "reviews": len(review_rows),
            },
            "timeline": timeline,
        }

    @classmethod
    def _build_timeline(cls, note_rows, fragment_rows, plan_rows, review_rows) -> list[dict]:
        """把四类记录拼成一条按时间排的流水（纯函数，便于单测）。

        规则：
        - 笔记/碎片/复习按发生时刻排；
        - 计划只收「已完成」的，按计划时段排 —— 没填时段（`at` 为空）排最后；
        - 同一时刻按固定顺序（笔记 → 碎片 → 计划 → 复习），保证刷新顺序稳定。
        """
        timeline: list[dict] = []
        for row in note_rows:
            timeline.append({
                "kind": "note",
                "at": cls._hhmm(row.created_at),
                "title": row.title or "无标题",
                "note_id": row.id,
            })
        for row in fragment_rows:
            timeline.append({
                "kind": "fragment",
                "at": cls._hhmm(row.created_at),
                "text": (row.content or "").strip(),
            })
        for row in plan_rows:
            # 只把做完的放进时间线：没做完的计划属于「今天要做」，
            # 不是「今天做了什么」；总数在统计里给。
            if not row.plan_done:
                continue
            timeline.append({
                "kind": "plan",
                "at": cls._hhmm(row.plan_start),
                "title": row.title or "无标题",
            })
        for row in review_rows:
            timeline.append({
                "kind": "review",
                "at": cls._hhmm(row.reviewed_at),
                "title": row.title or "无标题",
                "question_count": int(row.question_count or 0),
            })

        # 空时间统一排到最后：计划没填时段时只有它会是空串
        timeline.sort(key=lambda item: (item["at"] == "", item["at"]))
        return timeline

    @staticmethod
    def _hhmm(value) -> str:
        """时间戳 / time → HH:MM；取不到给空串（排序时排最后）。"""
        if value is None:
            return ""
        try:
            return value.strftime("%H:%M")
        except AttributeError:
            return ""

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
