"""多题生成与「题目必须紧扣原文」的解析契约（2026-11-07）。

原来生成失败会返回一道通用假题「请回顾这篇笔记的主要内容」，
用户答对了也会被记成一次有效复习 —— 这组测试锁住它不再回来。
"""
import json

import pytest

from app.services.review_service import _parse_question_payload


def _item(n=1, **overrides):
    base = {
        "question": f"第{n}题问的是什么？",
        "choices": ["索引失效", "缓存穿透", "连接池耗尽", "主从延迟"],
        "answer": "索引失效",
        "evidence": "原文：联合索引最左前缀不匹配时索引会失效",
    }
    base.update(overrides)
    return base


def test_parses_multiple_questions_with_evidence():
    raw = json.dumps([_item(1), _item(2, answer="缓存穿透")], ensure_ascii=False)
    out = _parse_question_payload(raw, 3)
    assert len(out) == 2
    assert out[0]["evidence"].startswith("原文：")
    assert out[1]["answer"] == "缓存穿透"


def test_strips_markdown_fence_and_preamble():
    raw = "好的，题目如下：\n```json\n" + json.dumps([_item()], ensure_ascii=False) + "\n```"
    assert len(_parse_question_payload(raw, 3)) == 1


def test_single_object_is_tolerated():
    """模型偶尔不按要求返回数组，别让整轮回顾白跑"""
    assert len(_parse_question_payload(json.dumps(_item(), ensure_ascii=False), 3)) == 1


def test_caps_at_requested_count():
    raw = json.dumps([_item(i) for i in range(6)], ensure_ascii=False)
    assert len(_parse_question_payload(raw, 3)) == 3


def test_question_with_answer_not_in_choices_is_dropped():
    """答案不在选项里 = 判不了分，宁可少一题也不能给用户做"""
    raw = json.dumps([_item(answer="一个不存在的选项"), _item(2)], ensure_ascii=False)
    out = _parse_question_payload(raw, 3)
    assert len(out) == 1
    assert out[0]["question"] == "第2题问的是什么？"


def test_incomplete_items_are_dropped():
    raw = json.dumps([
        {"question": "缺选项", "answer": "x"},
        {"question": "", "choices": ["a", "b"], "answer": "a"},
        _item(3),
    ], ensure_ascii=False)
    assert len(_parse_question_payload(raw, 5)) == 1


def test_missing_evidence_is_allowed_but_empty():
    """evidence 是紧密度约束，缺失不该让整题作废"""
    item = _item()
    item.pop("evidence")
    assert _parse_question_payload(json.dumps([item], ensure_ascii=False), 1)[0]["evidence"] == ""


def test_garbage_output_raises_instead_of_fabricating():
    with pytest.raises((ValueError, json.JSONDecodeError)):
        _parse_question_payload("模型说它不会", 3)


def test_prompt_requires_evidence_and_count():
    """提示词里必须有原文依据约束和可变的题数，否则「紧密相关」只是口号"""
    from app.utils.prompt_loader import load_prompt

    text = load_prompt("review_question_prompt")
    assert "{count}" in text
    assert "evidence" in text
    assert "原文" in text
