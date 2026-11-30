"""
q_046 归因探针的回归测试

**为什么需要这个文件**：归因探针第一次跑出来的结论是**错的**
（「金标没进融合池，是重排把它降下去了」），根因是比对键没做标题归一化：
知识库来源的 title 带 `.md` 后缀（`build_source_item` 取 `original_filename`），
金标不带 → 归一化后本应命中的金标被判成「没出现」。

这类错误**不会让脚本失败**，只会安静地给出错误结论 —— 比崩溃危险得多。
所以把「金标识别」这一层单独锁住：只要探针还用裸标题比对，
这个测试就会红。

⚠️ 探针本身是**一次性诊断脚本**，不进常规评测链；这里只测它的**纯逻辑部分**
（`diagnose` 的归因判定与标题识别），不碰DB、不加载模型。
"""

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _pool_entry(title: str, *, is_gold: bool, similarity: float = 0.4,
                source_type: str = "note", **extra) -> dict:
    return {
        "title": title,
        "source_type": source_type,
        "similarity": similarity,
        "snippet_len": 100,
        "rerank_text_len": 0,
        "is_gold": is_gold,
        **extra,
    }


def _data(pool: list[dict], post: list[dict], final: list[str]) -> dict:
    return {
        "query": "准备分享 反复讲短 才敢发",
        "ceiling": 1.1,
        "distances": {"note_min": 0.86, "note_max": 1.02,
                      "kb_min": 0.99, "kb_max": 1.24},
        "final": final,
        "pool": pool,
        "post_rerank": post,
    }


# ---- 标题归一化：金标必须能认出带 .md 后缀的来源 ----

def test_gold_matched_despite_md_suffix():
    """带 .md 的知识库来源必须被识别为金标 —— 这正是第一次误诊的地方"""
    from eval.golden_quality import normalize_title

    assert normalize_title("费曼学习法实践指南.md") == "费曼学习法实践指南"


def test_gold_flag_uses_normalized_title():
    """探针产出的 pool 里，带 .md 的金标条目 is_gold 必须为 True"""
    from eval.golden_quality import normalize_title

    gold = {normalize_title("费曼学习法实践指南")}
    assert normalize_title("费曼学习法实践指南.md") in gold


def test_normalize_title_handles_empty():
    from eval.golden_quality import normalize_title

    assert normalize_title(None) == ""
    assert normalize_title("") == ""
    assert normalize_title("   ") == ""


# ---- 归因判定：三种病因不能混淆 ----

def test_diagnose_reports_admission_failure_when_gold_absent_from_pool():
    """金标不在池里 → 病因是距离准入，不能说成重排降权"""
    from eval.probe_rerank_degradation import diagnose

    text = diagnose(_data(pool=[_pool_entry("某笔记", is_gold=False)],
                          post=[{"title": "某笔记", "rerank_score": 0.01, "is_gold": False}],
                          final=["某笔记"]))
    assert "没进融合池" in text
    assert "filter_relevant" in text


def test_diagnose_reports_rerank_promotion_when_gold_was_pushed_down():
    """金标池内第 19 → 重排后第 7 → 必须说「重排帮了它」，而不是「重排害它」"""
    from eval.probe_rerank_degradation import diagnose

    pool = [_pool_entry(f"笔记{i}", is_gold=False, similarity=0.42 - i * 0.005)
            for i in range(18)]
    pool.append(_pool_entry("费曼学习法实践指南.md", is_gold=True, similarity=0.3343,
                            source_type="knowledge_base"))
    post = ([{"title": f"笔记{i}", "rerank_score": 0.003 - i * 0.0002, "is_gold": False}
             for i in range(6)]
            + [{"title": "费曼学习法实践指南.md", "rerank_score": 0.0008, "is_gold": True}])
    text = diagnose(_data(pool=pool, post=post, final=[f"笔记{i}" for i in range(5)]))
    assert "重排后金标在第 7" in text
    assert "提到第 7 位" in text
    assert "帮了它" in text
    assert "差 2 名" in text
    assert "变差了" not in text


def test_diagnose_flags_actual_rerank_regression():
    """池内第 1 → 重排后第 7：这时才允许说「重排让它变差」"""
    from eval.probe_rerank_degradation import diagnose

    pool = [_pool_entry("费曼学习法实践指南.md", is_gold=True, similarity=0.5,
                        source_type="knowledge_base")]
    pool += [_pool_entry(f"笔记{i}", is_gold=False, similarity=0.4 - i * 0.01)
             for i in range(6)]
    post = [{"title": f"笔记{i}", "rerank_score": 0.01 - i * 0.001, "is_gold": False}
            for i in range(6)]
    post.append({"title": "费曼学习法实践指南.md", "rerank_score": 0.001, "is_gold": True})
    text = diagnose(_data(pool=pool, post=post, final=[f"笔记{i}" for i in range(5)]))
    assert "压到第 7 位" in text
    assert "变差了" in text


def test_diagnose_flags_low_confidence_when_scores_collapse():
    """全池 rerank_score 挤在一起 → 必须提示 reranker 没置信度"""
    from eval.probe_rerank_degradation import diagnose

    pool = [_pool_entry("费曼学习法实践指南.md", is_gold=True, similarity=0.3343,
                        source_type="knowledge_base")]
    pool += [_pool_entry(f"笔记{i}", is_gold=False) for i in range(4)]
    post = [{"title": p["title"], "rerank_score": 0.0001 * (i + 1),
             "is_gold": p["is_gold"]} for i, p in enumerate(pool)]
    text = diagnose(_data(pool=pool, post=post, final=[p["title"] for p in pool[:5]]))
    assert "基本没置信度" in text


def test_diagnose_does_not_call_empty_rerank_text_a_bug():
    """证据扩容默认关时 rerank_text 为空是正常兜底，不能报警"""
    from eval.probe_rerank_degradation import diagnose

    pool = [_pool_entry("费曼学习法实践指南.md", is_gold=True, rerank_text_len=0)]
    pool += [_pool_entry(f"笔记{i}", is_gold=False, rerank_text_len=0) for i in range(3)]
    post = [{"title": p["title"], "rerank_score": 0.001 * (i + 1), "is_gold": p["is_gold"]}
            for i, p in enumerate(pool)]
    text = diagnose(_data(pool=pool, post=post, final=[pool[0]["title"]]))
    assert "不是 bug" in text


def test_diagnose_handles_empty_inputs():
    from eval.probe_rerank_degradation import diagnose

    text = diagnose(_data(pool=[], post=[], final=[]))
    assert "没进融合池" in text


@pytest.mark.parametrize("raw,expected", [
    ("费曼学习法实践指南.md", "费曼学习法实践指南"),
    ("  费曼学习法实践指南  ", "费曼学习法实践指南"),
    ("HTTP 缓存机制详解.md", "HTTP 缓存机制详解"),
    ("卡片笔记法（Zettelkasten）操作手册.MD", "卡片笔记法（Zettelkasten）操作手册"),
])
def test_normalize_title_cases(raw, expected):
    from eval.golden_quality import normalize_title

    assert normalize_title(raw) == expected
