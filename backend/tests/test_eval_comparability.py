"""
**A/B 可比性检查**（`eval/report_io.py::compare_comparability`）的测试

🔴 **背景**：2026-10-21 的两次踩坑 ——
1. §15.7：抗干扰率 80.0%→81.8% 是**分母变了**的假涨；
2. §16.9：Recall@5 −4.92pt、L4 −12.50pt 是**输入变了**的假回归。

第 2 次的根因：Agent 会自己改写 query（LLM 非确定性），
实测两次相邻评测 **45.5% 的样本首次 query 不同**。
其中 `q_037` 只是分词差一个空格（`缓存处理` vs `缓存 处理`），
标准来源就从第 4 名掉出 top5 —— 与被测的阈值改动毫无关系。

⇒ 「A/B 的前提是除被测变量外一切不变」在这个项目里**不是默认成立的**，
必须**被显式验证**。本文件锁住这个验证能力。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.report_io import compare_comparability


def _rec(qid, queries):
    """构造一条带 search_attempts 的记录"""
    return {
        "id": qid,
        "search_attempts": [{"query": q} for q in queries],
    }


# ======================================================================
# 正常路径
# ======================================================================


def test_全部query一致时判定为可比():
    cur = [_rec("q_001", ["a b"]), _rec("q_002", ["c d"])]
    pre = [_rec("q_001", ["a b"]), _rec("q_002", ["c d"])]

    result = compare_comparability(cur, pre)

    assert result["comparable"] is True
    assert result["same_query"] == 2
    assert result["total"] == 2
    assert result["query_changed"] == []


def test_只取首次query_后续重试的query不算():
    """
    🔴 后续重试的 query 语义已偏移（Agent 换词重试），
    只有**首次** query 才是「这一轮 Agent 拿什么去检索」。
    """
    cur = [_rec("q_001", ["首次", "换词1", "换词2"])]
    pre = [_rec("q_001", ["首次", "完全不同"])]

    result = compare_comparability(cur, pre)

    assert result["comparable"] is True, "只该比首次 query，后续重试不应影响判定"


def test_无检索的样本不参与比对():
    """纯管理类样本（没调检索）两侧都没有 query，不该算成「不一致」。"""
    cur = [_rec("q_001", ["a"]), {"id": "q_002", "search_attempts": []}]
    pre = [_rec("q_001", ["a"]), {"id": "q_002", "search_attempts": []}]

    result = compare_comparability(cur, pre)

    assert result["comparable"] is True
    assert result["total"] == 1, "只该比对有 query 的样本"


# ======================================================================
# 拦截路径（这才是防事故的那一半）
# ======================================================================


def test_query不一致时判定为不可比():
    """
    🔴 这就是 2026-10-21 事故的形态：
    阈值没动，但 Agent 改写 query 变了 ⇒ 指标变了 ⇒ 看着像回归。
    """
    cur = [_rec("q_001", ["a b"]), _rec("q_002", ["c d"])]
    pre = [_rec("q_001", ["a b"]), _rec("q_002", ["c d 多了个词"])]

    result = compare_comparability(cur, pre)

    assert result["comparable"] is False
    assert result["same_query"] == 1
    assert result["total"] == 2
    assert result["query_changed"] == ["q_002"]


def test_不可比时提示必须指向正确做法():
    """
    提示文案要说清「改用首次 query 相同的子集」——
    事故复盘里最花时间的就是「看到警告却不知道下一步该干什么」。
    """
    cur = [_rec("q_001", ["a"])]
    pre = [_rec("q_001", ["b"])]

    result = compare_comparability(cur, pre)

    assert "不可" in result["note"] or "不能" in result["note"]
    assert "query" in result["note"]
    assert "子集" in result["note"]


def test_部分不一致时仍给出受控子集的条数():
    """
    实测 45.5% 的场景：不是全变也不是全不变。
    此时**必须**报出「受控子集有多少条」，
    否则做 A/B 的人不知道该拿哪 36 条去比。
    """
    cur = [_rec(f"q_{i:03d}", [f"q{i}"]) for i in range(10)]
    pre = [_rec(f"q_{i:03d}", [f"q{i}" if i < 4 else f"other{i}"]) for i in range(10)]

    result = compare_comparability(cur, pre)

    assert result["comparable"] is False
    assert result["same_query"] == 4
    assert result["total"] == 10
    assert len(result["query_changed"]) == 6


def test_空输入不崩():
    assert compare_comparability([], [])["comparable"] is False
    assert compare_comparability([_rec("q_1", ["a"])], [])["comparable"] is False


# ======================================================================
# 与评测入口的接线
# ======================================================================


def test_评测脚本接了可比性检查():
    """`run_eval.py` 必须在写报告前算可比性，否则这个能力是死的。"""
    src = (Path(__file__).resolve().parents[1] / "eval" / "run_eval.py").read_text(
        encoding="utf-8"
    )
    assert "compare_comparability" in src
    assert "comparability" in src


def test_报告里要有可比性字段():
    """报告 JSON 必须落这个字段 —— 藏在日志里没人会看。"""
    src = (Path(__file__).resolve().parents[1] / "eval" / "run_eval.py").read_text(
        encoding="utf-8"
    )
    assert 'report["meta"]["comparability"]' in src
