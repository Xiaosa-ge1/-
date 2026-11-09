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


# ---------- 建计划回执（2026-11-06 第三批） ----------

class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakePlan:
    """create_plan 的返回替身：时段用真实 _parse_clock 解析，保证测的是真实行为"""

    def __init__(self, payload):
        from app.services.note_service import _parse_clock

        self.title = payload.title
        self.plan_date = payload.plan_date
        self.plan_start = _parse_clock(payload.start)
        self.plan_end = _parse_clock(payload.end)
        self.plan_priority = payload.priority or "normal"


def _stub_create_plan(monkeypatch):
    from types import SimpleNamespace

    async def fake_create(db, user_id, payload):
        return _FakePlan(payload)

    monkeypatch.setattr("app.agent.agent_tools.AsyncSessionLocal", lambda: _FakeSession())
    monkeypatch.setattr(
        "app.agent.agent_tools.init_manager.note_service",
        SimpleNamespace(create_plan=fake_create),
        raising=False,
    )


def _invoke_create_plan(args: dict) -> str:
    import asyncio

    from app.agent.agent_tools import create_plan_tool, set_current_user_id

    set_current_user_id("u1")
    return asyncio.run(create_plan_tool.ainvoke(args))


def test_create_plan_receipt_warns_when_time_not_parsed(monkeypatch):
    """🔴 时段没识别必须写在回执里。

    `_parse_clock("下午三点")` 返回 None 且不报错，create_plan 又照常成功 ——
    不回执提示的话，用户看到「已加入计划」就以为 15:00 记下了，库里是空的。
    """
    _stub_create_plan(monkeypatch)
    result = _invoke_create_plan(
        {"title": "写周报", "plan_date": "2026-11-06", "start": "下午三点"}
    )

    assert "已加入计划" in result
    assert "没识别" in result
    assert "无时段" in result


def test_create_plan_receipt_is_clean_when_time_parsed(monkeypatch):
    """能解析的时段不该被误报成「没识别」，否则提示会变成噪音"""
    _stub_create_plan(monkeypatch)
    result = _invoke_create_plan(
        {"title": "写周报", "plan_date": "2026-11-06", "start": "09:00", "end": "10:30"}
    )

    assert "09:00:00" in result
    assert "10:30:00" in result
    assert "没识别" not in result


# ---------- 改 / 删计划（2026-11-06 第四批） ----------

class _PlanRow:
    """NoteResponse 的瘦替身，只声明计划工具用到的字段"""

    def __init__(self, **kw):
        self.id = kw.get("id", "p1")
        self.title = kw.get("title", "写周报")
        self.plan_date = kw.get("plan_date", "2026-11-07")
        self.plan_start = kw.get("plan_start")
        self.plan_end = kw.get("plan_end")
        self.plan_priority = kw.get("plan_priority", "normal")
        self.plan_done = kw.get("plan_done", False)


def _stub_plan_service(monkeypatch, **methods):
    """把 AsyncSessionLocal 与 note_service 换成替身，按需注入方法"""
    from types import SimpleNamespace

    monkeypatch.setattr("app.agent.agent_tools.AsyncSessionLocal", lambda: _FakeSession())
    monkeypatch.setattr(
        "app.agent.agent_tools.init_manager.note_service",
        SimpleNamespace(**methods),
        raising=False,
    )


def _invoke_tool(tool, args: dict) -> str:
    import asyncio

    from app.agent.agent_tools import set_current_user_id

    set_current_user_id("u1")
    return asyncio.run(tool.ainvoke(args))


def test_update_plan_receipt_lists_changed_fields(monkeypatch):
    """回执必须写清改了哪几项、改成了什么 —— 模型改错行时用户才能当场发现"""
    from app.agent.agent_tools import update_plan_tool

    captured = {}

    async def fake_update(db, plan_id, user_id, payload):
        captured["plan_id"] = plan_id
        captured["payload"] = payload
        return _PlanRow(plan_start="15:00:00")

    _stub_plan_service(monkeypatch, update_plan=fake_update)
    result = _invoke_tool(update_plan_tool, {"plan_id": "p1", "start": "15:00"})

    assert captured["plan_id"] == "p1"
    assert "已更新计划" in result
    assert "改了：开始时间" in result
    assert "15:00:00" in result
    assert "没识别" not in result


