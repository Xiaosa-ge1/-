"""
检索链路**预检**（`eval/bootstrap.py::preflight_search`）的测试

🔴 **背景**：2026-10-21 的一次事故 ——
标定脚本启动了 26 分钟的长跑，而运行中的进程 import 的是**半成品模块**
（`merge_sources` 已引用 `NOTE_DISTANCE_CEILING`、常量尚未定义），
于是 `search_unified` 全程抛 `NameError`。

**最可怕的不是这次白跑，而是它几乎不报警**：
- 日志里只是「统一知识检索失败」若干行，混在正常的 INFO 里；
- 脚本**照常跑完、照常写出报告**，报告里的数字看着有模有样；
- 如果不是我去 grep 错误日志，这批废数据会被当成标定结果用进阈值。

所以本文件锁住的不是「预检能通过」，而是**「链路坏掉时预检必须拦住」**——
后者才是防事故的那一半。
"""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import bootstrap


class _FakeUnified:
    """可编程的 `search_unified` 替身。"""

    def __init__(self, *, items=None, exc=None):
        self.items = items if items is not None else []
        self.exc = exc
        self.calls = []

    async def __call__(self, user_id, query, top_k=5):
        self.calls.append((user_id, query, top_k))
        if self.exc is not None:
            raise self.exc
        return list(self.items)


@pytest.fixture
def fake_search(monkeypatch):
    """把 `app.rag.knowledge_search.search_unified` 换成可编程替身。"""

    def _install(*, items=None, exc=None):
        fake = _FakeUnified(items=items, exc=exc)
        import app.rag.knowledge_search as ks

        monkeypatch.setattr(ks, "search_unified", fake)
        return fake

    return _install


# ======================================================================
# 正常路径
# ======================================================================


def test_预检通过时返回计数(fake_search):
    fake = fake_search(items=[{"title": "A"}, {"title": "B"}])
    result = asyncio.run(bootstrap.preflight_search("u1", "查询"))
    assert result["ok"] is True
    assert result["count"] == 2
    assert fake.calls == [("u1", "查询", 5)]


def test_预检用默认检索词(fake_search):
    """默认 query 必须是一个「库里确实有东西」的词，否则预检本身会误报。"""
    fake = fake_search(items=[{"title": "A"}])
    asyncio.run(bootstrap.preflight_search("u1"))
    assert fake.calls[0][1] == "工作记忆 缓存 预算超支"


# ======================================================================
# 拦截路径（防事故的那一半）
# ======================================================================


def test_检索抛异常时预检必须拦截(fake_search):
    """
    🔴 这正是 2026-10-21 的事故形态：
    `search_unified` 抛 `NameError`，脚本若继续跑就是 26 分钟废数据。
    """
    fake_search(exc=NameError("name 'NOTE_DISTANCE_CEILING' is not defined"))
    with pytest.raises(RuntimeError) as exc:
        asyncio.run(bootstrap.preflight_search("u1"))
    msg = str(exc.value)
    assert "NameError" in msg
    assert "被污染" in msg or "污染" in msg


def test_检索返回空时预检必须拦截(fake_search):
    """
    空结果也要拦 —— 「检索链路坏了」和「库里没东西」在报告里长得一模一样，
    但前者是事故、后者是正常。宁可多拦一次。
    """
    fake_search(items=[])
    with pytest.raises(RuntimeError) as exc:
        asyncio.run(bootstrap.preflight_search("u1"))
    assert "返回 0 条" in str(exc.value)


def test_预检失败时不能把异常吞掉(fake_search):
    """
    预检失败必须**抛出去**，不能只记日志 ——
    只记日志的话，脚本会继续跑，然后写出一份全错的报告。
    """
    fake_search(exc=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        asyncio.run(bootstrap.preflight_search("u1"))


# ======================================================================
# 与「长跑入口」的接线
# ======================================================================


def test_标定脚本接了预检():
    """`calibrate_threshold.py` 必须在跑之前调预检。"""
    src = (Path(__file__).resolve().parents[1] / "eval" / "calibrate_threshold.py").read_text(
        encoding="utf-8"
    )
    assert "preflight_search" in src
    # 预检调用必须出现在 collect_distances 之前
    assert src.index("preflight_search") < src.index("collect_distances(records)")


def test_评测脚本接了预检():
    """`run_eval.py` 同样接了预检。"""
    src = (Path(__file__).resolve().parents[1] / "eval" / "run_eval.py").read_text(encoding="utf-8")
    assert "preflight_search" in src


def test_预检失败信息要指向修复动作():
    """
    报错文案必须说清「不要继续跑」——
    事故复盘里最花时间的是「看到报错却不知道该不该重跑」。
    """
    import inspect

    src = inspect.getsource(bootstrap.preflight_search)
    assert "请勿继续" in src
