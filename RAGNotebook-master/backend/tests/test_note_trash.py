"""回收站语义测试（2026-11-12 软删改造）。

只验「调用路径」这一层：删除改写成 deleted_at、恢复清空它、彻底删除才真的 DELETE。
「删掉的笔记不出现在列表/复习/统计里」靠每条查询上的 `not_deleted()`，
用假数据库验不了，由手工回归覆盖。
"""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import Delete, Update

from app.models.note import Note
from app.services.note_service import NoteService


class _FakeDB:
    """够用的假会话：按预设返回同一个 note，并记下执行过的语句类型。"""

    def __init__(self, note=None):
        self.note = note
        self.statements = []
        self.commits = 0

    async def execute(self, stmt):
        self.statements.append(stmt)
        return SimpleNamespace(scalar_one_or_none=lambda: self.note)

    async def commit(self):
        self.commits += 1

    async def refresh(self, obj):
        """update_note 提交后会 refresh；假会话什么都不用做"""
        return None


def _service(dropped: list[str]) -> NoteService:
    """跳过 __init__（它会连 ChromaDB），只装测试需要的方法"""
    svc = NoteService.__new__(NoteService)

    async def _drop(note_id: str) -> None:
        dropped.append(note_id)

    svc._drop_note_vectors = _drop
    return svc


def _note(**kwargs) -> Note:
    base = dict(
        id="n1", user_id="u1", title="标题", content="正文", note_type="note",
    )
    base.update(kwargs)
    note = Note(**base)
    note.deleted_at = kwargs.get("deleted_at")
    return note


def test_delete_marks_deleted_at_instead_of_removing_the_row(monkeypatch):
    """删除 = 写 deleted_at + 清向量，不再执行 DELETE"""
    note = _note()
    db = _FakeDB(note)
    dropped: list[str] = []
    svc = _service(dropped)

    async def _noop(self, *args, **kwargs):
        return 0

    monkeypatch.setattr(NoteService, "purge_expired", _noop)

    ok = asyncio.run(svc.delete_note(db, "n1", "u1"))

    assert ok is True
    assert note.deleted_at is not None, "软删必须写 deleted_at"
    assert dropped == ["n1"], "向量必须同时清掉，否则语义搜索还能搜到"
    assert not any(isinstance(s, Delete) for s in db.statements), "软删不该物理删除"


def test_delete_twice_returns_false(monkeypatch):
    """已删的笔记（查不到）不应该被重复处理"""
    db = _FakeDB(None)
    svc = _service([])

    async def _noop(self, *args, **kwargs):
        return 0

    monkeypatch.setattr(NoteService, "purge_expired", _noop)

    assert asyncio.run(svc.delete_note(db, "n1", "u1")) is False


def test_restore_clears_deleted_at_and_requeues_vectors(monkeypatch):
    """恢复：deleted_at 清空 + 后台重写向量（软删时向量已删）"""
    note = _note(deleted_at=datetime.now() - timedelta(days=2))
    db = _FakeDB(note)
    svc = _service([])

    closed = []
    monkeypatch.setattr(
        "app.services.note_service._spawn", lambda coro: (closed.append(coro), coro.close())
    )

    ok = asyncio.run(svc.restore_note(db, "n1", "u1"))

    assert ok is True
    assert note.deleted_at is None
    assert len(closed) == 1, "恢复后必须把这篇重新写进向量库"


def test_restore_fragment_does_not_write_vectors(monkeypatch):
    """碎片本来就没有向量，恢复时不该白跑一次 embedding"""
    note = _note(note_type="fragment", deleted_at=datetime.now())
    db = _FakeDB(note)
    svc = _service([])

    closed = []
    monkeypatch.setattr(
        "app.services.note_service._spawn", lambda coro: (closed.append(coro), coro.close())
    )

    assert asyncio.run(svc.restore_note(db, "n1", "u1")) is True
    assert closed == []