def test_update_plan_warns_when_time_still_unparsed(monkeypatch):
    """把「下午三点」写进 start 时必须提示没识别，否则用户以为改成了 15:00"""
    from app.agent.agent_tools import update_plan_tool

    async def fake_update(db, plan_id, user_id, payload):
        return _PlanRow(plan_start=None)

    _stub_plan_service(monkeypatch, update_plan=fake_update)
    result = _invoke_tool(update_plan_tool, {"plan_id": "p1", "start": "下午三点"})

    assert "没识别" in result
    assert "没有时段" in result


def test_update_plan_requires_plan_id(monkeypatch):
    """没有 plan_id 就没法定位，必须在调用服务前拒绝"""
    from app.agent.agent_tools import update_plan_tool

    _stub_plan_service(monkeypatch)
    result = _invoke_tool(update_plan_tool, {"plan_id": "", "title": "x"})
    assert "plan_id" in result


def test_update_plan_reports_wrong_id(monkeypatch):
    """传笔记 id 进来时服务层返回 None：要说清「不是计划」，不能假装改成功"""
    from app.agent.agent_tools import update_plan_tool

    async def fake_update(db, plan_id, user_id, payload):
        return None

    _stub_plan_service(monkeypatch, update_plan=fake_update)
    result = _invoke_tool(update_plan_tool, {"plan_id": "note-id", "title": "x"})
    assert "没找到这条计划" in result


def test_delete_plan_receipt_carries_title(monkeypatch):
    """删完就说不出是哪条了 —— 标题必须在删除前取到并写进回执"""
    from app.agent.agent_tools import delete_plan_tool

    async def fake_get(db, plan_id, user_id):
        return _PlanRow(title="看牙医")

    async def fake_delete(db, plan_id, user_id):
        return True

    _stub_plan_service(monkeypatch, get_note=fake_get, delete_plan=fake_delete)
    result = _invoke_tool(delete_plan_tool, {"plan_id": "p1"})
    assert "已删除计划《看牙医》" in result


def test_delete_plan_on_missing_row(monkeypatch):
    from app.agent.agent_tools import delete_plan_tool

    async def fake_get(db, plan_id, user_id):
        return None

    async def fake_delete(db, plan_id, user_id):
        return False

    _stub_plan_service(monkeypatch, get_note=fake_get, delete_plan=fake_delete)
    result = _invoke_tool(delete_plan_tool, {"plan_id": "gone"})
    assert "没找到" in result


def test_list_plans_exposes_plan_id(monkeypatch):
    """清单必须给 plan_id：只给序号，模型第二次查询顺序一变就会改错行"""
    from app.agent.agent_tools import list_plans_tool

    async def fake_list(db, user_id, date_from=None, date_to=None):
        return [_PlanRow(id="abc-123", title="写周报")]

    _stub_plan_service(monkeypatch, list_plans=fake_list)
    result = _invoke_tool(list_plans_tool, {})
    assert "(plan_id: abc-123)" in result


# ---------- 时长与拖动排程（2026-11-07） ----------

def _mk_plan(start=None, dur=None, brk=0):
    """构造一个不落库的计划对象，只用于排程算法的纯函数断言"""
    from datetime import time

    return Note(
        title="t", content="", note_type="plan",
        plan_start=time(*start) if start else None,
        plan_duration=dur, plan_break=brk,
    )


def test_duration_prefers_explicit_value():
    """时长和结束区间同时给时，以显式的时长为准 —— 用户填的是时长，区间只是模型的说法"""
    from datetime import time

    from app.services.note_service import _duration_from_range

    assert _duration_from_range(time(9, 0), time(10, 30), 45) == 45


def test_duration_falls_back_to_range():
    """Agent 说的是区间（「九点到十点半」），要能折算成 90 分钟"""
    from datetime import time

    from app.services.note_service import _duration_from_range

    assert _duration_from_range(time(9, 0), time(10, 30), None) == 90


