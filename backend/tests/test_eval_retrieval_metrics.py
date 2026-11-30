"""
检索质量指标（方案里的 Layer 2）纯函数测试

口径来自 `eval-plan.md` §2。这层指标最容易被「改一行代码就变好看」，
所以关键行为都用测试锁死：
- 比对键用标题且要归一化（知识库来源带 .md 后缀）
- 未召回的样本 MRR 记 0，不是从分母剔除
- 抗干扰率的分母排除「标准来源没召回」的样本
"""

from eval.metrics import (
    RETRIEVAL_TOP_K,
    expected_titles,
    first_relevant_rank,
    is_distractor_resistant,
    is_precision_at_1,
    is_recall_hit,
    reciprocal_rank,
    source_titles,
    summary_layer_retrieval,
)

GT = "数据库索引优化实践"
GT_MD = "HTTP 缓存机制详解"


def _record(**overrides) -> dict:
    """构造一条检索型样本，默认「第 1 条就命中」"""
    base = {
        "id": "q_001",
        "query": "索引怎么优化",
        "difficulty": "medium",
        "expected_tool": "search_knowledge_tool",
        "ground_truth_title": GT,
        "distractor_titles": [],
        "sources": [{"title": GT, "source_id": "note:n1"}],
        "error": None,
    }
    base.update(overrides)
    return base


# ---------- 标题提取与归一化 ----------

def test_expected_titles_collects_single_and_multi():
    """单来源走 ground_truth_title，多来源走 ground_truth_titles，两者都要收"""
    record = {"ground_truth_title": GT, "ground_truth_titles": ["另一篇", GT]}
    assert expected_titles(record) == [GT, "另一篇"]


def test_expected_titles_normalizes_md_suffix():
    """知识库来源在样本里可能写成带 .md 的形式，必须归一化"""
    assert expected_titles({"ground_truth_title": f"{GT_MD}.md"}) == [GT_MD]


def test_source_titles_keeps_position_for_empty_title():
    """
    来源标题为空的位置必须占位，不能过滤掉——
    一过滤后续排名整体前移，MRR 会虚高
    """
    record = {"sources": [{"title": ""}, {"title": GT}]}
    assert source_titles(record) == ["", GT]


def test_source_titles_normalizes_md_suffix_from_kb():
    """知识库来源经 source_formatter 返回的标题带 .md，比对前要归一化"""
    record = {"sources": [{"title": f"{GT_MD}.md"}]}
    assert source_titles(record) == [GT_MD]


# ---------- 排名 ----------

def test_first_relevant_rank_finds_position():
    """标准来源在第 3 条 → 排名 3"""
    record = _record(sources=[{"title": "a"}, {"title": "b"}, {"title": GT}])
    assert first_relevant_rank(record) == 3


def test_first_relevant_rank_returns_none_when_not_recalled():
    """没召回到就是 None，不是 0——两者语义不同"""
    record = _record(sources=[{"title": "无关笔记"}])
    assert first_relevant_rank(record) is None


def test_first_relevant_rank_returns_none_without_ground_truth():
    """拒答型样本没有标准来源，不参与排名"""
    assert first_relevant_rank(_record(ground_truth_title=None)) is None


# ---------- Recall@5 ----------

def test_is_recall_hit_boundary_at_top_k():
    """恰好落在第 5 条算命中，第 6 条不算——边界必须精确"""
    in_bound = _record(sources=[{"title": "x"}] * 4 + [{"title": GT}])
    out_bound = _record(sources=[{"title": "x"}] * 5 + [{"title": GT}])
    assert is_recall_hit(in_bound) is True
    assert is_recall_hit(out_bound) is False


def test_recall_top_k_matches_plan():
    """方案定的是 Recall@5，改动需同步文档"""
    assert RETRIEVAL_TOP_K == 5


# ---------- MRR ----------

def test_reciprocal_rank_values():
    """MRR 用倒数排名：第 1 条 = 1.0，第 2 条 = 0.5"""
    assert reciprocal_rank(_record()) == 1.0
    assert reciprocal_rank(_record(sources=[{"title": "x"}, {"title": GT}])) == 0.5


def test_reciprocal_rank_zero_when_not_recalled():
    """未召回记 0，而不是从分母剔除——MRR 反映「召回得靠不靠前」"""
    assert reciprocal_rank(_record(sources=[{"title": "无关"}])) == 0.0


# ---------- Precision@1 ----------

def test_precision_at_1_true_only_for_top_position():
    """只有第 1 条就是标准来源才算命中"""
    assert is_precision_at_1(_record()) is True
    assert is_precision_at_1(_record(sources=[{"title": "x"}, {"title": GT}])) is False


