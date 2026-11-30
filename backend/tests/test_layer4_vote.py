"""
**Layer 4 自一致性投票**（`eval/judge.py::vote_coverage`）的测试

🔴 **为什么需要**（2026-10-21 实测）：
同一份 prompt、同一批数据**连跑两次**，Layer 4 判定就有 3/11 条样本不一致，
覆盖率从 66.67% 掉到 58.33%（**±8.33pt**）——
**判定方差 ≈ 全部 prompt 调整带来的收益（+12.5pt）**。
在这种方差下比较两个方案，等于在噪声里挑结果。

⇒ 判 N 次取**要点级多数**投票，把方差压下去。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.judge import vote_coverage


def _run(covered):
    return {"covered": covered, "missed": [i for i in range(1, 6) if i not in covered]}


# ======================================================================
# 基本投票
# ======================================================================


def test_三次一致时结果等于该结果():
    runs = [_run([1, 2]), _run([1, 2]), _run([1, 2])]
    v = vote_coverage(runs, 5)
    assert v["covered"] == [1, 2]
    assert v["missed"] == [3, 4, 5]
    assert v["runs"] == 3
    assert v["disagreement_rate"] == 0.0


def test_多数票决定covered():
    """3 票里 2 票说 covered ⇒ covered。"""
    runs = [_run([1]), _run([1]), _run([])]
    v = vote_coverage(runs, 3)
    assert v["covered"] == [1]


def test_少数票不算covered():
    """3 票里只有 1 票说 covered ⇒ 不算（阈值 = ⌈3/2⌉ = 2）。"""
    runs = [_run([1]), _run([]), _run([])]
    v = vote_coverage(runs, 3)
    assert v["covered"] == []
    assert v["missed"] == [1, 2, 3]


def test_逐要点独立投票():
    """
    🔴 投票粒度是**要点**不是样本 ——
    「要点1 稳定 covered、要点2 稳定 missed、要点3 五五开」
    应当得到 {1 covered, 2 missed, 3 按多数}。
    """
    runs = [_run([1, 3]), _run([1]), _run([1, 3])]
    v = vote_coverage(runs, 4)
    assert v["covered"] == [1, 3]
    assert v["missed"] == [2, 4]


# ======================================================================
# 分歧记录（这是「指标有多可信」的直接度量）
# ======================================================================


def test_分歧要点被记录():
    runs = [_run([1, 2]), _run([1]), _run([1, 2])]
    v = vote_coverage(runs, 4)
    assert v["disputed"] == [2], "要点2 三次里只判过 2 次 covered ⇒ 有分歧"
    assert v["disagreement_rate"] > 0


def test_一致判为missed的点不算分歧():
    """
    ⚠️ 分歧的分母是「被至少一次判为 covered 的要点数」——
    所有人都说它没覆盖，那是**一致**，不是分歧。
    """
    runs = [_run([1]), _run([1]), _run([1])]
    v = vote_coverage(runs, 4)
    assert v["disputed"] == []
    assert v["disagreement_rate"] == 0.0


def test_票数字段可追溯():
    runs = [_run([1, 2]), _run([1]), _run([1, 2])]
    v = vote_coverage(runs, 4)
    assert v["votes"]["1"] == 3
    assert v["votes"]["2"] == 2


# ======================================================================
# 边界
# ======================================================================


def test_空输入不崩():
    v = vote_coverage([], 5)
    assert v["covered"] == []
    assert v["runs"] == 0
    assert v["disagreement_rate"] is None


def test_单次判定等同原行为():
    """只有一次判定时，投票结果必须等于那一次的结果。"""
    v = vote_coverage([_run([1, 3])], 5)
    assert v["covered"] == [1, 3]
    assert v["missed"] == [2, 4, 5]


def test_越界编号被忽略():
    """裁判偶尔会吐出越界编号（防御性）。"""
    runs = [{"covered": [1, 99], "missed": []}, {"covered": [1], "missed": []}, {"covered": [1], "missed": []}]
    v = vote_coverage(runs, 3)
    assert v["covered"] == [1], "越界的 99 不该进结果"
