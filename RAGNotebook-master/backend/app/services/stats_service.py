"""按天的统计聚合 —— 复习日历 + 计划完成度。

两个口径必须先说清，否则数字会自相矛盾：

1. **复习只认流水**（`review_logs`）。`review_records` 是排程表，每次覆盖
   `last_reviewed_at`，用它反推「哪天复习过」只能拿到「每篇最后一次」，
   历史全丢。
2. **被拖走的计划计入当天分母**。用户 2026-11-12 拍板：「拖到明天也算今天没完成」。
   不这么算，完成率能靠拖动刷到 100%，这张图就没有任何信息量。
   实现上靠 `plan_deferred_from` 反查 —— 该字段只保留**最后一次**来源，
   一条计划被连拖三次只能还原最后一次，属已知近似。
"""
from collections.abc import Iterable
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger_handler import logger
from app.models.note import Note
from app.models.review_log import ReviewLog


def month_bounds(year: int, month: int) -> tuple[date, date]:
    """返回 [当月第一天, 下月第一天)。"""
    start = date(year, month, 1)
    end = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return start, end


def compute_streaks(days: Iterable[date], today: date) -> tuple[int, int]:
    """返回 (当前连续天数, 历史最长连续天数)。

    当前连击的锚点：今天有记录就从今天往前数；今天还没复习就从昨天往前数。
    这样「今天还没开始」不会让连击在早上就显示为 0 —— 那会天天吓用户一次。
    """
    ordered = sorted(set(days))
    if not ordered:
        return 0, 0

    longest = run = 1
    for prev, cur in zip(ordered, ordered[1:]):
        run = run + 1 if (cur - prev).days == 1 else 1
        longest = max(longest, run)

    pool = set(ordered)
    if today in pool:
        anchor = today
    elif (today - timedelta(days=1)) in pool:
        anchor = today - timedelta(days=1)
    else:
        return 0, longest

    current = 0
    cursor = anchor
    while cursor in pool:
        current += 1
        cursor -= timedelta(days=1)
    return current, longest