# ---------- 抗干扰率 ----------

def test_distractor_resistance_none_when_not_recalled():
    """
    标准来源没召回时返回 None（不进分母）——
    那不是抗干扰的锅，否则召回问题会被重复算成抗干扰问题
    """
    record = _record(sources=[{"title": "干扰项"}], distractor_titles=["干扰项"])
    assert is_distractor_resistant(record) is None


def test_distractor_resistance_false_when_distractor_ranks_higher():
    """干扰项排在标准来源之前 → 被干扰压制"""
    record = _record(
        sources=[{"title": "干扰项"}, {"title": GT}],
        distractor_titles=["干扰项"],
    )
    assert is_distractor_resistant(record) is False


def test_distractor_resistance_true_when_gt_ranks_higher():
    """标准来源排在干扰项前面 → 抗干扰通过"""
    record = _record(
        sources=[{"title": GT}, {"title": "干扰项"}],
        distractor_titles=["干扰项"],
    )
    assert is_distractor_resistant(record) is True


def test_distractor_resistance_true_when_no_distractor_appeared():
    """干扰项根本没出现在结果里，当然算抗干扰成功"""
    record = _record(sources=[{"title": GT}], distractor_titles=["某个干扰项"])
    assert is_distractor_resistant(record) is True


def test_distractor_resistance_none_without_distractor_labels():
    """没有标注干扰项的样本不进该指标的分母"""
    assert is_distractor_resistant(_record()) is None


# ---------- 聚合 ----------

def test_summary_retrieval_counts_and_ratios():
    """聚合必须同时给出条数，样本量小的时候只看百分比会误判精度"""
    records = [
        _record(id="q1"),                                                     # 命中
        _record(id="q2", sources=[{"title": "x"}, {"title": GT}]),            # 召回但非第一
        _record(id="q3", sources=[{"title": "完全无关"}]),                     # 未召回
    ]
    result = summary_layer_retrieval(records)
    assert result["retrieval_total"] == 3
    assert result["recall_hits"] == 2
    assert abs(result["recall"] - 2 / 3) < 1e-9
    assert result["precision_at_1_hits"] == 1
    assert abs(result["mrr"] - (1.0 + 0.5 + 0.0) / 3) < 1e-9


def test_summary_retrieval_excludes_samples_without_ground_truth():
    """拒答型 / 干扰型样本没有标准来源，不参与检索质量分母"""
    records = [
        _record(id="q1"),
        _record(id="q2", ground_truth_title=None, sources=[]),
    ]
    result = summary_layer_retrieval(records)
    assert result["retrieval_total"] == 1


def test_summary_retrieval_excludes_error_records():
    """执行失败的样本不能进分母"""
    records = [_record(id="q1"), _record(id="q2", error="TimeoutError")]
    result = summary_layer_retrieval(records)
    assert result["retrieval_total"] == 1


def test_summary_retrieval_empty_pool_does_not_divide_by_zero():
    """没有检索型样本时全部指标为 0，不能抛异常"""
    result = summary_layer_retrieval([])
    assert result["retrieval_total"] == 0
    assert result["recall"] == 0.0
    assert result["mrr"] == 0.0
    assert result["distractor_resistance"] == 0.0


def test_summary_retrieval_distractor_denominator_excludes_unrecalled():
    """
    抗干扰率的分母只含「标准来源被召回且标了干扰项」的样本：
    第 3 条未召回的样本不该拉低抗干扰率
    """
    records = [
        _record(id="q1", distractor_titles=["干扰项"]),                        # 召回 + 抗干扰成功
        _record(
            id="q2",
            sources=[{"title": "干扰项"}],
            distractor_titles=["干扰项"],
        ),  # 未召回 → 不进分母
    ]
    result = summary_layer_retrieval(records)
    assert result["distractor_total"] == 1
    assert result["distractor_resistant_hits"] == 1
    assert result["distractor_resistance"] == 1.0


# ---------- 2026-10-20 新增：不限位置的召回率 + 首命中排名分布 ----------
#
# 背景：本轮 61 条检索型样本里，Recall@5 = 80.3%（49/61），12 条记未召回。
# 逐条查下来其中 4 条（q_012/028/031/043）期望来源**确实在候选集里**，
# 只是排在第 7~10 位被 top5 切掉 —— 与「根本没召回」性质完全不同，
# 但在 Recall@5 里同为 0 分。这个区分决定了该去优化重排还是优化召回。


