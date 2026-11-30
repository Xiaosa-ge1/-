"""
Layer 4（答案正确性）指标与裁判的测试

口径的三条分母规则都是踩过才知道的，这里逐条锁住：
① `simple` 定位型不进分母 ② 未判定不进分母 ③ 金标歧义不进分母
任何一条被改坏，`summary_layer4` 都会**静默地**算出更好看的数字。
"""

import asyncio
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _rec(rid, difficulty, covered, total, *, ambiguity=False, error=False):
    rec = {"id": rid, "difficulty": difficulty, "error": error or None}
    if covered is not None:
        # 与 run_eval.judge_coverage_record 的结构对齐：
        # covered/missed 是**编号列表**，covered_count/missed_count 才是数量。
        rec["coverage"] = {
            "covered": list(range(1, covered + 1)),
            "missed": list(range(covered + 1, total + 1)),
            "covered_count": covered,
            "missed_count": total - covered,
            "total": total,
            "coverage_rate": covered / total,
        }
    if ambiguity:
        rec["gold_ambiguity"] = {"sibling_count": 2}
    return rec


def test_covered_count_tolerates_legacy_number_form():
    """
    兼容旧结构：`covered` 直接是数字

    🔴 `covered` 存的是**编号列表**（为了能回看漏了第几条），
    但早先版本存的是数量。两种表示都可能被读到，
    所以 `_covered_count` 必须两种都认 —— 否则复算直接TypeError。
    """
    from eval.metrics import summary_layer4

    rec = _rec("q1", "medium", 3, 5)
    rec["coverage"]["covered"] = 3          # 旧结构：数字
    rec["coverage"].pop("covered_count")
    assert summary_layer4([rec])["covered_points"] == 3

    rec["coverage"]["covered"] = [1, 2, 3]  # 新结构：列表（无 count 兜底）
    assert summary_layer4([rec])["covered_points"] == 3


# ---- 分母规则 ①：simple 必须被排除 ----

def test_simple_excluded_from_denominator():
    """定位型问题拿要点卡必然 0分，进分母就是造假阴性"""
    from eval.metrics import summary_layer4

    records = [
        _rec("q1", "simple", 0, 5),      # 定位型 → 必须排除
        _rec("q2", "medium", 4, 5),
    ]
    out = summary_layer4(records)
    assert out["scored_records"] == 1
    assert out["excluded_simple"] == 1
    assert out["key_point_coverage"] == pytest.approx(0.8)


@pytest.mark.parametrize("difficulty", ["simple", "distractor", "management", "review"])
def test_other_difficulties_all_excluded(difficulty):
    from eval.metrics import summary_layer4

    out = summary_layer4([_rec("q1", difficulty, 5, 5)])
    assert out["scored_records"] == 0
    assert out["key_point_coverage"] == 0.0


# ---- 分母规则 ②：未判定不进分母 ----

def test_unjudged_excluded_and_counted():
    """未判定既不算通过也不算失败，但条数要报出来"""
    from eval.metrics import summary_layer4

    records = [
        _rec("q1", "medium", None, None),   # 未判定
        _rec("q2", "hard", 2, 4),
    ]
    out = summary_layer4(records)
    assert out["scored_records"] == 1
    assert out["unjudged_records"] == 1
    assert out["key_point_coverage"] == pytest.approx(0.5)


def test_error_records_excluded():
    from eval.metrics import summary_layer4

    out = summary_layer4([_rec("q1", "medium", 5, 5, error=True)])
    assert out["scored_records"] == 0


# ---- 分母规则 ③：金标歧义不进分母 ----

def test_ambiguous_gold_excluded():
    """指代题金标本身有歧义，拿它卡回答不公平"""
    from eval.metrics import summary_layer4

    records = [
        _rec("q1", "medium", 0, 5, ambiguity=True),
        _rec("q2", "medium", 5, 5),
    ]
    out = summary_layer4(records)
    assert out["scored_records"] == 1
    assert out["excluded_ambiguous"] == 1
    assert out["key_point_coverage"] == pytest.approx(1.0)


