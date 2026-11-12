"""统计口径测试 —— 连续天数、月边界、计划完成率（含「拖走计入分母」）。

不连真实数据库：项目的测试全是不依赖运行环境的纯逻辑/打桩风格，
引入 aiosqlite 会让 CI 多一层依赖。这里用按顺序返回预设行的假 DB，
把「哪几个数字相加」这件事锁死。
"""
import asyncio
from datetime import date

from app.services.stats_service import StatsService, compute_streaks, month_bounds


class _Scalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar(self):
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None

    def scalars(self):
        return _Scalars(self._rows)


class _SeqDB:
    """按调用顺序返回预设结果。顺序错了会立刻暴露 —— 这正是我们要的。"""

    def __init__(self, results):
        self._results = list(results)
        self._index = 0

    async def execute(self, _stmt):
        value = self._results[self._index] if self._index < len(self._results) else []
        self._index += 1
        return _Result(value if isinstance(value, list) else [value])


def test_month_bounds_rolls_over_december():
    assert month_bounds(2026, 11) == (date(2026, 11, 1), date(2026, 12, 1))
    assert month_bounds(2026, 12) == (date(2026, 12, 1), date(2027, 1, 1))


def test_streak_counts_backwards_from_today():
    days = [date(2026, 11, 10), date(2026, 11, 11), date(2026, 11, 12)]
    assert compute_streaks(days, date(2026, 11, 12)) == (3, 3)


def test_streak_survives_a_day_not_started_yet():
    """今天还没复习不该把连击清零 —— 否则每天早上一打开就看到 0。"""
    days = [date(2026, 11, 10), date(2026, 11, 11)]
    assert compute_streaks(days, date(2026, 11, 12)) == (2, 2)


def test_streak_breaks_after_a_full_missed_day():
    days = [date(2026, 11, 9), date(2026, 11, 10)]
    assert compute_streaks(days, date(2026, 11, 12)) == (0, 2)


def test_longest_streak_is_history_wide():
    days = [
        date(2026, 9, 1), date(2026, 9, 2), date(2026, 9, 3), date(2026, 9, 4),
        date(2026, 11, 12),
    ]
    current, longest = compute_streaks(days, date(2026, 11, 12))
    assert (current, longest) == (1, 4)


def test_empty_history_has_no_streak():
    assert compute_streaks([], date(2026, 11, 12)) == (0, 0)


def test_plan_completion_counts_deferred_into_denominator():
    """2026-11-12 用户拍板：拖到明天的计划算「今天没完成」。

    12 号当天排了 5 条完成 3 条，另有 2 条被拖到 13 号 ——
    分母必须是 7，分子仍是 3。否则「做不完就拖」能把完成率刷成 100%。
    """
    db = _SeqDB([
        [(date(2026, 11, 12), 5, 3)],   # 当天排的
        [(date(2026, 11, 12), 2)],      # 被拖走的
    ])
    days = asyncio.run(
        StatsService()._plan_days(db, "u1", date(2026, 11, 1), date(2026, 12, 1))
    )
    assert days == [{"date": "2026-11-12", "total": 7, "done": 3}]


def test_plan_completion_keeps_empty_days_out():
    """没排计划的日子不该在数组里出现 —— 前端靠这一点区分「0%」和「没安排」。"""
    db = _SeqDB([[], []])
    days = asyncio.run(
        StatsService()._plan_days(db, "u1", date(2026, 11, 1), date(2026, 12, 1))
    )
    assert days == []


def test_overview_aggregates_review_and_plan():
    db = _SeqDB([
        [  # 复习流水
            (date(2026, 11, 11), 2, 6, 6),
            (date(2026, 11, 12), 3, 9, 7),
        ],
        date(2026, 11, 11),                       # since
        [date(2026, 11, 10), date(2026, 11, 11), date(2026, 11, 12)],  # 连击用
        [(date(2026, 11, 11), 2, 2), (date(2026, 11, 12), 5, 3)],      # 计划
        [],
        (5, 3),                                    # 今日 own
        0,                                         # 今日 moved
    ])
    data = asyncio.run(
        StatsService().month_overview(db, "u1", 2026, 11)
    )

    assert data["month"] == "2026-11"
    assert data["since"] == "2026-11-11"
    assert data["review"]["active_days"] == 2
    assert data["review"]["total_notes"] == 5
    assert data["review"]["avg_per_day"] == 2.5
    assert data["review"]["longest_streak"] == 3
    assert data["plan"]["month_total"] == 7
    assert data["plan"]["month_done"] == 5
    assert data["plan"]["month_rate"] == 0.714
    assert data["plan"]["full_days"] == 1
    assert data["plan"]["today_total"] == 5


def test_as_date_accepts_mysql_and_sqlite_shapes():
    """MySQL 的 DATE() 返回 date，SQLite 的 date() 返回字符串 —— 两种都要认。"""
    from datetime import datetime

    from app.services.stats_service import _as_date

    assert _as_date(date(2026, 11, 12)) == date(2026, 11, 12)
    assert _as_date(datetime(2026, 11, 12, 9, 30)) == date(2026, 11, 12)
    assert _as_date("2026-11-12") == date(2026, 11, 12)
    assert _as_date("2026-11-12 09:30:00") == date(2026, 11, 12)