def test_purge_is_the_only_physical_delete():
    """彻底删除才执行 DELETE（并清向量）"""
    note = _note(deleted_at=datetime.now())
    db = _FakeDB(note)
    dropped: list[str] = []
    svc = _service(dropped)

    ok = asyncio.run(svc.purge_note(db, "n1", "u1"))

    assert ok is True
    assert any(isinstance(s, Delete) for s in db.statements)
    assert dropped == ["n1"]


def test_batch_delete_marks_all_rows(monkeypatch):
    """批量删除同样只写 deleted_at，且一次性更新"""
    notes = [_note(id=f"n{i}") for i in range(3)]

    class _BatchFakeDB(_FakeDB):
        async def execute(self, stmt):
            self.statements.append(stmt)
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: notes))

    db = _BatchFakeDB()
    dropped: list[str] = []
    svc = _service(dropped)

    count = asyncio.run(svc.batch_delete_notes(db, "u1", ["n0", "n1", "n2"]))

    assert count == 3
    assert any(isinstance(s, Update) for s in db.statements), "软删走 UPDATE，不是 DELETE"
    assert not any(isinstance(s, Delete) for s in db.statements)
    assert dropped == ["n0", "n1", "n2"]


# ── 检索缓存失效（2026-11-14） ────────────────────────────────────────
#
# 写操作后不清缓存，用户刚写完就问「我刚记的那篇」会命中旧结果。
# 这几条只验「调用路径」：该清的清了，不该清的不清。

def _capture_invalidation(monkeypatch) -> list[str]:
    called: list[str] = []
    monkeypatch.setattr(
        NoteService,
        "_invalidate_search_cache",
        staticmethod(lambda user_id, reason: called.append(reason)),
    )
    return called


def test_删除会清检索缓存(monkeypatch):
    note = _note()
    db = _FakeDB(note)
    svc = _service([])
    called = _capture_invalidation(monkeypatch)

    async def _noop(self, *args, **kwargs):
        return 0

    monkeypatch.setattr(NoteService, "purge_expired", _noop)

    asyncio.run(svc.delete_note(db, "n1", "u1"))

    assert called == ["delete_note"]


def test_恢复会清检索缓存(monkeypatch):
    note = _note(deleted_at=datetime.now() - timedelta(days=1))
    db = _FakeDB(note)
    svc = _service([])
    called = _capture_invalidation(monkeypatch)
    monkeypatch.setattr(
        "app.services.note_service._spawn",
        lambda coro: coro.close(),
    )

    asyncio.run(svc.restore_note(db, "n1", "u1"))

    assert called == ["restore_note"]


def test_只改分类不清缓存_改正文才清(monkeypatch):
    """前端每次保存都发全量字段，所以必须比内容本身，不能看字段是否为 None。"""
    from app.schemas.models import NoteUpdate

    note = _note(content="旧正文")
    db = _FakeDB(note)
    svc = _service([])
    called = _capture_invalidation(monkeypatch)
    monkeypatch.setattr(
        "app.services.note_service._spawn",
        lambda coro: coro.close(),
    )

    asyncio.run(svc.update_note(db, "n1", "u1", NoteUpdate(category="工作")))
    assert called == [], "分类不影响检索结果，不该清"

    asyncio.run(svc.update_note(db, "n1", "u1", NoteUpdate(content="新正文")))
    assert called == ["update_note"]


def test_批量删除会清检索缓存(monkeypatch):
    notes = [_note(id=f"n{i}") for i in range(2)]

    class _BatchDB(_FakeDB):
        async def execute(self, stmt):
            self.statements.append(stmt)
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: notes)
            )

    db = _BatchDB()
    svc = _service([])
    called = _capture_invalidation(monkeypatch)

    asyncio.run(svc.batch_delete_notes(db, "u1", ["n0", "n1"]))

    assert called == ["batch_delete_notes"]
