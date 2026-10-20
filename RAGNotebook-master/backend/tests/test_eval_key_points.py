"""
Layer 4 要点集的校验测试

**为什么这些测试必须存在**：`_evidence_in_content` 是「挡住幻觉要点」的唯一防线，
而它在这轮开发里**误杀了 9/16 篇**—— 每一次都是因为模型引用原文的排版习惯
超出了预期（Markdown 标记、省略号拼接、列表项拼接）。

这类错误的危险在于：脚本**不报错**，只是让正确的要点被静默丢弃，
Layer 4 的分母随之缩水、数字虚高。所以每一条放宽规则都必须有对应的反向测试，
确认「放宽」没有把真幻觉一起放进来。
"""

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

CONTENT = """## 4. 标准步骤
#### 4.2 模拟教学
假设向非专业听众解释。使用短句、类比和具体例子。
- 把抄写当作理解。
- 用类比替代机制，导致类比失真。

## 9. 常见误区
- 把“人为失误”当作最终根因。
- 只记录发生了什么，不分析为什么发生。
- 行动项过多且无法跟踪。
"""


# ---- 排版差异必须容忍（这三条都误杀过正确要点）----

def test_tolerates_markdown_level_mismatch():
    """### 与 #### 的差异不算幻觉 —— 首版就栽在这"""
    from eval.key_points import _evidence_in_content

    assert _evidence_in_content("### 4.2 模拟教学\n假设向非专业听众解释。", CONTENT)


def test_tolerates_quote_style():
    """「」与 "" 的差异不算幻觉"""
    from eval.key_points import _evidence_in_content

    assert _evidence_in_content("把“人为失误”当作最终根因", CONTENT)


def test_tolerates_ellipsis_join():
    """用……掐掉中间再拼接，两段都出自原文就应放行"""
    from eval.key_points import _evidence_in_content

    assert _evidence_in_content(
        "假设向非专业听众解释。……行动项过多且无法跟踪。", CONTENT
    )


def test_tolerates_list_items_joined_without_markers():
    """模型抹掉 `- ` 前缀和换行后连续拼接，逐句命中即放行"""
    from eval.key_points import _evidence_in_content

    assert _evidence_in_content(
        "把“人为失误”当作最终根因。只记录发生了什么，不分析为什么发生。"
        "行动项过多且无法跟踪。",
        CONTENT,
    )


# ---- 真幻觉必须拦住（放宽规则的代价，逐条兜住）----

def test_blocks_fully_fabricated_evidence():
    from eval.key_points import _evidence_in_content

    assert not _evidence_in_content("费曼学习法能提升记忆力三倍并预防老年痴呆", CONTENT)


def test_blocks_ellipsis_with_fabricated_segment():
    """省略号拼接里只要有一段是编的就得拒 —— 不能只看首段"""
    from eval.key_points import _evidence_in_content

    assert not _evidence_in_content(
        "假设向非专业听众解释。……每季度需缴纳三千元版权费。", CONTENT
    )


def test_blocks_sentence_join_with_any_fabricated_sentence():
    """
    一句真+ 一句假 → 拒（拼接型幻觉的兜底）

    🔴 这条测试是在发现**两条策略互相兜底**后才补上的：
    曾用「省略号全命中」与「句号过半命中」两条策略任一通过即放行，
    结果省略号里的假句能被句号策略捞回来 —— 真幻觉就这么漏了。
    现在统一成「每句都命中」，没有可钻的空子。
    """
    from eval.key_points import _evidence_in_content

    assert not _evidence_in_content(
        "把“人为失误”当作最终根因。必须先定责再记录，否则流程不完整。", CONTENT
    )


def test_blocks_empty_evidence():
    from eval.key_points import _evidence_in_content

    assert not _evidence_in_content("", CONTENT)


# ---- validate_key_points 的三道闸门 ----

def test_validate_accepts_wellformed():
    from eval.key_points import validate_key_points

    ok, reason = validate_key_points(
        {
            "key_points": [
                {"point": "模拟教学要假设向非专业听众解释", "evidence": "假设向非专业听众解释。"},
                {"point": "常见误区含把抄写当理解", "evidence": "- 把抄写当作理解。"},
                {"point": "行动项过多无法跟踪", "evidence": "行动项过多且无法跟踪。"},
            ]
        },
        CONTENT,
    )
    assert ok, reason


def test_validate_rejects_too_few():
    """少于下限 = 提炼失败或原文太薄，必须拒"""
    from eval.key_points import MIN_KEY_POINTS, validate_key_points

    candidate = {
        "key_points": [
            {"point": "a" * 10, "evidence": "假设向非专业听众解释。"},
            {"point": "b" * 10, "evidence": "行动项过多且无法跟踪。"},
        ]
    }
    if MIN_KEY_POINTS > 2:
        ok, reason = validate_key_points(candidate, CONTENT)
        assert not ok
        assert "少于下限" in reason


def test_validate_rejects_missing_evidence():
    from eval.key_points import validate_key_points

    ok, reason = validate_key_points(
        {
            "key_points": [
                {"point": "x", "evidence": "假设向非专业听众解释。"},
                {"point": "y", "evidence": ""},
                {"point": "z", "evidence": "行动项过多且无法跟踪。"},
            ]
        },
        CONTENT,
    )
    assert not ok
    assert "evidence" in reason


def test_validate_rejects_empty_list():
    from eval.key_points import validate_key_points

    ok, _ = validate_key_points({"key_points": []}, CONTENT)
    assert not ok


def test_validate_allows_over_max_because_extract_truncates():
    """
    超过上限**不拒**（由 extract_one 截断）

    杂记型语料（骑行+收纳+预算+睡眠+订单履约）天然要点多，
    硬卡上限等于让它永远进不了 Layer 4。
    """
    from eval.key_points import validate_key_points

    candidate = {
        "key_points": [
            {"point": f"要点{i}", "evidence": ev}
            for i, ev in enumerate(
                ["假设向非专业听众解释。", "把抄写当作理解。", "行动项过多且无法跟踪。",
                 "只记录发生了什么，不分析为什么发生。", "用类比替代机制，导致类比失真。",
                 "把“人为失误”当作最终根因。"]
            )
        ]
    }
    ok, reason = validate_key_points(candidate, CONTENT)
    assert ok, reason


# ---- 解析 ----

def test_parse_extract_result_handles_code_fence():
    from eval.key_points import parse_extract_result

    text = '```json\n{"key_points": [{"point": "a", "evidence": "b"}]}\n```'
    points = parse_extract_result(text)
    assert points and points[0]["point"] == "a"


def test_parse_extract_result_returns_none_on_garbage():
    from eval.key_points import parse_extract_result

    assert parse_extract_result("完全不是 JSON") is None
    assert parse_extract_result("") is None


def test_parse_extract_result_returns_none_when_missing_key():
    from eval.key_points import parse_extract_result

    assert parse_extract_result('{"other": 1}') is None


@pytest.mark.parametrize("bad", ['{"key_points": "not a list"}', '[1,2,3]'])
def test_parse_extract_result_rejects_wrong_shapes(bad):
    from eval.key_points import parse_extract_result

    assert parse_extract_result(bad) is None
