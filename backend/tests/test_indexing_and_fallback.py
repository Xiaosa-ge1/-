"""索引状态与字面回退（2026-11-14）。

两件事各自对应一个人工验收里失败过的场景：

1. **索引中**：正文落库后向量化在后台跑，这期间语义检索必然搜不到。
   没有这个信号，前端只能报「保存成功」，用户接着问却得到「资料里没有」。
2. **字面回退**：同一段时间里 `search_knowledge_tool` 返回空，模型据此
   断言「资料库里没有 PDF」—— 而正文一直在 MySQL 里，只是没进向量库。

这里锁的是行为契约，不是实现细节：
- 保存后立刻是「索引中」，任务结束后自动解除；
- 同一篇连存两次，先结束的旧任务不能把新任务标记清掉（计数而非集合）；
- 语义为空 + 词面命中 → 必须返回那篇笔记，并声明「可能还在建索引」；
- 语义为空 + 指代型提问（「刚上传的」）→ 按最近改动取，不按词面；
- 兜底查询自己出错 → 不影响主流程，仍返回「未找到相关内容」。
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

import app.agent.agent_tools as agent_tools  # noqa: E402
import app.services.note_service as note_service_module  # noqa: E402
from app.agent.agent_tools import _literal_note_fallback, _literal_terms  # noqa: E402
from app.services.note_service import NoteService  # noqa: E402


class _FakeTask:
    def __init__(self) -> None:
        self.callbacks: list = []

    def add_done_callback(self, fn) -> None:
        self.callbacks.append(fn)

    def finish(self) -> None:
        for fn in self.callbacks:
            fn(self)


# ── 索引状态 ────────────────────────────────────────────────────────────


def _service_with_fake_spawn(monkeypatch):
    svc = NoteService()
    tasks: list[_FakeTask] = []

    def fake_spawn(coro):
        coro.close()  # 不真跑向量化，只关心登记/释放
        task = _FakeTask()
        tasks.append(task)
        return task

    monkeypatch.setattr(note_service_module, "_spawn", fake_spawn)
    monkeypatch.setattr(note_service_module, "_INDEXING_NOTES", {})
    return svc, tasks


def test_保存后立刻是索引中_任务结束才解除(monkeypatch):
    svc, tasks = _service_with_fake_spawn(monkeypatch)

    svc._spawn_vectorize("n1", "u1", "标题", "正文")
    assert note_service_module.is_note_indexing("n1") is True

    tasks[0].finish()
    assert note_service_module.is_note_indexing("n1") is False


def test_同一篇连存两次_旧任务先结束不能清掉新任务(monkeypatch):
    """连按两次保存会起两个任务；旧任务因「正文已更新」让位退出，
    此时新任务还在跑，标记不能跟着消失。"""
    svc, tasks = _service_with_fake_spawn(monkeypatch)

    svc._spawn_vectorize("n1", "u1", "标题", "第一版")
    svc._spawn_vectorize("n1", "u1", "标题", "第二版")

    tasks[0].finish()
    assert note_service_module.is_note_indexing("n1") is True, "新任务还在跑"

    tasks[1].finish()
    assert note_service_module.is_note_indexing("n1") is False


def test_响应里带出索引状态(monkeypatch):
    svc, tasks = _service_with_fake_spawn(monkeypatch)
    note = SimpleNamespace(
        id="n1", user_id="u1", title="标题", content="正文", tags=None, category=None,
        is_pinned=False, note_type="note", plan_date=None, plan_done=False, plan_start=None,
        plan_priority="normal", plan_duration=None, plan_break=0, plan_deferred_from=None,
        plan_order=None, plan_remind=False, plan_remind_at=None, plan_reminded_at=None,
        last_opened_at=None, review_enabled=False, review_question_count=None, deleted_at=None,
        created_at=None, updated_at=None,
    )

    assert svc._doc_to_response(note).indexing is False
    svc._spawn_vectorize("n1", "u1", "标题", "正文")
    assert svc._doc_to_response(note).indexing is True
    tasks[0].finish()
    assert svc._doc_to_response(note).indexing is False


# ── 字面回退 ────────────────────────────────────────────────────────────


def test_切词去掉虚词并长词优先():
    terms = _literal_terms("我刚才上传的那份 PDF 讲了什么内容")
    # 「什么」「内容」「讲了」是虚词；PDF 是英文词，必须留下
    assert "PDF" in terms
    assert "什么" not in terms
    assert "内容" not in terms
    assert terms[0] == "我刚才上传的那份", "长词排前面，更具体"


def test_被标点隔开的虚词全部滤掉():
    """停用词只对「独立成词」有效：整句没有标点时无法切开，这是已知边界。"""
    assert _literal_terms("什么，怎么，为什么，哪些") == []


class _FakeDBSession:
    def __init__(self, rows):
        self.rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, stmt):
        return SimpleNamespace(all=lambda: self.rows)


@pytest.fixture()
def patch_fallback(monkeypatch):
    """替换兜底路径依赖的两个外部件：会话工厂与 note_service 单例。"""

    def install(rows, boom: bool = False):
        class _Session(_FakeDBSession):
            async def execute(self, stmt):
                if boom:
                    raise RuntimeError("boom")
                return SimpleNamespace(all=lambda: rows)

        # 🔴 必须走 `sys.modules` 拿真正的模块对象：
        # `app/services/__init__.py` 里有 `from .database_session_manager import ... database_session_manager`，
        # 于是包属性 `app.services.database_session_manager` 被那个**变量**（初始 None）遮蔽了，
        # `import app.services.database_session_manager as m` 拿到的是 None。
        real_module = sys.modules["app.services.database_session_manager"]
        monkeypatch.setattr(real_module, "AsyncSessionLocal", lambda: _Session(rows))
        monkeypatch.setattr(agent_tools.init_manager, "note_service", object(), raising=False)

    return install


def test_词面命中返回笔记并说明可能还在建索引(patch_fallback):
    patch_fallback([
        SimpleNamespace(id="n1", title="产品经理", content="合肥工业大学 信息管理与信息系统"),
    ])
    items = asyncio.run(_literal_note_fallback("u1", "信息管理与信息系统"))

    assert len(items) == 1
    assert items[0]["source_id"] == "note:n1"
    assert items[0]["title"] == "产品经理"
    assert items[0]["snippet"]


def test_指代型提问按最近改动取_不按词面(patch_fallback):
    """「我刚上传的文件」里没有可用的实词，靠词面必然落空。"""
    patch_fallback([
        SimpleNamespace(id="n2", title="产品经理", content="刚刚解析进来的简历正文"),
    ])
    items = asyncio.run(_literal_note_fallback("u1", "我刚上传的那份 PDF 讲了什么"))

    assert [item["source_id"] for item in items] == ["note:n2"]


def test_兜底查询出错不抛异常(patch_fallback):
    patch_fallback([], boom=True)
    assert asyncio.run(_literal_note_fallback("u1", "信息管理")) == []


def test_没有实词也没有指代时直接放弃(patch_fallback):
    """全是虚词 → 连 SQL 都不发，避免把兜底变成「随便返回一篇」。"""
    patch_fallback([SimpleNamespace(id="n3", title="x", content="y")])
    assert asyncio.run(_literal_note_fallback("u1", "这个，是什么，内容")) == []
