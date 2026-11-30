"""标记复习必须落流水。

`review_records` 是排程表（一篇一行、每次覆盖），日历和连击都靠 `review_logs`
这条只增不改的流水。少了它，统计只能看到「每篇最后一次」，历史全丢。
"""
import asyncio
from datetime import date

from app.models.review_log import ReviewLog
from app.models.review_record import ReviewRecord
from app.services.review_service import ReviewService


class _Result:
    def __init__(self, row=None):
        self._row = row

    def first(self):
        return self._row


class _FakeDB:
    def __init__(self, first_row=None):
        self._row = first_row
        self.added: list = []
        self.commits = 0

    async def execute(self, _stmt):
        return _Result(self._row)

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.commits += 1


def _record():
    return ReviewRecord(
        id="r1", note_id="n1", user_id="u1", review_count=2, interval_days=4,
    )


def test_mark_reviewed_writes_a_log_with_scores():
    db = _FakeDB((_record(), "向量检索"))
    result = asyncio.run(
        ReviewService().mark_reviewed(
            db, "n1", "u1", question_count=3, correct_count=2, source="quiz",
        )
    )

    assert result["success"] is True
    logs = [item for item in db.added if isinstance(item, ReviewLog)]
    assert len(logs) == 1
    log = logs[0]
    assert (log.note_id, log.user_id) == ("n1", "u1")
    assert (log.question_count, log.correct_count) == (3, 2)
    assert log.source == "quiz"
    assert db.commits == 1


def test_plain_mark_records_zero_questions():
    db = _FakeDB((_record(), "向量检索"))
    asyncio.run(ReviewService().mark_reviewed(db, "n1", "u1"))

    log = next(item for item in db.added if isinstance(item, ReviewLog))
    assert (log.question_count, log.correct_count) == (0, 0)
    assert log.source == "manual"


def test_missing_record_writes_nothing():
    db = _FakeDB(None)
    result = asyncio.run(ReviewService().mark_reviewed(db, "nope", "u1"))

    assert result["success"] is False
    assert db.added == []
    assert db.commits == 0


def test_log_time_is_today():
    """流水时间必须落在当天，否则日历会把它算到别的格子里。"""
    db = _FakeDB((_record(), "向量检索"))
    asyncio.run(ReviewService().mark_reviewed(db, "n1", "u1"))

    log = next(item for item in db.added if isinstance(item, ReviewLog))
    assert log.reviewed_at.date() == date.today()
