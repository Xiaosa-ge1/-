"""笔记「改 / 删 / 合并」三个 Agent 工具（2026-11-09）

背景：项目里 `NoteService.update_note` / `delete_note` 早已存在，但一直没做成
Agent 工具 —— 模型只能「建」不能「改、删」，用户说「把那篇删了」它做不到。

这里锁四件事：
1. 三个工具都能正确落到 service 上（改标题 / 追尾 / 整篇替换 / 删除 / 合并）；
2. **删除一次只允许一篇**，不提供批量入口；
3. **合并默认保留原件**，只有显式传 `delete_originals=True` 才删；
4. 三个工具都**不碰计划** —— 计划和笔记同表，误改误删一条待办比不改更糟。
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

import app.agent.agent_tools as agent_tools  # noqa: E402
from app.agent.agent import AgentFactory  # noqa: E402
from app.agent.agent_tools import (  # noqa: E402
    delete_note_tool,
    merge_notes_tool,
    set_current_user_id,
    update_note_tool,
)


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeNoteService:
    """只实现三个工具用到的四个方法，行为与真实 service 对齐。"""

    def __init__(self) -> None:
        self.notes: dict[str, SimpleNamespace] = {}
        self.created: list = []
        self.deleted: list[str] = []
        self.updated: list[tuple[str, object]] = []
        self._seq = 0

    def add(self, note_id: str, title: str, content: str, note_type: str = "note") -> None:
        self.notes[note_id] = SimpleNamespace(
            id=note_id, title=title, content=content, note_type=note_type
        )

    async def get_note(self, db, note_id, user_id):
        return self.notes.get(note_id)

    async def update_note(self, db, note_id, user_id, payload):
        note = self.notes.get(note_id)
        if not note:
            return None
        if payload.title is not None:
            note.title = payload.title
        if payload.content is not None:
            note.content = payload.content
        self.updated.append((note_id, payload))
        return note

    async def delete_note(self, db, note_id, user_id):
        if note_id not in self.notes:
            return False
        del self.notes[note_id]
        self.deleted.append(note_id)
        return True

    async def create_note(self, db, user_id, payload):
        self._seq += 1
        note_id = f"new-{self._seq}"
        note = SimpleNamespace(
            id=note_id, title=payload.title, content=payload.content, note_type="note"
        )
        self.notes[note_id] = note
        self.created.append(payload)
        return note


@pytest.fixture()
def service(monkeypatch):
    fake = _FakeNoteService()
    monkeypatch.setattr(agent_tools, "AsyncSessionLocal", _FakeSession)
    monkeypatch.setattr(agent_tools.init_manager, "note_service", fake, raising=False)
    return fake


def _call(tool, args: dict) -> str:
    # 2026-11-27：副作用工具加了确认闸（confirmed=true 才执行）。
    # 这些用例测的是「确认之后能不能做对」，所以默认按已确认走；
    # 闸门本身由 test_副作用工具未确认时不执行 单独锁。
    schema = tool.args_schema.model_json_schema()
    if "confirmed" in schema.get("properties", {}):
        args = {**args, "confirmed": True}

    async def run():
        set_current_user_id("user-1")
        return await tool.ainvoke(args)

    return asyncio.run(run())


# ======================================================================
# 注册：模型手里必须真的有这三个工具
# ======================================================================


def test_三个笔记维护工具都已注册():
    names = {tool.name for tool in AgentFactory._get_default_tools()}
    assert {"update_note_tool", "delete_note_tool", "merge_notes_tool"} <= names


# ======================================================================
# 改
# ======================================================================


def test_改标题(service):
    service.add("n1", "旧标题", "正文")
    result = _call(update_note_tool, {"note_id": "n1", "title": "新标题"})
    assert "已更新" in result
    assert service.notes["n1"].title == "新标题"
    assert service.notes["n1"].content == "正文", "只改标题不能动正文"


def test_追加不会丢原文(service):
    """语音里「加一句」是高频用法：追加必须保留原文，而不是整篇重写。"""
    service.add("n1", "笔记", "第一段")
    result = _call(update_note_tool, {"note_id": "n1", "append": "第二段"})
    assert "已更新" in result
    assert service.notes["n1"].content == "第一段\n\n第二段"


def test_整篇替换(service):
    service.add("n1", "笔记", "很长的原文")
    _call(update_note_tool, {"note_id": "n1", "content": "全新的正文"})
    assert service.notes["n1"].content == "全新的正文"


def test_替换与追加不能同时传(service):
    service.add("n1", "笔记", "原文")
    result = _call(update_note_tool, {"note_id": "n1", "content": "A", "append": "B"})
    assert "只能传一个" in result
    assert service.notes["n1"].content == "原文", "参数冲突时不许动数据"


def test_什么都不传要拒绝(service):
    service.add("n1", "笔记", "原文")
    result = _call(update_note_tool, {"note_id": "n1"})
    assert "至少要给一项" in result


def test_缺note_id要拒绝(service):
    result = _call(update_note_tool, {"note_id": "  ", "title": "X"})
    assert "需要 note_id" in result


def test_不存在要说清楚(service):
    result = _call(update_note_tool, {"note_id": "nope", "title": "X"})
    assert "没找到这篇笔记" in result


def test_改不了计划(service):
    """计划和笔记同表：用 update_note_tool 改待办会绕过计划的排程逻辑。"""
    service.add("p1", "投递简历", "", note_type="plan")
    result = _call(update_note_tool, {"note_id": "p1", "title": "改名"})
    assert "update_plan_tool" in result
    assert service.notes["p1"].title == "投递简历", "计划必须原样不动"


# ======================================================================
# 删
# ======================================================================


def test_删除成功且回执带标题(service):
    """删完列表里就看不到了，回执必须说清两件事：删的是哪篇、还能不能找回。"""
    service.add("n1", "面试复盘模板", "内容")
    result = _call(delete_note_tool, {"note_id": "n1"})
    assert "面试复盘模板" in result
    # 2026-11-12 起删除是软删，回执必须提回收站，不能让用户以为永久没了
    assert "回收站" in result
    assert service.deleted == ["n1"]


def test_删不了计划(service):
    service.add("p1", "锻炼", "", note_type="plan")
    result = _call(delete_note_tool, {"note_id": "p1"})
    assert "delete_plan_tool" in result
    assert service.deleted == []


def test_删不存在的笔记(service):
    result = _call(delete_note_tool, {"note_id": "nope"})
    assert "没找到这篇笔记" in result


def test_删除工具没有批量参数():
    """批量删入口不暴露给模型：说「删掉那些」时应该先列候选让用户挑。

    2026-11-27 加 `confirmed`：有副作用的工具必须显式确认，
    这个参数出现在 schema 里，模型不传就不执行。
    """
    schema = delete_note_tool.args_schema.model_json_schema()
    assert set(schema["properties"]) == {"note_id", "confirmed"}
    assert schema["properties"]["confirmed"]["default"] is False


def test_副作用工具未确认时不执行(service):
    """没传 confirmed 必须原地拒绝，不能「先做了再说」"""
    service.add("n1", "要删的", "内容")

    async def run():
        set_current_user_id("user-1")
        return await delete_note_tool.ainvoke({"note_id": "n1"})

    result = asyncio.run(run())
    assert "未执行" in result and "确认" in result
    assert service.deleted == [], "没确认就删了，闸门等于没有"


# ======================================================================
# 合并
# ======================================================================


def test_合并默认保留原件(service):
    service.add("n1", "第一篇", "内容一")
    service.add("n2", "第二篇", "内容二")
    result = _call(merge_notes_tool, {"note_ids": ["n1", "n2"], "title": "合集"})

    assert "已合并 2 篇" in result and "保留" in result
    assert service.deleted == [], "默认绝对不能删原件"
    merged = service.created[0].content
    assert "## 第一篇" in merged and "内容一" in merged
    assert "## 第二篇" in merged and "内容二" in merged


def test_合并显式要求才删原件(service):
    service.add("n1", "第一篇", "内容一")
    service.add("n2", "第二篇", "内容二")
    result = _call(
        merge_notes_tool,
        {"note_ids": ["n1", "n2"], "title": "合集", "delete_originals": True},
    )
    assert "回收站 2 篇" in result
    assert sorted(service.deleted) == ["n1", "n2"]


def test_合并先建后删(service, monkeypatch):
    """建新失败时原件必须还在 —— 不能出现「删完了、新的没建出来」。"""
    service.add("n1", "第一篇", "内容一")
    service.add("n2", "第二篇", "内容二")

    async def boom(*a, **k):
        raise RuntimeError("写库失败")

    monkeypatch.setattr(service, "create_note", boom)
    result = _call(
        merge_notes_tool,
        {"note_ids": ["n1", "n2"], "title": "合集", "delete_originals": True},
    )
    assert "出错" in result
    assert service.deleted == [], "建新失败时不许删原件"


def test_少于两篇不能合并(service):
    service.add("n1", "唯一一篇", "内容")
    result = _call(merge_notes_tool, {"note_ids": ["n1"], "title": "合集"})
    assert "至少要两篇" in result


def test_超过十篇要拒绝(service):
    for i in range(11):
        service.add(f"n{i}", f"第{i}篇", "内容")
    result = _call(merge_notes_tool, {"note_ids": [f"n{i}" for i in range(11)], "title": "合集"})
    assert "最多合并 10 篇" in result


def test_缺标题要拒绝(service):
    service.add("n1", "第一篇", "内容一")
    service.add("n2", "第二篇", "内容二")
    result = _call(merge_notes_tool, {"note_ids": ["n1", "n2"], "title": "   "})
    assert "标题" in result


def test_合并会跳过计划并说明(service):
    service.add("n1", "第一篇", "内容一")
    service.add("p1", "一条待办", "", note_type="plan")
    result = _call(merge_notes_tool, {"note_ids": ["n1", "p1"], "title": "合集"})
    assert "只找到 1 篇" in result
    assert service.created == []
