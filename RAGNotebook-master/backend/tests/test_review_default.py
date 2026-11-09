"""复习开关的底层默认值（2026-11-07）。

同日二次改定：新建笔记的开关改由「分类默认规则」判定（见 test_review_rules.py），
本文件只锁底层兜底语义 —— 规则没跑到的路径不能偷偷把笔记塞进复习队列。

1. `NoteCreate` 不传开关时是 None（交给规则），不是 False；
2. 数据库层默认值仍是 0（ORM default 和 server_default 必须一致，
   否则走原生 SQL 的路径会拿到另一个值）；
3. 响应里缺字段时按「不参与」返回 —— 和前端口径一致。
"""
from app.models.note import Note
from app.schemas.models import NoteCreate, NoteResponse


def test_note_create_leaves_review_to_default_rules():
    """不传 review_enabled 时不能写死 False —— 要留给「分类默认规则」判定。

    2026-11-07 二次改定：全局默认关被按分类的规则取代，
    学习/技术类默认加入。用 None 区分「没传」和「明确传了 False」。
    """
    assert NoteCreate(title="t", content="c").review_enabled is None


def test_note_create_can_opt_in():
    assert NoteCreate(title="t", content="c", review_enabled=True).review_enabled is True


def test_server_default_is_zero():
    """ORM 的 default 只管 Python 侧；DDL 的 server_default 决定迁移新建列时的默认值。
    两者不一致的话，历史行回填和新建行走的是两套语义。
    """
    col = Note.__table__.columns["review_enabled"]
    assert str(col.server_default.arg) == "0"
    assert col.default.arg is False


def test_note_response_defaults_to_review_off():
    """响应缺字段时不能返回 True：否则前端显示「参与复习」、后端却早就不推了"""
    assert NoteResponse(id="1", user_id="u", title="t", content="c").review_enabled is False


def test_today_reviews_query_filters_by_switch():
    """队列查询必须带 review_enabled 条件。

    关掉开关时删记录、打开时补建记录，但批量把已有笔记全关掉只改字段、
    不动 review_records。少了这一条，开关明明是关的，题目还是会照推。
    用假 db 捕获 stmt，不需要连库就能锁住这个条件不被删。
    """
    import asyncio

    from app.services.review_service import ReviewService

    class _Result:
        def all(self):
            return []

    class _DB:
        def __init__(self):
            self.stmt = None

        async def execute(self, stmt):
            self.stmt = stmt
            return _Result()

    db = _DB()
    assert asyncio.run(ReviewService().get_today_reviews(db, "u1")) == []
    sql = str(db.stmt.compile(compile_kwargs={"literal_binds": True})).upper()
    assert "REVIEW_ENABLED IS TRUE" in sql
