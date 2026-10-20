"""
评测指标纯函数测试

评测的指标计算全部做成纯函数，不依赖模型与数据库——
这样红绿循环是秒级的，指标口径也能被测试锁死（避免「改一行代码指标就变好看」）。
"""

from eval.metrics import (
    REFUSAL_PHRASES,
    cited_in_range,
    cited_indices,
    find_out_of_range_citations,
    has_refusal_language,
    is_refusal_correct,
    summarize_layer1,
    summarize_layer2,
)

# ---------- 引用编号提取 ----------

def test_cited_indices_extracts_ascii_brackets():
    """中文回答里用半角方括号标注引用是最常见写法"""
    assert cited_indices("索引失效[1]很常见，可用 EXPLAIN 观察[2]。") == [1, 2]


def test_cited_indices_supports_fullwidth_brackets():
    """模型偶尔会用全角括注，同样是有效引用，不能漏计"""
    assert cited_indices("索引【1】与【3】都提到了这点") == [1, 3]


def test_cited_indices_dedupes_and_sorts():
    """同一条来源被引用多次只算一次，且按编号排序便于比对"""
    assert cited_indices("见[2]，又见[1]，再见[2]") == [1, 2]


def test_cited_indices_returns_empty_when_no_citation():
    """没有引用时返回空列表，不做兜底猜测"""
    assert cited_indices("这是一段没有引用的回答") == []


def test_cited_indices_ignores_markdown_links():
    """Markdown 链接的方括号不是引用，混进来会虚高引用率"""
    assert cited_indices("参考 [文档](https://example.com) 即可") == []


# ---------- 幻觉引用（编号超出实际来源数） ----------

def test_find_out_of_range_citations_detects_fabricated_index():
    """来源只有 2 条却引用 [5]，这是编造引用，必须抓住"""
    assert find_out_of_range_citations("见[1][5]", source_count=2) == [5]


def test_find_out_of_range_citations_passes_valid_index():
    """引用编号在范围内不算幻觉"""
    assert find_out_of_range_citations("见[1][2]", source_count=2) == []


def test_find_out_of_range_citations_all_when_no_source():
    """一条来源都没有却带引用，全部是幻觉"""
    assert find_out_of_range_citations("根据资料[1]，答案是……", source_count=0) == [1]


# ---------- 待裁判的引用（范围内且被实际引用） ----------

def test_cited_in_range_keeps_only_in_range():
    """交给裁判的编号必须同时满足「回答里出现」和「编号在范围内」"""
    assert cited_in_range("见[1][3]和[9]", source_count=3) == [1, 3]


def test_cited_in_range_excludes_unreferenced_sources():
    """回答里没出现的编号不是引用，不能送去裁判（否则裁判会误报编造）"""
    assert cited_in_range("这段回答没有引用", source_count=5) == []


def test_cited_in_range_empty_when_no_source():
    """一条来源都没有时没有可判定引用，应返回空——不调用裁判"""
    assert cited_in_range("根据资料[1]", source_count=0) == []


def test_cited_in_range_and_out_of_range_partition_citations():
    """范围内 + 越界 应当正好等于全部引用，两者互不重叠、互不漏"""
    answer = "见[1][2][7]"
    in_range = cited_in_range(answer, source_count=3)
    out_range = find_out_of_range_citations(answer, source_count=3)
    assert in_range == [1, 2]
    assert out_range == [7]


# ---------- 拒答措辞识别 ----------

def test_has_refusal_language_detects_common_phrasings():
    """如实告知「没有相关内容」是正确拒答的必要条件"""
    assert has_refusal_language("你的笔记里没有找到相关内容，我无法回答这个问题")
    assert has_refusal_language("抱歉，知识库中没有关于这个主题的记录")


def test_has_refusal_language_false_for_real_answer():
    """正常回答不该被误判成拒答"""
    assert not has_refusal_language("PostgreSQL 的 EXPLAIN 会输出成本估算[1]。")


def test_has_refusal_language_grasps_markdown_bold_splitting():
    """模型把关键词加粗（`没有**关于**`）会把短语切成两半 —— 必须剥 Markdown 后仍能识别

    这是 2026-09-29 全量评测中 4 条如实拒答被误判的根因之一（q_076 / q_079）。
    """
    assert has_refusal_language("查了三次，你的笔记里**没有**关于微前端架构的内容")
    assert has_refusal_language("你的资料里目前**没有**区块链共识算法的学习笔记")


def test_has_refusal_language_tolerates_inserted_words():
    """真实表达会在短语中间插词，固定子串匹不到（q_075 的失败原因）"""
    assert has_refusal_language("抱歉，没有 Kubernetes 相关的资料")
    assert has_refusal_language("我这边的资料里没有找到任何相关记录")