# ---- 明细 ----

def test_detail_sorted_worst_first():
    from eval.metrics import summary_layer4

    records = [
        _rec("q_good", "medium", 5, 5),
        _rec("q_bad", "hard", 0, 5),
        _rec("q_mid", "multi_source", 2, 5),
    ]
    out = summary_layer4(records)
    assert [d["id"] for d in out["detail"]] == ["q_bad", "q_mid", "q_good"]
    assert out["zero_coverage_records"] == 1
    assert out["full_coverage_records"] == 1


def test_detail_carries_missed_points():
    """明细要能看出「漏了什么」，不只是「漏了几个」"""
    from eval.metrics import summary_layer4

    records = [_rec("q1", "medium", 1, 3)]
    records[0]["coverage"]["missed_points"] = ["要点B", "要点C"]
    out = summary_layer4(records)
    assert out["detail"][0]["missed_points"] == ["要点B", "要点C"]


def test_empty_records_returns_zeros():
    from eval.metrics import summary_layer4

    out = summary_layer4([])
    assert out["scored_records"] == 0
    assert out["key_point_coverage"] == 0.0
    assert out["detail"] == []


# ---- 裁判侧：解析与对齐 ----

def test_parse_coverage_result():
    from eval.judge import parse_coverage_result

    got = parse_coverage_result('{"covered": [1,2], "missed": [3]}')
    assert got == {"covered": [1, 2], "missed": [3]}


def test_parse_coverage_result_handles_code_fence():
    from eval.judge import parse_coverage_result

    assert parse_coverage_result('```json\n{"covered":[1],"missed":[]}\n```') == {
        "covered": [1], "missed": []
    }


def test_parse_coverage_result_returns_none_on_garbage():
    from eval.judge import parse_coverage_result

    assert parse_coverage_result("不是 JSON") is None
    assert parse_coverage_result("") is None


def test_align_coverage_drops_out_of_range():
    from eval.judge import align_coverage

    got = align_coverage({"covered": [1, 9], "missed": [2]}, total=3)
    assert 9 not in got["covered"]
    assert got["covered"] == [1]


def test_align_coverage_counts_unjudged_as_missed():
    """漏判 =未证明覆盖 → 算missed（宁松勿严也要有底线）"""
    from eval.judge import align_coverage

    got = align_coverage({"covered": [1]}, total=4)
    assert got["covered"] == [1]
    assert got["missed"] == [2, 3, 4]


def test_align_coverage_resolves_conflict_to_covered():
    from eval.judge import align_coverage

    got = align_coverage({"covered": [1, 2], "missed": [2]}, total=2)
    assert got["covered"] == [1, 2]
    assert got["missed"] == []


# ---- 判定 prompt 的口径指令 ----

def test_coverage_prompt_does_not_leak_evidence():
    """
    evidence 不得进入判定 prompt

    🔴 自检实测发现的诱导：提炼出的 evidence 往往与 point 几乎一字不差，
    裁判看到「参考原文」会转向字面比对，与「同义改写算命中」直接打架。
    """
    from eval.judge import build_coverage_prompt

    prompt = build_coverage_prompt("q", "a", [
        {"point": "要点一的说法", "evidence": "这里是一段只应存在于校验阶段的原文"}
    ])
    assert "只应存在于校验阶段的原文" not in prompt
    assert "要点一的说法" in prompt


def test_coverage_prompt_states_permissive_and_layer_separation():
    """宽松口径 + 只判覆盖不判正确，两条都必须显式写出来"""
    from eval.judge import build_coverage_prompt

    prompt = build_coverage_prompt("q", "a", [{"point": "p", "evidence": "e"}])
    assert "宽松口径" in prompt
    assert "同义改写" in prompt
    assert "不判断答得对不对" in prompt
    assert "不要要求逐字一致" in prompt