def test_duration_rejects_reversed_range():
    """结束早于开始一律不给时长：跨午夜是另一套语义，不该在这里悄悄猜"""
    from datetime import time

    from app.services.note_service import _duration_from_range

    assert _duration_from_range(time(10, 0), time(9, 0), None) is None


def test_duration_zero_clears():
    """`duration=0` 是「清空」而不是「零分钟」—— 零分钟的计划没有意义"""
    from datetime import time

    from app.services.note_service import _duration_from_range

    assert _duration_from_range(time(9, 0), None, 0) is None


def test_plan_end_is_derived_from_duration():
    """响应里的结束时刻来自 start + duration，不再读废弃的 plan_end 列"""

    from app.services.note_service import _fmt_minutes, _plan_end_minutes

    note = _mk_plan(start=(9, 0), dur=60)
    assert _fmt_minutes(_plan_end_minutes(note)) == "10:00"


def test_plan_end_is_none_without_duration():
    """没设时长就返回空，别拿默认 30 分钟糊上去 —— 那会显示成「09:00-09:30」，
    看着精确，其实是编的"""
    from app.services.note_service import _plan_end_minutes

    assert _plan_end_minutes(_mk_plan(start=(9, 0))) is None


def test_plan_end_clamps_at_midnight():
    """23:50 + 30 分钟不能越到第二天，夹到 23:59"""
    from app.services.note_service import _fmt_minutes, _plan_end_minutes

    assert _fmt_minutes(_plan_end_minutes(_mk_plan(start=(23, 50), dur=30))) == "23:59"


def test_schedule_lands_after_previous_with_break():
    """落点规则 1：接在上一条的「结束 + 休息」之后"""

    from app.services.note_service import NoteService

    others = [_mk_plan(start=(9, 0), dur=60, brk=10)]
    assert NoteService._resolve_drop_start(others, 1, _mk_plan(dur=30)) == 10 * 60 + 10


def test_schedule_lands_before_next():
    """落点规则 2：上面没有，就从下面那条往前推"""
    from app.services.note_service import NoteService

    others = [_mk_plan(start=(9, 0), dur=60)]
    assert NoteService._resolve_drop_start(others, 0, _mk_plan(dur=30)) == 8 * 60 + 30


def test_schedule_on_empty_day_starts_at_nine():
    """落点规则 3：该日没有锚点时从 09:00 起铺，否则拖过去没有任何参照"""
    from app.services.note_service import NoteService

    assert NoteService._resolve_drop_start([], 0, _mk_plan(dur=30)) == 9 * 60
    assert NoteService._resolve_drop_start([], 2, _mk_plan(dur=30)) == 9 * 60 + 60


def test_schedule_index_beyond_length_does_not_crash():
    """index 可能大于列表长度（拖进空分组），不能 list[i] 直接炸"""
    from app.services.note_service import NoteService

    assert NoteService._resolve_drop_start([], 9, _mk_plan(dur=30)) == 9 * 60 + 9 * 30


def test_schedule_skips_timeless_neighbours():
    """相邻条目没有开始时间时继续往上找，不能被一条「未定时间」截断"""

    from app.services.note_service import NoteService

    others = [_mk_plan(start=(9, 0), dur=60), _mk_plan()]
    assert NoteService._resolve_drop_start(others, 2, _mk_plan(dur=30)) == 10 * 60


def test_insert_index_handles_missing_anchor():
    """锚点被删了 / 属于别的日期时退化成末尾，不抛错 —— 用户只是拖了一下"""
    from app.services.note_service import NoteService

    a, b = _mk_plan(), _mk_plan()
    a.id, b.id = "a", "b"
    assert NoteService._insert_index([a, b], after_id="a", before_id=None) == 1
    assert NoteService._insert_index([a, b], after_id=None, before_id="b") == 1
    assert NoteService._insert_index([a, b], after_id="gone", before_id=None) == 2
    assert NoteService._insert_index([], after_id="x", before_id=None) == 0


def test_plan_model_has_duration_columns():
    """列名是前后端约定的锚点，改名会静默让时长永远为空"""
    columns = {c.name for c in Note.__table__.columns}
    assert {"plan_duration", "plan_break", "plan_deferred_from"} <= columns
