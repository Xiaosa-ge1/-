"""每日总结的素材口径与空态。

要点：素材只取「当天新建/当天排的」，没素材时不调模型 —— 否则每次点都白花一次调用。
"""
import asyncio
from datetime import date
from types import SimpleNamespace

from app.core.background_init import init_manager
from app.models.note import Note
from app.services.note_service import NoteService


class _Rows:
    def __init__(self, values):
        self._values = values

    def scalars(self):
        return self

    def all(self):
        return list(self._values)


class _SeqDB:
    """按调用顺序返回预设结果：notes → plans → fragments"""

    def __init__(self, results):
        self._results = list(results)
        self._index = 0

    async def execute(self, stmt):
        value = self._results[self._index] if self._index < len(self._results) else []
        self._index += 1
        return _Rows(value)


def _service():
    return NoteService.__new__(NoteService)


def test_empty_day_does_not_call_model(monkeypatch):
    """没有素材就别调模型：说一句「今天没东西可总结」比编一段空话好"""
    called = False

    class _Chat:
        async def ainvoke(self, messages):
            nonlocal called
            called = True
            return SimpleNamespace(content="不该被调用")

    monkeypatch.setattr(init_manager, "chat_model", _Chat(), raising=False)

    result = asyncio.run(_service().build_daily_summary(_SeqDB([[], [], []]), "u1", date(2026, 11, 7)))

    assert result["generated"] is False
    assert called is False
    # 空态只说事实，不解释「为什么不用总结」（解释本身就是 AI 腔）
    assert result["message"] == "今天还没有记录。"
    assert result["counts"] == {"notes": 0, "plans": 0, "plans_done": 0, "fragments": 0}


def test_summary_feeds_notes_fragments_and_plans(monkeypatch):
    """三类素材都要进 prompt：只给笔记的话，只记了碎片的那天会被总结成「什么都没干」"""
    captured: dict = {}

    class _Chat:
        async def ainvoke(self, messages):
            captured["prompt"] = messages[0].content
            return SimpleNamespace(content="今天写了一篇索引笔记，还记了个想法。")

    monkeypatch.setattr(init_manager, "chat_model", _Chat(), raising=False)

    notes = [Note(id="n1", user_id="u1", title="MySQL 索引失效", content="x", note_type="note")]
    fragments = ["把 ASR 换成流式"]
    plans = [Note(id="p1", user_id="u1", title="写周报", note_type="plan", plan_done=True)]

    result = asyncio.run(
        _service().build_daily_summary(_SeqDB([notes, plans, fragments]), "u1", date(2026, 11, 7))
    )

    prompt = captured["prompt"]
    assert "MySQL 索引失效" in prompt
    assert "把 ASR 换成流式" in prompt
    assert "写周报（已完成）" in prompt
    assert "2026-11-07" in prompt
    assert result["generated"] is True
    assert result["counts"]["plans_done"] == 1


def test_prompt_forbids_making_things_up():
    """提示词必须写明「不许编」和「简洁」：这两条是用户明确要求的"""
    from app.utils.prompt_loader import load_prompt

    prompt = load_prompt("daily_summary_prompt")
    assert "简洁流畅" in prompt
    assert "不要编" in prompt