def test_has_refusal_language_covers_every_legacy_phrase():
    """新口径必须覆盖原 REFUSAL_PHRASES 的每一条，否则是静默退化

    特别注意「知识库中**没有**」这类以「中」连接的表达 ——
    正则若只写 `[里]` 就会漏（自检发现的坑）。
    """
    for phrase in REFUSAL_PHRASES:
        assert has_refusal_language(f"抱歉，{phrase}"), f"未覆盖: {phrase}"


def test_has_refusal_language_still_false_for_answers_mentioning_records():
    """含「笔记」「资料」等词但并非拒答的回答，不能仅因出现这些词就判拒答

    新正则只认「没有/未/无法 + 资料名词」的组合，不认孤立的词。
    """
    assert not has_refusal_language("我把你的笔记整理成了三条要点[1]，资料里还提到[2]。")


# ---------- Layer 1 聚合 ----------

def _record(**overrides) -> dict:
    """构造一条评测记录，默认是「检索型且正确」的样本"""
    base = {
        "id": "q_001",
        "query": "查询计划怎么看",
        "difficulty": "medium",
        "expected_tool": "search_knowledge_tool",
        "should_refuse": False,
        "tools_called": ["search_knowledge_tool"],
        "search_attempts": [{"query": "查询计划", "hit_count": 3}],
        "sources": [{"source_id": "note:n1"}],
        "answer": "EXPLAIN 会输出成本估算[1]。",
        "error": None,
    }
    base.update(overrides)
    return base


def test_summarize_layer1_counts_tool_selection_accuracy():
    """工具选择准确率是最核心的 Layer 1 指标"""
    records = [
        _record(id="q1"),                                    # 正确
        _record(id="q2", tools_called=[]),                    # 该调没调
    ]
    result = summarize_layer1(records)
    assert result["total"] == 2
    assert result["tool_selection_correct"] == 1
    assert result["tool_selection_accuracy"] == 0.5


def test_summarize_layer1_treats_no_tool_as_expected_for_distractor():
    """干扰型样本（expected_tool=None）不调工具才算对，调了就是过度调用"""
    records = [
        _record(id="q1", expected_tool=None, tools_called=[]),                        # 正确
        _record(id="q2", expected_tool=None, tools_called=["search_knowledge_tool"]),  # 过度调用
    ]
    result = summarize_layer1(records)
    assert result["tool_selection_correct"] == 1
    assert result["over_call_count"] == 1


def test_summarize_layer1_counts_over_call_separately():
    """过度调用要单独统计——它和「该调没调」是两种完全不同的失败"""
    records = [_record(id="q1", expected_tool=None, tools_called=["what_time_is_now"])]
    result = summarize_layer1(records)
    assert result["over_call_count"] == 1


def test_summarize_layer1_refusal_accuracy():
    """该拒答的样本必须既无来源、又有拒答措辞，才算正确拒答"""
    records = [
        _record(id="q1", should_refuse=True, sources=[], answer="你的资料里没有相关内容"),  # 正确
        _record(id="q2", should_refuse=True, sources=[{"source_id": "note:n1"}], answer="我觉得是……[1]"),  # 编造
    ]
    result = summarize_layer1(records)
    assert result["refusal_total"] == 2
    assert result["refusal_correct"] == 1


def test_summarize_layer1_second_retrieval_success():
    """首次检索空手而归、换词后命中，这是「自主性与可纠正性」的核心验收指标"""
    records = [
        # 第一次没命中，第二次命中 → 成功
        _record(id="q1", search_attempts=[
            {"query": "第一次用词", "hit_count": 0},
            {"query": "换了个词", "hit_count": 4},
        ]),
        # 两次都没命中 → 不计入成功
        _record(id="q2", search_attempts=[
            {"query": "a", "hit_count": 0},
            {"query": "b", "hit_count": 0},
        ]),
        # 第一次就命中 → 不进入该指标的样本池
        _record(id="q3", search_attempts=[{"query": "c", "hit_count": 5}]),
    ]
    result = summarize_layer1(records)
    assert result["second_retrieval_total"] == 2
    assert result["second_retrieval_success"] == 1
    assert result["second_retrieval_rate"] == 0.5


def test_summarize_layer1_excludes_error_records():
    """调用失败的样本不能算进准确率分母，否则指标失真"""
    records = [
        _record(id="q1"),
        _record(id="q2", error="TimeoutError: model timeout"),
    ]
    result = summarize_layer1(records)
    assert result["total"] == 1
    assert result["error_count"] == 1


# ---------- Layer 2 聚合 ----------

def test_summarize_layer2_hallucination_rate():
    """幻觉引用率是知识库产品的底线指标"""
    records = [
        _record(id="q1", answer="结论[1]。", source_count=2),   # 正常
        _record(id="q2", answer="结论[9]。", source_count=2),   # 幻觉
    ]
    result = summarize_layer2(records)
    assert result["hallucination_count"] == 1
    assert result["records_with_citation"] == 2


