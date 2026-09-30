"""
评测报告渲染的测试

报告是给人看的交付物，最容易出的错是「新增指标后旧章节丢了」或
「百分比漂亮但没给条数」。用真实结构的 report 字典锁住渲染输出。
"""

from eval.metrics import (
    summarize_layer1,
    summarize_layer2,
    summary_layer_retrieval,
)
from eval.run_eval import _is_ok, print_summary, render_markdown


def _retrieval_record(**overrides) -> dict:
    """一条命中的检索型样本"""
    base = {
        "id": "q_001",
        "query": "索引那篇",
        "difficulty": "simple",
        "expected_tool": "search_knowledge_tool",
        "tools_called": ["search_knowledge_tool"],
        "ground_truth_title": "数据库索引优化",
        "ground_truth_titles": ["数据库索引优化"],
        "distractor_titles": [],
        "should_refuse": False,
        "sources": [{"title": "数据库索引优化", "source_id": "note:n1"}],
        "answer": "见 [1]",
        "source_count": 1,
    }
    base.update(overrides)
    return base


def _build_report(records: list[dict]) -> dict:
    judgements = []
    return {
        "meta": {
            "golden_set_size": len(records),
            "eval_user_id": "evaluser0000000000000001",
            "init": {"reranker_ready": True},
            "generated_at": "2026-09-29 12:00:00",
            "agent_model": "qwen3.8-flash",
            "agent_thinking": "true",
            "judge_model": "deepseek-v4.1-flash",
            "judge_thinking": "false",
            "purged_note_ids": [],
        },
        "layer1": summarize_layer1(records),
        "layer2_retrieval": summary_layer_retrieval(records),
        "layer2_auto": summarize_layer2(records),
        "layer2_judge": {
            "judged_records": 0,
            "unjudged_records": len(records),
            "total_citations": 1,
            "supported_citations": 1,
            "unsupported_citations": 0,
            "citation_support_rate": 1.0,
        },
        "layer2_judge_full": {
            "judged_records": 0,
            "unjudged_records": len(records),
            "total_citations": 1,
            "supported_citations": 1,
            "unsupported_citations": 0,
            "citation_support_rate": 1.0,
        },
        "records": records,
        "judgements": judgements,
        "judgements_full": [],
    }


def test_render_includes_retrieval_section_with_counts():
    """检索质量章节必须给条数（样本量小，只看百分比会误导）"""
    report = _build_report([_retrieval_record()])
    md = render_markdown(report)
    assert "Layer 2 检索质量" in md
    assert "Recall@5" in md
    assert "1/1" in md          # 条数
    assert "MRR" in md


def test_render_handles_empty_retrieval_pool():
    """全是工具型样本时也要能渲染（不能 KeyError）"""
    tool_record = {
        "id": "q_100",
        "query": "记一下",
        "difficulty": "create_note",
        "expected_tool": "create_note_tool",
        "tools_called": ["create_note_tool"],
        "ground_truth_title": None,
        "ground_truth_titles": [],
        "distractor_titles": [],
        "should_refuse": False,
        "sources": [],
        "answer": "已创建",
        "source_count": 0,
    }
    report = _build_report([tool_record])
    md = render_markdown(report)
    assert "本轮无检索型样本" in md
    # 旧章节不能被挤掉
    assert "Layer 1 工具调用正确性" in md
    assert "Layer 3 引用准确性" in md


def test_render_tolerates_old_report_without_retrieval_key():
    """旧 report.json 没有 layer2_retrieval 字段，重渲染不能崩"""
    report = _build_report([_retrieval_record()])
    del report["layer2_retrieval"]
    md = render_markdown(report)
    assert "本轮无检索型样本" in md


def test_is_ok_flags_retrieval_miss():
    """检索未命中必须算失败案例——否则报告只列工具错、藏住检索问题"""
    miss = _retrieval_record(sources=[{"title": "别的笔记", "source_id": "note:x"}])
    assert _is_ok(miss) is False
    assert miss.get("_retrieval_miss") is True


def test_is_ok_passes_when_retrieved():
    """命中标准来源的样本不算失败"""
    hit = _retrieval_record()
    assert _is_ok(hit) is True
    assert "_retrieval_miss" not in hit


def test_is_ok_ignores_retrieval_for_tool_samples():
    """工具型样本没有标准来源，不该被召回检查误判为失败"""
    tool_record = {
        "id": "q_101",
        "query": "记一下",
        "difficulty": "create_note",
        "expected_tool": "create_note_tool",
        "tools_called": ["create_note_tool"],
        "ground_truth_title": None,
        "ground_truth_titles": [],
        "should_refuse": False,
        "sources": [],
        "answer": "已创建",
    }
    assert _is_ok(tool_record) is True


def test_failed_example_shows_retrieval_miss_reason():
    """失败案例里要写明「检索未命中」，读报告的人才知道为什么失败"""
    miss = _retrieval_record(sources=[{"title": "别的笔记", "source_id": "note:x"}])
    _is_ok(miss)  # 打标
    report = _build_report([miss])
    md = render_markdown(report)
    assert "检索未命中标准来源" in md


def test_print_summary_runs_without_error(capsys):
    """终端摘要要能跑通并打印检索指标"""
    report = _build_report([_retrieval_record()])
    print_summary(report)
    out = capsys.readouterr().out
    assert "Recall@5" in out
    assert "已清理新建笔记" in out


def test_render_shows_both_judge_versions():
    """引用支持率必须并报「一级片段」与「全文」两版

    全文变长后更容易「找到」支持 —— 支持率上升**不全是好事**，
    只报一版会掩盖这个差异（2026-09-29 方案 D8）。
    """
    report = _build_report([_retrieval_record()])
    md = render_markdown(report)
    assert "一级片段版" in md
    assert "全文版" in md


def test_render_tolerates_missing_judge_full_key():
    """旧报告没有 layer2_judge_full 字段，重渲染不能崩（表头仍在、值为 '-'）"""
    report = _build_report([_retrieval_record()])
    del report["layer2_judge_full"]
    md = render_markdown(report)
    assert "全文版" in md


def test_print_summary_shows_both_judge_rates(capsys):
    """终端摘要也要给出两版支持率，避免只看到一版就下结论"""
    report = _build_report([_retrieval_record()])
    print_summary(report)
    out = capsys.readouterr().out
    assert "引用支持率(片段)" in out
    assert "引用支持率(全文)" in out
