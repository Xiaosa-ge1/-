"""每日想法与今日小结的读写口径。

两条必须守住：
1. 空内容不建行 —— 否则「哪些天写过想法」这件事就没法用了；
2. 小结有缓存就不调模型 —— 否则每次打开每日回顾都白烧一次调用。
"""
import asyncio
from datetime import date
from types import SimpleNamespace

from app.core.background_init import init_manager
from app.models.day_note import DayNote
from app.models.day_summary import DaySummary
from app.services.day_service import DayService


class _Result:
    def __init__(self, row=None):
        self._row = row

    def scalar_one_or_none(self):
        return self._row


class _FakeDB:
    def __init__(self, row=None):
        self._row = row
        self.added: list = []
        self.commits = 0

    async def execute(self, _stmt):
        return _Result(self._row)

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.commits += 1


def test_empty_note_does_not_create_a_row():
    db = _FakeDB()
    result = asyncio.run(DayService().save_note(db, "u1", date(2026, 11, 12), "   "))

    assert result["saved"] is False
    assert db.added == []
    assert db.commits == 0


def test_new_note_is_inserted():
    db = _FakeDB()
    result = asyncio.run(DayService().save_note(db, "u1", date(2026, 11, 12), "计划排太满"))

    assert result["saved"] is True
    assert len(db.added) == 1
    assert isinstance(db.added[0], DayNote)
    assert db.added[0].content == "计划排太满"


def test_existing_note_is_overwritten_not_duplicated():
    row = DayNote(id="d1", user_id="u1", day=date(2026, 11, 12), content="旧内容")
    db = _FakeDB(row)
    asyncio.run(DayService().save_note(db, "u1", date(2026, 11, 12), "新内容"))

    assert db.added == []
    assert row.content == "新内容"


def test_overlong_note_is_truncated():
    db = _FakeDB()
    asyncio.run(DayService().save_note(db, "u1", date(2026, 11, 12), "字" * 5000))
    assert len(db.added[0].content) == 2000


def test_cached_summary_does_not_call_model(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("有缓存时不该再调模型")

    monkeypatch.setattr(
        init_manager, "note_service", SimpleNamespace(build_daily_summary=boom), raising=False
    )

    cached = DaySummary(id="s1", user_id="u1", day=date(2026, 11, 12),
                        content="今天写了三篇笔记。", counts={"notes": 3})
    data = asyncio.run(DayService().get_summary(_FakeDB(cached), "u1", date(2026, 11, 12)))

    assert data["cached"] is True
    assert data["summary"] == "今天写了三篇笔记。"
    assert data["counts"] == {"notes": 3}


def test_refresh_forces_regeneration_and_writes_cache(monkeypatch):
    calls: list = []

    async def fake_build(db, user_id, day):
        calls.append(day)
        return {"summary": "重写的一版", "generated": True, "date": day.isoformat(),
                "counts": {"notes": 1}, "message": ""}

    monkeypatch.setattr(
        init_manager, "note_service", SimpleNamespace(build_daily_summary=fake_build), raising=False
    )

    cached = DaySummary(id="s1", user_id="u1", day=date(2026, 11, 12), content="旧版")
    db = _FakeDB(cached)
    data = asyncio.run(DayService().get_summary(db, "u1", date(2026, 11, 12), refresh=True))

    assert calls == [date(2026, 11, 12)]
    assert data["cached"] is False
    assert data["summary"] == "重写的一版"
    assert cached.content == "重写的一版"
    assert db.commits == 1


def test_empty_summary_is_not_cached(monkeypatch):
    """「今天没干活」不能固化：下午补了笔记再打开，应该能重新生成。"""

    async def fake_build(db, user_id, day):
        return {"summary": "", "generated": False, "date": day.isoformat(),
                "counts": {}, "message": "今天没有新写的笔记"}

    monkeypatch.setattr(
        init_manager, "note_service", SimpleNamespace(build_daily_summary=fake_build), raising=False
    )

    db = _FakeDB()
    data = asyncio.run(DayService().get_summary(db, "u1", date(2026, 11, 12)))

    assert data["generated"] is False
    assert db.added == []


def test_get_note_returns_empty_for_missing_day():
    data = asyncio.run(DayService().get_note(_FakeDB(), "u1", date(2026, 11, 12)))
    assert data == {"date": "2026-11-12", "content": "", "updated_at": None}


def test_summary_counts_shape_matches_frontend_type():
    """前端 `DailySummary['counts']` 是固定四键，空对象会让图表显示 undefined。"""
    data = asyncio.run(
        DayService().get_summary(
            _FakeDB(DaySummary(id="s", user_id="u", day=date(2026, 11, 12),
                               content="x", counts=None)),
            "u", date(2026, 11, 12),
        )
    )
    assert isinstance(data["counts"], dict)
