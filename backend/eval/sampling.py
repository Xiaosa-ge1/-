"""
金标抽样：按「正例 / 负例」分类取样本

为什么必须分类取（**同一个坑踩了三次**）：
    `should_refuse`（负例）的 8 条在 `golden_set.json` 里集中在**数组尾部**（q_074~q_081）。
    任何「取前 N 条」的写法都取不到它们，而且**不报错** —— 只表现为「负例组无数据」，
    看不出是 bug 还是真没数据。

    - 10-04 `eval/calibrate_threshold.py --limit`：连踩两次（`records[:limit]` + 二次切片）
    - 10-05 `eval/run_eval.py --limit`：仍是 `records[:limit]`（本模块即为修它而建）
      → 冒烟永远验不到拒答逻辑（拒答恰是阈值的地基）

用法：
    from eval.sampling import sample_by_kind, assert_both_kinds

    subset = sample_by_kind(records, 3)      # 正例 3 条 + 负例 3 条
    assert_both_kinds(subset, "冒烟")
"""

from __future__ import annotations

NEGATIVE_FLAG = "should_refuse"


def is_negative(record: dict) -> bool:
    """是否负例（应当拒答的样本）"""
    return bool(record.get(NEGATIVE_FLAG))


def sample_by_kind(records: list[dict], per_kind: int) -> list[dict]:
    """
    按「正例 / 负例」各取 N 条，保持原顺序。

    正例限定为**有标准来源**的样本（与检索指标的分母一致）；负例按标志取。

    :param records: 金标记录（裸数组）
    :param per_kind: 每类取几条
    :return: 正例前 N 条 + 负例前 N 条
    """
    negatives = [r for r in records if is_negative(r)]
    positives = [
        r for r in records
        if not is_negative(r) and (r.get("ground_truth_titles") or [])
    ]
    return positives[:per_kind] + negatives[:per_kind]


def assert_both_kinds(records: list[dict], context: str = "") -> None:
    """
    断言样本里正负两类都在；缺任何一类都直接抛异常。

    🔴 缺负例是「静默失败」型 bug —— 不抛就会一路跑完，最后只看到负例组没有数据。
    宁可早点炸。

    :raises RuntimeError: 任一类为空
    """
    n_neg = sum(1 for r in records if is_negative(r))
    n_pos = len(records) - n_neg
    if n_neg and n_pos:
        return
    raise RuntimeError(
        f"{context}抽样后缺一类样本：正例 {n_pos} 条 / 负例 {n_neg} 条。"
        "拒答逻辑只靠负例验证，缺了就等于没验。"
        "检查是不是用了「取前 N 条」的写法（负例集中在金标数组尾部）"
    )