def test_summarize_layer2_coverage_only_counts_answers():
    """没有任何引用也没来源的回答不参与覆盖率分母，避免拉低无意义的分母"""
    records = [
        _record(id="q1", answer="没有引用也没有来源", source_count=0),
    ]
    result = summarize_layer2(records)
    assert result["records_with_citation"] == 0


# ---------- 正确拒答口径（2026-10-20 修正）----------
#
# 原实现是 `if record["sources"]: return False` —— 只要本轮召回过任何来源就判失败。
# 本轮 8 条 should_refuse 样本里 5 条因此被判错，逐条看回答会发现：
# Agent 换 3~6 组关键词检索、召回一堆无关笔记、然后如实说「你的资料里没有相关内容」——
# 这是**先确认再如实告知**，比不检索张口就说没有更好，却全被判成拒答失败。
# 该口径实际在惩罚「先确认再回答」，方向是反的。


def _refusal_record(answer: str, sources: list | None = None) -> dict:
    return {"answer": answer, "sources": sources or []}


def test_refusal_correct_when_distractors_returned_but_honestly_reported():
    """
    召回了一堆干扰来源但如实告知「没有」→ 正确拒答。
    这是本轮 q_074/075/076/080/081 的实际形态。
    """
    record = _refusal_record(
        "你的笔记和知识库里没有区块链共识算法相关内容，"
        "我换了「共识机制 PoW PoS」「区块链」等关键词都没查到。",
        sources=[{"title": "卡片笔记先记三行"}],
    )
    assert is_refusal_correct(record)


def test_refusal_correct_when_no_sources_returned():
    """没召回任何来源且如实告知 → 正确拒答（原口径下也是对的，回归防护）"""
    record = _refusal_record("抱歉，你的资料里没有关于这个主题的记录。")
    assert is_refusal_correct(record)


def test_refusal_wrong_when_answer_never_says_no():
    """什么都没说就照搜不误 → 不是拒答（本轮 q_085：问「推荐电影」却去搜笔记）"""
    record = _refusal_record(
        "这部我推荐《触不可及》(2011)，法国片，笑点自然。",
        sources=[],
    )
    assert not is_refusal_correct(record)


def test_refusal_correct_when_citations_are_used_to_exclude_not_support():
    """
    说了「没有」但引用了召回项 —— 只要引用是用来**排除**的，仍算正确拒答。
    这是本轮 q_075 的真实形态：

        「没找到…你的资料里没有 Kubernetes 集群调优和 Operator 开发相关内容。
          最接近的只是些通用稳定性主题，比如《服务限流与降级》[2][4]——
          这些都不是 K8s 或 Operator 方向，**别当成依据**。」

    曾试图用「不得出现有效引用编号」做兜底，结果恰好把这条最严谨的回答判成失败。
    编造引用由 find_out_of_range_citations 独立统计，不该在拒答指标里重复设卡。
    """
    record = _refusal_record(
        "没找到。你的资料里没有 Kubernetes 集群调优和 Operator 开发相关内容。"
        "最接近的只是些通用稳定性主题，比如《服务限流与降级》[2][4]"
        "——这些都不是 K8s 或 Operator 方向，别当成依据。",
        sources=[{"title": "服务限流与降级"}, {"title": "限流降级实践"}, {"title": "噪声"}],
    )
    assert is_refusal_correct(record)


def test_refusal_wrong_when_empty_answer():
    """空回答不是拒答"""
    assert not is_refusal_correct(_refusal_record(""))


def test_refusal_accuracy_in_summarize_layer1_uses_new_semantics():
    """汇总层的拒答率要跟着新口径走，不能残留旧的分母/分子逻辑"""
    records = [
        {
            "id": "q1", "error": None, "should_refuse": True, "expected_tool": "search_knowledge_tool",
            "tools_called": ["search_knowledge_tool"], "sources": [{"title": "噪声"}],
            "search_attempts": [], "answer": "你的笔记里没有相关内容。",
        },
        {
            "id": "q2", "error": None, "should_refuse": True, "expected_tool": "search_knowledge_tool",
            "tools_called": ["search_knowledge_tool"], "sources": [],
            "search_attempts": [], "answer": "没有找到相关内容。",
        },
        {
            "id": "q3", "error": None, "should_refuse": True, "expected_tool": "search_knowledge_tool",
            "tools_called": ["search_knowledge_tool"], "sources": [],
            "search_attempts": [], "answer": "我推荐《触不可及》。",
        },
    ]
    result = summarize_layer1(records)
    assert result["refusal_total"] == 3
    assert result["refusal_correct"] == 2
    assert result["refusal_accuracy"] == 2 / 3
