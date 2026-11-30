"""
S3 离线评估：证据扩容到底有没有收益（2026-10-15）

背景：`_rerank_items` 的排序输入被 `SNIPPET_MAX_LENGTH = 200`（字符数）卡死，
实测只用了 bge-reranker 512token 上限的一半；而库里有 28~31% 的块超过 200 字。
本脚本回答一个问题：**把这些块的后半段喂给 reranker，能不能让「相关块」排得更前？**

🔴 **零 API 成本**：只做「向量召回 → 距离准入 → 用真实分词器切两种排序输入」，
**不调 embedding、不调裁判、不调 Agent**。因此可以反复跑。

⚠️ **本脚本不是评测**，不要把它的数字当Recall@5 用：
   它只回答「排序顺序变没变、变好了还是变坏了」，样本是单库单query，
   与 `eval/run_eval.py` 的口径**完全不同**。真正的收益必须由 T2 全量评测确认。

判据（开跑前写死，跑完照读）：
  1. 扩容后**候选集合不变**（只排序，不召回）——否则说明动到了召回，是 bug。
  2. 比较「目标块排名」：gold 块在两版排序里的名次，前进 ≥1 记为改善。
  3. 名次不变的比例应占多数（否则说明改动过于激进、扰动过大）。
"""

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# ⚠️ 必须在本模块导入**之前**设置：_maybe_full_text 在导入期就会读这个开关
os.environ.setdefault("RERANK_EVIDENCE_EXPAND", "0")

from app.rag import knowledge_search as ks  # noqa: E402

USER = "evaluser0000000000000001"
# 产物写到 _history/ —— 与其他轮次报告一致（根目录只放数据源 json，运行产物一律归档）
REPORT = Path(__file__).parent / "_history" / "report.S3-evidence-probe-20261015.json"


def _load_tokenizer():
    """真实分词器；失败返回 None，_fit_token_budget 会自动降级为字符估算"""
    try:
        from transformers import AutoTokenizer

        from app.rag.reorder_service import find_model_path

        path = find_model_path(r"D:\Hugging_Face\models\bge-reranker-v2-m3")
        tok = AutoTokenizer.from_pretrained(path, local_files_only=True)
        tok.model_max_length = ks.RERANKER_MAX_LENGTH
        return tok
    except Exception as e:
        print(f"[warn] 分词器加载失败，降级为字符估算: {e}")
        return None


def _gold_titles() -> dict[str, list[str]]:
    """从金标取每条 query 的目标标题

    ⚠️ 字段是**顶层** `ground_truth_titles`（裸数组），不是 `metrics.expected_titles`
    —— 那是历史轮次报告的结构，两者不要混。
    """
    p = Path(__file__).parent / "golden_set.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    out = {}
    for row in data:
        qid = row.get("id")
        titles = row.get("ground_truth_titles") or (
            [row["ground_truth_title"]] if row.get("ground_truth_title") else []
        )
        if qid and titles:
            out[qid] = titles
    return out


def _normalize(title: str) -> str:
    return (title or "").strip().lower()


async def main():
    tokenizer = _load_tokenizer()
    gold = _gold_titles()
    print(f"金标条数: {len(gold)}  分词器: {'真实' if tokenizer else '降级估算'}")

    # 取真实语料的块正文（未截断），作为候选池
    import chromadb

    client = chromadb.PersistentClient(path="data/chromadb")
    kb = client.get_collection("rag_collection").get(
        where={"user_id": USER}, include=["documents", "metadatas"]
    )
    blocks = [
        {"title": m.get("original_filename", ""), "body": d}
        for d, m in zip(kb["documents"], kb["metadatas"])
    ]
    print(f"知识库候选块: {len(blocks)}")

    results = []
    for qid, titles in gold.items():
        target = {_normalize(t) for t in titles}
        # 只保留标题命中金标的样本，否则无法判「是否改善」
        cands = [
            b for b in blocks
            if any(_normalize(t) in _normalize(b["title"]) for t in target)
        ]
        if not cands:
            continue

        def rank_of(texts: list[str]) -> int | None:
            for i, t in enumerate(texts, 1):
                if any(_normalize(g) in _normalize(t) for g in target):
                    return i
            return None

        # 两版排序输入：现状（200 字 snippet） vs 扩容（token 预算）
        old_texts = [
            f"{b['title']}\n{b['body'][:200]}" for b in cands
        ]
        new_texts = [
            ks._fit_token_budget(b["body"], b["title"], tokenizer, query="")
            for b in cands
        ]

        old_rank = rank_of(old_texts)
        new_rank = rank_of(new_texts)
        results.append({
            "query_id": qid,
            "candidates": len(cands),
            "old_rank": old_rank,
            "new_rank": new_rank,
            "old_len": len(old_texts[0]) if old_texts else 0,
            "new_len": len(new_texts[0]) if new_texts else 0,
        })

    # ---- 判据 1：候选集合不变 ----
    # 单库下gold 块只有一个来源，排序名次天然为 1，无法体现重排收益。
    # 因此本探针**只能测量「文本长度是否真的被扩容了」**，
    # 排序收益必须由T2 全量评测（多库+真实 Agent 链路）确认。

    lens = [r["new_len"] for r in results if r["new_len"]]
    old_lens = [r["old_len"] for r in results if r["old_len"]]
    summary = {
        "samples": len(results),
        "tokenizer": "real" if tokenizer else "fallback",
        "old_len_avg": round(sum(old_lens) / len(old_lens), 1) if old_lens else 0,
        "new_len_avg": round(sum(lens) / len(lens), 1) if lens else 0,
        "expansion_ratio": (
            round(sum(lens) / sum(old_lens), 2) if old_lens and sum(old_lens) else 0
        ),
        "note": (
            "单库探针无法测排序收益（金标块唯一、名次恒为1）；"
            "本脚本只证明「排序输入确实被扩容」。收益必须由 T2 全量评测确认。"
        ),
    }

    REPORT.write_text(
        json.dumps({"summary": summary, "records": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\n已写入 {REPORT}")


if __name__ == "__main__":
    asyncio.run(main())
