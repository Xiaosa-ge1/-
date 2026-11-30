"""日常任务规则的命中判断（纯函数，不依赖数据库）。

重点锁月末和闰年：31 号的规则在 2 月不能凭空消失，
落地成「当月最后一天」是这个方案里最容易写漏的一条。
"""
from datetime import date, timedelta

from app.models.plan_rule import PlanRule
from app.schemas.models import PlanRuleCreate
from app.services.note_service import NoteService


def _rule(repeat_type, weekday=None, day=None):
    return PlanRule(
        id="r1",
        user_id="u1",
        title="t",
        content="",
        repeat_type=repeat_type,
        weekday=weekday,
        day_of_month=day,
    )


def test_daily_hits_every_day():
    rule = _rule("daily")
    assert all(
        NoteService._rule_hits(rule, date(2026, 11, 1) + timedelta(days=i))
        for i in range(14)
    )


def test_weekly_hits_only_that_weekday():
    # 2026-11-02 是周一
    monday = _rule("weekly", weekday=0)
    assert NoteService._rule_hits(monday, date(2026, 11, 2)) is True
    assert NoteService._rule_hits(monday, date(2026, 11, 3)) is False
    assert NoteService._rule_hits(monday, date(2026, 11, 9)) is True


def test_weekly_without_weekday_never_hits():
    """weekday 缺失时不能默认成周一 —— 那是猜，会每天建错东西"""
    assert NoteService._rule_hits(_rule("weekly"), date(2026, 11, 2)) is False


def test_monthly_31_hits_last_day_of_february():
    rule = _rule("monthly", day=31)
    assert NoteService._rule_hits(rule, date(2026, 2, 28)) is True   # 平年
    assert NoteService._rule_hits(rule, date(2024, 2, 29)) is True   # 闰年
    assert NoteService._rule_hits(rule, date(2026, 2, 27)) is False


def test_monthly_30_in_february():
    rule = _rule("monthly", day=30)
    assert NoteService._rule_hits(rule, date(2026, 2, 28)) is True


def test_monthly_normal_day_is_exact():
    rule = _rule("monthly", day=5)
    assert NoteService._rule_hits(rule, date(2026, 11, 5)) is True
    assert NoteService._rule_hits(rule, date(2026, 11, 6)) is False


def test_unknown_repeat_type_never_hits():
    """脏数据不该变成「每天都生成」—— 宁可不生成，也不能刷屏"""
    assert NoteService._rule_hits(_rule("yearly"), date(2026, 11, 7)) is False


def test_rule_create_requires_repeat_type():
    import pytest
    from pydantic import ValidationError

    assert PlanRuleCreate(title="周会", repeat_type="weekly", weekday=0).weekday == 0
    with pytest.raises(ValidationError):
        PlanRuleCreate(title="周会", repeat_type="sometimes")