def test_summary_retrieval_reports_recall_any_independent_of_top_k():
    """期望来源排在第 6~10 位：Recall@5 记 0，召回率(不限位置) 记 1"""
    sources = [{"title": f"干扰{i}"} for i in range(9)] + [{"title": GT}]
    records = [_record(id="q1", sources=sources)]
    result = summary_layer_retrieval(records)
    assert result["recall"] == 0.0, "第 10 位不该算 Recall@5 命中"
    assert result["recall_any"] == 1.0, "但在候选集里就该计入召回率"


def test_summary_retrieval_recall_any_excludes_truly_missed():
    """期望来源完全不在候选集里：两个口径都记 0"""
    records = [_record(id="q1", sources=[{"title": "完全无关的笔记"}])]
    result = summary_layer_retrieval(records)
    assert result["recall"] == 0.0
    assert result["recall_any"] == 0.0
    assert result["rank_histogram"]["未召回"] == 1


def test_summary_retrieval_recall_any_never_below_recall_at_k():
    """恒等约束：Recall@5 的命中集是召回率(不限位置)的子集，前者不可能更高"""
    records = [
        _record(id="q1"),                                                    # 第1位命中
        _record(id="q2", sources=[{"title": "x"}, {"title": GT}]),            # 第2位命中
        _record(id="q3", sources=[{"title": f"噪声{i}"} for i in range(9)] + [{"title": GT}]),  # 第10位
        _record(id="q4", sources=[{"title": "噪声"}]),                       # 未召回
    ]
    result = summary_layer_retrieval(records)
    assert result["recall_any_hits"] >= result["recall_hits"]


def test_summary_retrieval_rank_histogram_buckets():
    """排名直方图按 1 / 2-3 / 4-5 / 6-10 / 11+ / 未召回 分桶"""
    def _with_rank(rank: int | None) -> dict:
        if rank is None:
            return _record(id=f"q{rank}", sources=[{"title": "噪声"}])
        src = [{"title": f"噪声{i}"} for i in range(rank - 1)] + [{"title": GT}]
        return _record(id=f"q{rank}", sources=src)

    records = [_with_rank(r) for r in (1, 2, 5, 7, 12, None)]
    hist = summary_layer_retrieval(records)["rank_histogram"]
    assert hist["第1位"] == 1
    assert hist["第2-3位"] == 1
    assert hist["第4-5位"] == 1
    assert hist["第6-10位"] == 1
    assert hist["第11位以后"] == 1
    assert hist["未召回"] == 1


def test_summary_retrieval_histogram_sums_to_sample_count():
    """直方图各桶之和必须等于样本数，否则报告会误导"""
    records = [
        _record(id="q1"),
        _record(id="q2", sources=[{"title": "噪声"}]),
        _record(id="q3", sources=[{"title": "a"}, {"title": GT}]),
    ]
    hist = summary_layer_retrieval(records)["rank_histogram"]
    assert sum(hist.values()) == 3


def test_summary_retrieval_empty_pool_is_safe():
    """没有检索型样本时不应除零崩溃"""
    result = summary_layer_retrieval([])
    assert result["retrieval_total"] == 0
    assert result["recall"] == 0.0
    assert result["recall_any"] == 0.0


# ---------- 指代题 vs 明确题分组（2026-10-20）----------
#
# 背景：本轮 19 条漏召回交裁判判金标合理性 → correct/ambiguous/wrong = 8/8/3，
# 即 58% 是金标指代歧义而非检索失败。
# ⚠️ 词面判断**逐条判不准**：初版把「我记的 EXPLAIN 输出字段那篇」也当指代，
# 过判 6 条、准确率仅 12/19；改为「指代词 + 无具体技术名词」后升到 15/19、过判 1 条。
# 但**分组统计才是稳的**：明确题 97.1% vs 指代题 74.1%。所以只做分组，不做单条判定。

from eval.metrics import (  # noqa: E402
    has_vague_reference,
    summarize_reference_ambiguity,
)


def test_has_vague_reference_detects_pronoun_questions():
    assert has_vague_reference({"query": "我记的卡片笔记那篇"})
    assert has_vague_reference({"query": "我当时怎么记的？"})


def test_concrete_term_overrides_pronoun_marker():
    """
    「我记的 EXPLAIN 输出字段那篇」**不算**指代题 —— 有具体技术名词可定位。
    实测 8 条金标正确样本里 5 条都带「我记的」，初版把它们全误判成指代题，
    是当时过判 6 条的根因。这条锁住修订后的判定规则。
    """
    assert not has_vague_reference({"query": "我记的 EXPLAIN 输出字段那篇"})
    assert not has_vague_reference({"query": "我记的 Cache-Control 和 ETag 那篇"})
    assert not has_vague_reference({"query": "我记的费曼学习法那篇，标准步骤是啥"})