class StatsService:
    async def month_overview(self, db: AsyncSession, user_id: str, year: int, month: int) -> dict:
        start, end = month_bounds(year, month)
        today = date.today()

        review_days, since = await self._review_days(db, user_id, start, end)
        streak, longest = await self._streaks(db, user_id, today)
        plan_days = await self._plan_days(db, user_id, start, end)
        today_total, today_done = await self._plan_totals_on(db, user_id, today)

        total_notes = sum(item["notes"] for item in review_days)
        active_days = len(review_days)
        month_total = sum(item["total"] for item in plan_days)
        month_done = sum(item["done"] for item in plan_days)

        return {
            "month": f"{year:04d}-{month:02d}",
            "since": since.isoformat() if since else None,
            "review": {
                "days": review_days,
                "active_days": active_days,
                "total_notes": total_notes,
                "avg_per_day": round(total_notes / active_days, 1) if active_days else 0.0,
                "streak": streak,
                "longest_streak": longest,
            },
            "plan": {
                "days": plan_days,
                "today_total": today_total,
                "today_done": today_done,
                "month_total": month_total,
                "month_done": month_done,
                "month_rate": round(month_done / month_total, 3) if month_total else None,
                "full_days": sum(1 for item in plan_days if item["total"] and item["done"] == item["total"]),
            },
        }

    # ------------------------------------------------------------------
    # 复习
    # ------------------------------------------------------------------

    async def _review_days(
        self, db: AsyncSession, user_id: str, start: date, end: date
    ) -> tuple[list[dict], date | None]:
        # 用 `func.date()` 而不是 `cast(... AS DATE)`：MySQL 的 DATE() 返回 date，
        # SQLite 的 date() 返回 'YYYY-MM-DD' 字符串 —— 后者在 CAST 语义下会被
        # 截成整数年份（2026），整张图会全错。两种方言都有 date()。
        day_col = func.date(ReviewLog.reviewed_at)
        rows = (await db.execute(
            select(
                day_col.label("d"),
                func.count(ReviewLog.id),
                func.coalesce(func.sum(ReviewLog.question_count), 0),
                func.coalesce(func.sum(ReviewLog.correct_count), 0),
            )
            .where(
                ReviewLog.user_id == user_id,
                ReviewLog.reviewed_at >= datetime.combine(start, datetime.min.time()),
                ReviewLog.reviewed_at < datetime.combine(end, datetime.min.time()),
            )
            .group_by(day_col)
            .order_by(day_col)
        )).all()

        days = [{
            "date": _as_date(d).isoformat(),
            "notes": int(n or 0),
            "questions": int(q or 0),
            "correct": int(c or 0),
        } for d, n, q, c in rows if d is not None]

        since = (await db.execute(
            select(func.min(ReviewLog.reviewed_at)).where(ReviewLog.user_id == user_id)
        )).scalar()
        return days, (_as_date(since) if since else None)

    async def _streaks(self, db: AsyncSession, user_id: str, today: date) -> tuple[int, int]:
        day_col = func.date(ReviewLog.reviewed_at)
        rows = (await db.execute(
            select(day_col).where(ReviewLog.user_id == user_id).group_by(day_col)
        )).scalars().all()
        return compute_streaks([_as_date(r) for r in rows if r is not None], today)

    # ------------------------------------------------------------------
    # 计划完成度
    # ------------------------------------------------------------------

    async def _plan_days(
        self, db: AsyncSession, user_id: str, start: date, end: date
    ) -> list[dict]:
        """当月每天的计划完成情况。

        分母 = 当天排的计划 + 当天被拖走的计划（`plan_deferred_from` 命中）。
        被拖走的那条**只进分母不进分子** —— 它当天确实没完成，
        不能因为第二天补上了就让昨天变成满分。
        """
        own = (await db.execute(
            select(
                Note.plan_date,
                func.count(Note.id),
                func.coalesce(func.sum(Note.plan_done), 0),
            )
            .where(
                Note.user_id == user_id,
                Note.note_type == "plan",
                Note.plan_date >= start,
                Note.plan_date < end,
            )
            .group_by(Note.plan_date)
        )).all()

        bucket: dict[date, dict] = {}
        for day, total, done in own:
            key = _as_date(day)
            bucket[key] = {"total": int(total or 0), "done": int(done or 0)}

        # 拖走的：不计完成，只加分母
        moved = (await db.execute(
            select(Note.plan_deferred_from, func.count(Note.id))
            .where(
                Note.user_id == user_id,
                Note.note_type == "plan",
                Note.plan_deferred_from >= start,
                Note.plan_deferred_from < end,
                # 同日拖动不算「当天没完成」，否则会自己跟自己重复计数
                Note.plan_deferred_from != Note.plan_date,
            )
            .group_by(Note.plan_deferred_from)
        )).all()

        for day, count in moved:
            key = _as_date(day)
            item = bucket.setdefault(key, {"total": 0, "done": 0})
            item["total"] += int(count or 0)

        return [
            {"date": key.isoformat(), "total": val["total"], "done": val["done"]}
            for key, val in sorted(bucket.items())
        ]

    async def _plan_totals_on(
        self, db: AsyncSession, user_id: str, day: date
    ) -> tuple[int, int]:
        """某一天（默认今天）的完成数与总数，口径同上。"""
        own = (await db.execute(
            select(func.count(Note.id), func.coalesce(func.sum(Note.plan_done), 0))
            .where(
                Note.user_id == user_id,
                Note.note_type == "plan",
                Note.plan_date == day,
            )
        )).first()
        moved = (await db.execute(
            select(func.count(Note.id))
            .where(
                Note.user_id == user_id,
                Note.note_type == "plan",
                Note.plan_deferred_from == day,
                Note.plan_deferred_from != Note.plan_date,
            )
        )).scalar()

        total = int((own[0] if own else 0) or 0) + int(moved or 0)
        done = int((own[1] if own else 0) or 0)
        return total, done


def _as_date(value) -> date:
    """数据库返回的可能是 date / datetime / 'YYYY-MM-DD' 字符串。

    MySQL 的 `DATE()` 给 date，SQLite 的 `date()` 给字符串 —— 不统一成 date
    的话，后面 `(cur - prev).days` 会直接抛 TypeError。
    """
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value[:10].count("-") == 2:
        return date.fromisoformat(value[:10])
    logger.warning("统计遇到非日期值：%r", value)
    return date.today()


stats_service = StatsService()
