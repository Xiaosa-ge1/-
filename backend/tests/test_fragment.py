"""今日碎片的边界约束。

锁三件事：
1. 碎片不是笔记（`note_type="fragment"`），创建时不写向量 —— 否则未转正的念头会被检索出来；
2. 转正时才写向量、才改类型；
3. 标题自动取前 30 字，不需要用户为一句灵感起标题。

不连库：用假 db + 真 Note 对象，断言落在 ORM 字段上。
"""
import asyncio

from app.models.note import Note
from app.services.note_service import NoteService


class _FakeResult:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


class _FakeDB:
    """只实现 create_fragment / promote_fragment 用到的四个动作"""

    def __init__(self, existing=None):
        self.added: list[Note] = []
        self._existing = existing

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        return None

    async def refresh(self, obj):
        return None

    async def execute(self, stmt):
        return _FakeResult(self._existing)


def _service(**overrides):
    """跳过 __init__（它会连 ChromaDB），只装测试需要的方法"""
    svc = NoteService.__new__(NoteService)
    svc.__dict__.update(overrides)
    return svc


def test_fragment_is_not_saved_as_note():
    """碎片必须是 fragment 类型：is_note_row() 只认 note，它才不会被当笔记列出来"""
    svc = _service(
        _write_note_vectors=lambda *a: (_ for _ in ()).throw(
            AssertionError("创建碎片不该写向量 —— 它还没转正")
        )
    )
    db = _FakeDB()

    result = asyncio.run(svc.create_fragment(db, "u1", "做语音要先测 ASR，别急着接前端。"))

    assert db.added[0].note_type == "fragment"
    assert db.added[0].tags == ["碎片"]
    assert result.note_type == "fragment"


def test_fragment_title_takes_first_30_chars():
    """标题取首行前 30 字并去掉结尾标点，用户不该为一句灵感起标题"""
    svc = _service(_write_note_vectors=lambda *a: 0)
    db = _FakeDB()

    text = "第一行是一句很长的灵感，" + "后面还有很多字" * 10 + "\n第二行不该进标题"
    asyncio.run(svc.create_fragment(db, "u1", text))

    title = db.added[0].title
    assert len(title) <= 30
    assert "第二行" not in title
    assert not title.endswith("，")
    # 正文保留原样，不能被标题截断影响
    assert db.added[0].content == text.strip()


def test_fragment_rejects_empty_text():
    svc = _service(_write_note_vectors=lambda *a: 0)
    try:
        asyncio.run(svc.create_fragment(_FakeDB(), "u1", "   "))
    except ValueError as exc:
        assert "不能为空" in str(exc)
    else:
        raise AssertionError("空文本必须拒绝，否则会落一条空碎片")


def test_promote_fragment_writes_vectors_and_flips_type(monkeypatch):
    """转正是唯一让碎片变成笔记的入口：改类型 + 写向量 + 补回顾记录"""
    written: list[tuple] = []

    async def _noop(*args, **kwargs):
        return None

    svc = _service(
        _write_note_vectors=lambda *a: written.append(a),
        _auto_tag=_noop,
        _ensure_review_record=_noop,
    )
    # _spawn 只是把协程丢进后台；测试里关掉，避免 test 结束时留下未完成的 task
    monkeypatch.setattr("app.services.note_service._spawn", lambda coro: coro.close())

    fragment = Note(
        id="f1", user_id="u1", title="一句灵感", content="一句灵感",
        tags=["碎片"], note_type="fragment",
    )
    result = asyncio.run(svc.promote_fragment(_FakeDB(existing=fragment), "f1", "u1"))

    assert fragment.note_type == "note"
    assert len(written) == 1
    assert result.note_type == "note"


def test_promote_refuses_non_fragment(monkeypatch):
    """拿笔记 id 来转正必须返回 None，不能把普通笔记重写一遍向量"""
    svc = _service(_write_note_vectors=lambda *a: (_ for _ in ()).throw(AssertionError("不该写")))
    monkeypatch.setattr("app.services.note_service._spawn", lambda coro: coro.close())

    assert asyncio.run(svc.promote_fragment(_FakeDB(existing=None), "note-id", "u1")) is None