def test_has_vague_reference_false_for_unique_keyword_questions():
    """点出唯一关键词的题目不算指代 —— 这是对照组，本轮召回率 97.1%"""
    assert not has_vague_reference({"query": "怎么记录用户动作并看流程掉哪儿来着"})


def test_has_vague_reference_requires_pronoun_marker():
    """含具体名词但无指代词 → 明确题（不进入歧义池）"""
    assert not has_vague_reference({"query": "Redis 缓存与数据库一致性怎么处理"})


def test_has_vague_reference_is_case_insensitive():
    assert not has_vague_reference({"query": "我记的 explain 输出字段那篇"})
    assert not has_vague_reference({"query": "我记的 cache-control 那篇"})


def test_summarize_ambiguity_splits_by_recall_rate():
    """明确题全召回、指代题部分漏 —— 两组召回率必须分开报，不能混成一个数"""
    records = [
        _record(id="c1", query="我记的 EXPLAIN 输出字段那篇"),          # 明确 + 命中
        _record(id="c2", query="我记的 Cache-Control 那篇"),             # 明确 + 命中
        _record(id="v1", query="我记的卡片笔记那篇"),                    # 指代 + 命中
        _record(id="v2", query="我记的书末索引那篇笔记",
                sources=[{"title": "完全无关"}]),                        # 指代 + 漏
    ]
    result = summarize_reference_ambiguity(records)
    assert result["clear_total"] == 2
    assert result["clear_recall_rate"] == 1.0
    assert result["vague_total"] == 2
    assert result["vague_recall_rate"] == 0.5
    assert result["clear_minus_vague"] == 0.5


def test_summarize_ambiguity_excludes_records_without_gold():
    """无金标的样本不进分母，否则两类题不可比"""
    records = [
        {"id": "q1", "query": "我记的那篇", "sources": [], "error": None},  # 无 ground_truth
    ]
    result = summarize_reference_ambiguity(records)
    assert result["retrieval_total"] == 0
    assert result["vague_total"] == 0
    assert result["clear_total"] == 0


def test_summarize_ambiguity_excludes_failed_records():
    """执行失败的样本要排除，否则金标歧义会被算成检索问题"""
    records = [
        _record(id="e1", query="我记的那篇", error="TimeoutError: boom"),
        _record(id="c1", query="EXPLAIN 输出字段"),
    ]
    result = summarize_reference_ambiguity(records)
    assert result["retrieval_total"] == 1, "失败样本不进分母"
    assert result["clear_total"] == 1


def test_summarize_ambiguity_empty_is_safe():
    result = summarize_reference_ambiguity([])
    assert result["vague_recall_rate"] == 0.0
    assert result["clear_recall_rate"] == 0.0
    assert result["clear_minus_vague"] == 0.0


def test_summarize_ambiguity_reports_trusted_recall_rate():
    """
    可信召回率 = 排除金标歧义样本后的召回率。
    金标集带 `gold_ambiguity` 标记的样本，唯一答案不成立，不该算检索的锅。
    """
    records = [
        _record(id="t1", query="我记的 EXPLAIN 输出字段那篇"),        # 无歧义 + 命中
        _record(id="t2", query="我记的 Cache-Control 那篇"),           # 无歧义 + 命中
        _record(id="a1", query="我记的卡片笔记那篇",
                sources=[{"title": "噪声"}],
                gold_ambiguity={"sibling_count": 3}),                # 歧义 + 漏
    ]
    result = summarize_reference_ambiguity(records)
    assert result["gold_ambiguous_total"] == 1
    assert result["trusted_total"] == 2
    assert result["trusted_recalled"] == 2
    assert result["trusted_recall_rate"] == 1.0


def test_trusted_recall_rate_reflects_only_trusted_pool():
    """歧义样本的命中/失败都不得影响可信召回率的分子分母"""
    records = [
        _record(id="t1", query="我记的 EXPLAIN 输出字段那篇"),
        _record(id="a1", query="我记的卡片笔记那篇",
                gold_ambiguity={"sibling_count": 2}),   # 歧义但命中，也不进可信池
    ]
    result = summarize_reference_ambiguity(records)
    assert result["trusted_total"] == 1
    assert result["trusted_recalled"] == 1
    assert result["trusted_recall_rate"] == 1.0


def test_trusted_rate_zero_when_no_ambiguity_marked():
    """没有金标歧义标记时，可信召回率应等于全体召回（不是 0）"""
    records = [
        _record(id="t1", query="EXPLAIN 输出字段"),
        _record(id="t2", query="另一篇", sources=[{"title": "噪声"}]),
    ]
    result = summarize_reference_ambiguity(records)
    assert result["gold_ambiguous_total"] == 0
    assert result["trusted_total"] == 2
    assert result["trusted_recall_rate"] == 0.5
