"""
分源阈值标定（项 P2 根因）的测试

**P2 是什么**：`RELEVANCE_DISTANCE_CEILING` 一直是「一把尺子量两个语域」，
而笔记侧与知识库侧的距离分布几乎不重叠 ⇒ 知识库块被系统性挤出 top5
（q_046 即因此漏召回）。正解是**分源标定**，本文件锁住采集与汇总逻辑。

⚠️ 本文件只测**纯函数**（拆分/ 汇总 / 阈值建议）。
真实链路（跑 Agent 取距离）由 `eval/calibrate_threshold.py` 每次现跑，
不写进单测—— 那会让「跑一次要26 分钟」变成「跑单测也要 26 分钟」。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.calibrate_threshold import (
    match_source_distance,
    min_distance,
    per_source_distance,
    pick_threshold,
    split_by_source,
    summarize_per_source,
)


def _item(title, score, source_type=None, **extra):
    d = {"title": title, "score": score}
    if source_type:
        d["source_type"] = source_type
    d.update(extra)
    return d


# ======================================================================
# split_by_source
# ======================================================================


def test_split_by_source_按_source_type_分开():
    items = [
        _item("笔记A", 0.5, "note"),
        _item("KB.md", 1.1, "knowledge_base"),
    ]
    note_side, kb_side = split_by_source(items)
    assert [i["title"] for i in note_side] == ["笔记A"]
    assert [i["title"] for i in kb_side] == ["KB.md"]


def test_split_by_source_缺_source_type_时按_note_id_兜底():
    """兜底顺序必须与 `build_source_item`（source_formatter.py:256-259）一致。"""
    items = [_item("有note_id", 0.5, note_id="n1"), _item("有filename", 1.1, original_filename="a.md")]
    note_side, kb_side = split_by_source(items)
    assert [i["title"] for i in note_side] == ["有note_id"]
    assert [i["title"] for i in kb_side] == ["有filename"]


def test_split_by_source_不能用md_后缀判来源():
    """
    🔴 防呆：`.md` 后缀是 `normalize_title` 的**清洗规则**，不是来源标记。

    若按「标题有没有 .md」分源，笔记标题带 .md 时会被误分到知识库侧
    ⇒ 分源标定的数据全错，而函数照常返回、不报错。
    """
    items = [_item("笔记带md.md", 0.5, "note"), _item("KB文档.md", 1.1, "knowledge_base")]
    note_side, kb_side = split_by_source(items)
    assert [i["title"] for i in note_side] == ["笔记带md.md"]
    assert [i["title"] for i in kb_side] == ["KB文档.md"]


def test_split_by_source_空输入():
    assert split_by_source([]) == ([], [])


# ======================================================================
# per_source_distance
# ======================================================================


def test_per_source_distance_两源分别取到正例距():
    items = [_item("笔记A", 0.5, "note"), _item("KB文档", 1.1, "knowledge_base")]
    got = per_source_distance(items, ["笔记A", "KB文档"])
    assert got["note"]["positive"] == 0.5
    assert got["kb"]["positive"] == 1.1


def test_per_source_distance_标准来源只在笔记侧时知识库正例为空():
    """单来源样本 ⇒ 另一侧正例为 None，这是预期而非采样出错。"""
    items = [_item("笔记A", 0.5, "note"), _item("KB文档", 1.1, "knowledge_base")]
    got = per_source_distance(items, ["笔记A"])
    assert got["note"]["positive"] == 0.5
    assert got["kb"]["positive"] is None


def test_per_source_distance_负例取该侧最小距离():
    items = [
        _item("n1", 0.8, "note"),
        _item("n2", 0.6, "note"),
        _item("k1", 1.4, "knowledge_base"),
        _item("k2", 1.2, "knowledge_base"),
    ]
    got = per_source_distance(items, [])
    assert got["note"]["negative"] == 0.6
    assert got["kb"]["negative"] == 1.2


def test_per_source_distance_无金标时正例为None():
    got = per_source_distance([_item("n", 0.5, "note")], [])
    assert got["note"]["positive"] is None
    assert got["note"]["negative"] == 0.5


def test_per_source_distance_两侧都无数据():
    assert per_source_distance([], ["x"]) == {
        "note": {"positive": None, "negative": None},
        "kb": {"positive": None, "negative": None},
    }


# ======================================================================
# summarize_per_source
# ======================================================================


def _row(kind, side, positive=None, negative=None):
    return {
        "id": "q",
        "kind": kind,
        "per_source": {
            "note": {"positive": positive, "negative": negative},
            "kb": {"positive": None, "negative": negative},
        },
    }


def test_summarize_per_source_分别汇总两源():
    rows = [
        _row("positive", "note", positive=0.5, negative=None),
        _row("positive", "note", positive=0.7, negative=None),
        _row("negative", "note", positive=None, negative=1.4),
    ]
    got = summarize_per_source(rows)
    assert got["note"]["positive_distribution"]["n"] == 2
    assert got["note"]["negative_distribution"]["n"] == 1
    assert got["kb"]["positive_distribution"] == {}  # 该侧无正例数据


def test_summarize_per_source_负例只取negative_类样本():
    """正例样本的 negative 字段恒为 None，不该混进负例分布。"""
    rows = [_row("positive", "note", positive=0.5, negative=0.9)]
    got = summarize_per_source(rows)
    assert got["note"]["negative_distribution"] == {}


def test_summarize_per_source_缺per_source_字段不崩():
    """旧报告的 rows 没有 per_source，兼容处理而不是 KeyError。"""
    rows = [{"id": "q", "kind": "positive", "positive_distance": 0.5}]
    got = summarize_per_source(rows)
    assert got["note"]["positive_distribution"] == {}
    assert got["note"]["suggestion"]["verdict"] == "数据不足"


def test_summarize_per_source_样本不足时判数据不足():
    """数据不足时必须给None 而不是拿一个数去调拒答。"""
    rows = [_row("positive", "note", positive=0.5, negative=None)]
    got = summarize_per_source(rows)
    assert got["note"]["suggestion"]["threshold"] is None
    assert got["note"]["suggestion"]["verdict"] == "数据不足"


# ======================================================================
# 与既有口径的关系
# ======================================================================


def test_match_source_distance_复用归一化不误判知识库():
    """知识库标题带 .md，必须复用 normalize_title（历史踩过的坑）。"""
    items = [_item("知识库文档.md", 0.9, "knowledge_base")]
    assert match_source_distance(items, ["知识库文档"]) == 0.9


def test_min_distance_忽略缺失score():
    items = [{"title": "a", "score": None}, {"title": "b", "score": 1.2}]
    assert min_distance(items) == 1.2


def test_pick_threshold_完全分离取中点():
    got = pick_threshold([0.5, 0.6], [1.2, 1.3])
    assert got["verdict"] == "完全分离"
    assert got["threshold"] == pytest.approx(0.9, abs=0.001)