def test_coverage_prompt_handles_preface_refusal():
    """「资料里没有记录」+ 后续补充 → 补充部分算覆盖"""
    from eval.judge import build_coverage_prompt

    prompt = build_coverage_prompt("q", "a", [{"point": "p", "evidence": "e"}])
    assert "开头的能力说明不是答案的一部分" in prompt


def test_judge_coverage_short_circuits_without_call():
    """没有要点时不该调模型（省调用，也避免空判被算成全missed）"""
    from eval.judge import judge_coverage

    called = False

    class _Boom:
        async def ainvoke(self, prompt):
            nonlocal called
            called = True
            raise AssertionError("不该被调用")

    got = asyncio.run(judge_coverage(_Boom(), "q", "a", []))
    assert got == {"covered": [], "missed": [], "coverage_rate": 0.0}
    assert not called


def test_judge_coverage_returns_none_on_parse_failure():
    """解析失败必须返回 None（= 未判定），绝不默认成全覆盖"""
    from eval.judge import judge_coverage

    class _Bad:
        async def ainvoke(self, prompt):
            return type("R", (), {"content": "完全不是 JSON"})()

    assert asyncio.run(judge_coverage(_Bad(), "q", "a", [{"point": "p"}])) is None


def test_judge_coverage_returns_rate():
    from eval.judge import judge_coverage

    class _Ok:
        async def ainvoke(self, prompt):
            return type("R", (), {"content": '{"covered":[1],"missed":[2,3,4]}'})()

    got = asyncio.run(judge_coverage(_Ok(), "q", "a", [{"point": f"p{i}"} for i in range(4)]))
    assert got["covered"] == [1]
    assert got["missed"] == [2, 3, 4]
    assert got["coverage_rate"] == pytest.approx(0.25)


# ---- 粒度错配检测（首轮实测 35.3% 触发的信号）----

def test_granularity_mismatch_detected_when_clustered_low():
    """17 条里15 条挤在低分区 → 必须判为粒度错配"""
    from eval.metrics import summary_layer4

    # 逐字复刻首轮真实分布（0/0.2/0.4/0.6/1.0，无中间值，14/17 落在 ≤40%）
    covs = [0, 0, 1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 3, 3, 3, 5]
    records = [_rec(f"q{i:02d}", "medium", c, 5) for i, c in enumerate(covs)]
    out = summary_layer4(records)
    assert out["granularity_mismatch"] is True
    assert out["interpretable"] is False
    assert "不可解读" in out["granularity_note"]


def test_normal_spread_not_flagged():
    """
    分布正常时不能误报错配

    ⚠️ 只断言 `granularity_mismatch`，**不断言 `interpretable`**：
    这批样本都是整篇分母（`_rec` 不带 scope），按 2026-10-21 修正后的规则
    「一条都没裁剪」本身就要判不可解读 —— 与分布是否正常无关。
    分母裁剪相关的可解读性判断见 `test_eval_focus_alignment.py`。
    """
    from eval.metrics import summary_layer4

    covs = [0, 1, 1, 2, 3, 3, 4, 4, 5, 5, 2, 1, 4, 3, 5, 0, 2]
    records = [_rec(f"q{i:02d}", "medium", c, 5) for i, c in enumerate(covs)]
    out = summary_layer4(records)
    assert out["granularity_mismatch"] is False


def test_too_few_samples_not_flagged():
    """样本太少看不出分布时，不做判定（而不是默认没问题）"""
    from eval.metrics import summary_layer4

    out = summary_layer4([_rec("q1", "medium", 0, 5), _rec("q2", "medium", 1, 5)])
    assert out["granularity_mismatch"] is False


def test_high_mean_low_stdev_not_flagged():
    """均值高（整体答得好）即使集中也不算错配"""
    from eval.metrics import summary_layer4

    covs = [5, 5, 5, 4, 5, 4, 5, 5]
    records = [_rec(f"q{i:02d}", "medium", c, 5) for i, c in enumerate(covs)]
    out = summary_layer4(records)
    assert out["granularity_mismatch"] is False
