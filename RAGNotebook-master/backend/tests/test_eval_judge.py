"""
Layer 2 裁判解析与汇总的测试

裁判的解析必须防御性强：模型常把 JSON 包在代码块里或加解释。
解析失败要标记为「未判定」而不是默认通过——否则指标会被悄悄虚高。

另外锁死一条教训：裁判**不负责**判「编造编号」。
实测它会把「资料里没被引用的编号」误报成 fabricated，
某轮刷出 30 条虚假编造编号，把引用支持率从 79% 压到 47%。
越界引用改由确定性函数判定，这里的测试防止它被重新塞回裁判职责。
"""

from eval.judge import (
    align_judgement,
    build_judge_prompt,
    parse_judge_result,
    summarize_judgement,
)

# ---------- prompt 构造 ----------

def test_build_judge_prompt_lists_only_judgeable_indices():
    """prompt 必须明确圈定待判编号，避免裁判对没引用的资料乱表态"""
    prompt = build_judge_prompt(
        "问题", "见[2]的结论", [{"source_type": "note", "title": "笔记", "snippet": "内容"}], judgeable=[2]
    )
    assert "回答里出现的引用编号只有：[2]" in prompt
    assert "请只针对这些编号" in prompt


def test_build_judge_prompt_handles_missing_sources():
    """无资料时不应抛错，且要给出「没有可用资料」的提示"""
    prompt = build_judge_prompt("问题", "见[1]", [], judgeable=[1])
    assert "本次回答没有任何可用资料" in prompt


def test_parse_judge_result_plain_json():
    """标准 JSON 直接解析"""
    result = parse_judge_result('{"supported": [1, 2], "unsupported": [3]}')
    assert result["supported"] == [1, 2]
    assert result["unsupported"] == [3]


def test_parse_judge_result_extracts_from_code_fence():
    """模型爱把 JSON 放进 ```json 代码块，必须能提取出来"""
    raw = '判定如下：\n```json\n{"supported": [1], "unsupported": []}\n```\n以上。'
    result = parse_judge_result(raw)
    assert result["supported"] == [1]


def test_parse_judge_result_returns_none_on_garbage():
    """解析不了就返回 None（未判定），绝不默认成通过"""
    assert parse_judge_result("我无法判断") is None
    assert parse_judge_result("") is None


def test_parse_judge_result_tolerates_missing_keys():
    """缺字段按空处理，不能 KeyError 崩掉整轮评测"""
    result = parse_judge_result('{"supported": [1]}')
    assert result == {"supported": [1], "unsupported": []}


def test_parse_judge_result_ignores_fabricated_key():
    """模型多吐的 fabricated 字段必须被忽略，防止绕开确定性口径"""
    result = parse_judge_result('{"supported": [1], "unsupported": [], "fabricated": [9]}')
    assert "fabricated" not in result
    assert result["supported"] == [1]


# ---------- 对齐到待判定集合 ----------

def test_align_judgement_drops_indices_not_asked_about():
    """裁判报出没让它判的编号属于虚增，必须丢弃"""
    result = align_judgement({"supported": [1, 7], "unsupported": [2, 8]}, judgeable=[1, 2])
    assert result == {"supported": [1], "unsupported": [2]}


def test_align_judgement_counts_omitted_as_unsupported():
    """漏判的编号按「未被证明支撑」计，宁可严不可松"""
    result = align_judgement({"supported": [1], "unsupported": []}, judgeable=[1, 2])
    assert result == {"supported": [1], "unsupported": [2]}


def test_align_judgement_does_not_double_count():
    """同一编号同时出现在两个列表里只算被支撑一次，避免分母虚高"""
    result = align_judgement({"supported": [1], "unsupported": [1]}, judgeable=[1])
    assert result == {"supported": [1], "unsupported": []}


def test_align_judgement_partitions_judgeable():
    """输出必须是 judgeable 的一个划分：不多不少不重"""
    result = align_judgement({"supported": [1, 2], "unsupported": [3]}, judgeable=[1, 2, 3, 4])
    assert set(result["supported"]) | set(result["unsupported"]) == {1, 2, 3, 4}
    assert not set(result["supported"]) & set(result["unsupported"])


# ---------- 汇总 ----------

def test_summarize_judgement_computes_support_rate():
    """引用支持率 = 被支撑的引用数 / 总引用数"""
    result = summarize_judgement([
        {"id": "q1", "supported": [1, 2], "unsupported": [3]},
        {"id": "q2", "supported": [1], "unsupported": []},
    ])
    assert result["total_citations"] == 4
    assert result["supported_citations"] == 3
    assert result["citation_support_rate"] == 0.75


def test_summarize_judgement_excludes_unjudged():
    """未判定的样本不能进分母，否则指标失真"""
    result = summarize_judgement([
        {"id": "q1", "supported": [1], "unsupported": []},
        None,
    ])
    assert result["judged_records"] == 1
    assert result["unjudged_records"] == 1
    assert result["citation_support_rate"] == 1.0


def test_summarize_judgement_zero_citations_is_safe():
    """没有任何可判定引用时不能除零崩掉"""
    result = summarize_judgement([{"id": "q1", "supported": [], "unsupported": []}])
    assert result["total_citations"] == 0
    assert result["citation_support_rate"] == 0.0
