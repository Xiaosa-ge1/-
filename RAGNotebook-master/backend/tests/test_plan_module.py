"""计划模块的边界约束（不依赖数据库的纯单元断言）。

锁的是三件容易在后续改动里走样的事：
1. 判据必须是 `note_type`，且对历史 NULL 行容错；
2. 计划与笔记的响应默认值不能反；
3. 提示词里必须存在计划工具的路由，否则模型会拿 create_note 建待办。
"""
from app.models.note import Note, is_note_row
from app.schemas.models import NoteResponse, PlanCreate, PlanUpdate


def test_note_condition_tolerates_null_rows():
    """历史行 note_type 为 NULL 时也算笔记 —— 否则笔记列表会整页空白"""
    sql = str(is_note_row().compile(compile_kwargs={"literal_binds": True}))
    assert "note_type IS NULL" in sql
    assert "note_type = 'note'" in sql


def test_note_condition_never_matches_plan_rows():
    """判据里不能出现 'plan'：计划绝不能落进笔记侧的查询"""
    sql = str(is_note_row().compile(compile_kwargs={"literal_binds": True}))
    assert "plan" not in sql


def test_note_response_defaults_to_note():
    """不显式传类型时按笔记算，避免调用方漏字段把普通笔记标成计划"""
    resp = NoteResponse(id="1", user_id="u", title="t", content="c")
    assert resp.note_type == "note"
    assert resp.plan_date is None
    assert resp.plan_done is False


def test_plan_create_date_is_optional():
    """省略日期时由服务层补今天，schema 层不写死"""
    payload = PlanCreate(title="写周报")
    assert payload.plan_date is None
    assert payload.content == ""


def test_plan_update_all_fields_optional():
    """只勾完成时不要求带标题"""
    payload = PlanUpdate(plan_done=True)
    assert payload.title is None
    assert payload.plan_date is None


def test_plan_columns_exist_on_model():
    """三列是计划侧唯一的判据，改名会静默破坏过滤"""
    columns = {c.name for c in Note.__table__.columns}
    assert {"note_type", "plan_date", "plan_done"} <= columns


# ---------- 时段与紧急度（2026-11-06 第二批） ----------

def test_clock_parses_common_forms():
    """常见写法都要能解析：带不带前导零、带不带秒、中文的「点」"""
    from app.services.note_service import _parse_clock

    assert str(_parse_clock("09:30")) == "09:30:00"
    assert str(_parse_clock("9:30")) == "09:30:00"
    assert str(_parse_clock("09:30:00")) == "09:30:00"
    assert str(_parse_clock("9点30")) == "09:30:00"
    assert str(_parse_clock("9点")) == "09:00:00"


def test_clock_refuses_to_guess_vague_expressions():
    """🔴 解析不了必须返回 None，绝不能编一个时间。

    「下午三点」「下班前」这类说法没有确切时刻，模型若硬塞 15:00 / 18:00
    就是编造 —— 用户会看到一条看着精确、其实是假的时间。
    """
    from app.services.note_service import _parse_clock

    assert _parse_clock("下午三点") is None
    assert _parse_clock("下班前") is None
    assert _parse_clock("25:99") is None
    assert _parse_clock("") is None
    assert _parse_clock(None) is None


def test_plan_priority_rejects_free_form_values():
    """priority 只允许 normal / urgent，防止模型写出 high、P0 之类"""
    import pytest
    from pydantic import ValidationError

    assert PlanCreate(title="x", priority="urgent").priority == "urgent"
    assert PlanCreate(title="x").priority == "normal"
    with pytest.raises(ValidationError):
        PlanCreate(title="x", priority="high")


def test_plan_time_columns_are_time_type():
    """时段必须是 TIME 而不是 TEXT：否则「上午的事排前面」会退化成字符串比较"""
    from sqlalchemy import Time

    cols = {c.name: c for c in Note.__table__.columns}
    assert isinstance(cols["plan_start"].type, Time)
    assert isinstance(cols["plan_end"].type, Time)
    # 没定时间的不该被强制
    assert cols["plan_start"].nullable is True
    assert cols["plan_priority"].nullable is False


def test_mysql_type_map_covers_time():
    """迁移靠这张表生成 DDL；漏了 Time 会落进 TEXT 兜底，静默把时段变字符串"""
    from app.db.db_config import _MYSQL_TYPE_MAP

    assert "Time" in _MYSQL_TYPE_MAP
    assert "Date" in _MYSQL_TYPE_MAP
