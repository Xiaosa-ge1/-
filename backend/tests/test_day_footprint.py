"""今日足迹的时间线拼装 + 用户提示词的安全填充。

这两块都是纯逻辑，不连库就能锁住：
- 足迹把笔记/碎片/计划/复习四类记录拼成一条流水，排序和「只收已完成计划」
  这两条规则一旦被改坏，用户看到的就是「今天什么都没干」；
- 用户提示词必须只替换已知占位符，多打一个大括号不能让整次生成崩掉。
"""
import asyncio
from datetime import datetime
from datetime import time as dtime
from types import SimpleNamespace

from app.services.day_service import DayService
from app.services.prompt_override_service import (
    MAX_PROMPT_CHARS,
    PromptOverrideService,
    render_prompt_template,
)


def _note(title="笔记", at=(9, 12)):
    return SimpleNamespace(id="n1", title=title, created_at=datetime(2026, 11, 23, *at))


def _fragment(text="记一句", at=(10, 3)):
    return SimpleNamespace(id="f1", content=text, created_at=datetime(2026, 11, 23, *at))


def _plan(title="写方案", start=dtime(14, 0), done=True):
    return SimpleNamespace(id="p1", title=title, plan_start=start, plan_done=done)


def _review(title="索引原理", at=(21, 30), questions=3):
    return SimpleNamespace(reviewed_at=datetime(2026, 11, 23, *at), title=title, question_count=questions)


def test_timeline_is_sorted_and_mixed():
    timeline = DayService._build_timeline(
        [_note()], [_fragment()], [_plan()], [_review()]
    )
    assert [item["kind"] for item in timeline] == ["note", "fragment", "plan", "review"]
    assert [item["at"] for item in timeline] == ["09:12", "10:03", "14:00", "21:30"]


def test_unfinished_plan_is_excluded():
    timeline = DayService._build_timeline([], [], [_plan(done=False)], [])
    assert timeline == []


def test_plan_without_time_sorts_last():
    timeline = DayService._build_timeline(
        [_note(at=(8, 0))], [], [_plan(start=None)], []
    )
    assert [item["kind"] for item in timeline] == ["note", "plan"]
    assert timeline[-1]["at"] == ""


def test_review_carries_question_count():
    timeline = DayService._build_timeline([], [], [], [_review(questions=4)])
    assert timeline[0]["question_count"] == 4


def test_render_prompt_template_replaces_known_and_keeps_braces():
    template = "日期 {day}；示例：{\"a\": 1}；笔记：{notes}"
    out = render_prompt_template(template, day="2026-11-23", notes="- 《X》")
    assert "2026-11-23" in out
    assert "- 《X》" in out
    # 未知占位符必须原样保留，不能被吃掉、更不能抛异常
    assert '{"a": 1}' in out


def test_render_prompt_template_tolerates_unknown_values():
    out = render_prompt_template("{notes} / {whatever}", notes="N")
    assert out == "N / {whatever}"


def test_prompt_override_rejects_unknown_key_without_touching_db():
    """白名单在查库之前生效：不认识的 key 直接 None，不给脏数据机会。"""
    service = PromptOverrideService()
    assert asyncio.run(service.get(db=None, user_id="u", key="not_a_prompt")) is None
    assert asyncio.run(service.reset(db=None, user_id="u", key="not_a_prompt")) is False


def test_prompt_limit_is_bounded():
    assert MAX_PROMPT_CHARS == 4000
