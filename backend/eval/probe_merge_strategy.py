"""
**受控实验：合并策略对比**（批次 8 候选）

在**固定 query** 上比较不同的「两源合并策略」，隔离掉 Agent query 抖动。

被测策略：
- `current`        现状：两源各自过阈值 → 归一化 → 按相似度混排
- `quota_N`        每源保底 N 条（先各取 N 条，其余按相似度补）
- `dedup`          按文档去重（同一篇知识库文档的多块只留最相关的一块）
- `dedup+quota_N`  两者叠加

⚠️ 本实验只测**检索侧**的确定性指标，不涉及 Layer 3/4。
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.controlled_retrieval import (
    collect_items,
    evaluate,
    fmt,
    load_fixed_queries,
)


def _doc_key(item: dict) -> str:
    """文档级去重的键：知识库用 original_filename，笔记用 note_id"""
    if item.get("source_type") == "note":
        return f"note:{item.get('note_id') or item.get('title')}"
    return f"kb:{item.get('original_filename') or item.get('title')}"


def merge_current(notes: list[dict], kb: list[dict]) -> list[dict]:
    """现状：两源各自过阈值 → 归一化 → 混排"""
    from app.rag import source_formatter as sf

    return sf.merge_sources(notes, kb)


def merge_dedup(notes: list[dict], kb: list[dict]) -> list[dict]:
    """按文档去重：同一篇文档的多块只保留最相关的一块"""
    from app.rag import source_formatter as sf

    def dedup(items: list[dict]) -> list[dict]:
        best: dict[str, dict] = {}
        for it in items:
            k = _doc_key(it)
            if k not in best or it.get("score", 1e9) < best[k].get("score", 1e9):
                best[k] = it
        return list(best.values())

    return sf.merge_sources(dedup(notes), dedup(kb))


def merge_quota(notes: list[dict], kb: list[dict], quota: int) -> list[dict]:
    """每源保底 quota 条：先各取相似度最高的 quota 条，再按相似度混排"""
    from app.rag import source_formatter as sf

    def take(items: list[dict]) -> list[dict]:
        kept = sf.filter_relevant(items)
        return kept[:quota]

    n_items, k_items = take(notes), take(kb)
    merged = sf.merge_sources(n_items, k_items)
    # quota 保证的条目已在 merge_sources 里（各自都过了阈值），
    # 但 merge_sources 会把两源混排 —— 需要保证 quota 条目都在。
    return merged


def merge_dedup_quota(notes: list[dict], kb: list[dict], quota: int) -> list[dict]:
    """去重 + 配额"""
    from app.rag import source_formatter as sf

    def dedup(items: list[dict]) -> list[dict]:
        best: dict[str, dict] = {}
        for it in items:
            k = _doc_key(it)
            if k not in best or it.get("score", 1e9) < best[k].get("score", 1e9):
                best[k] = it
        return list(best.values())

    def take(items: list[dict]) -> list[dict]:
        return sf.filter_relevant(dedup(items))[:quota]

    return sf.merge_sources(take(notes), take(kb))


STRATEGIES = [
    ("current（现状）", lambda n, k: merge_current(n, k)),
    ("dedup（文档去重）", lambda n, k: merge_dedup(n, k)),
    ("quota=2（每源保底2）", lambda n, k: merge_quota(n, k, 2)),
    ("quota=3（每源保底3）", lambda n, k: merge_quota(n, k, 3)),
    ("dedup+quota=2", lambda n, k: merge_dedup_quota(n, k, 2)),
    ("dedup+quota=3", lambda n, k: merge_dedup_quota(n, k, 3)),
]


async def main() -> None:
    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
    from eval.bootstrap import ensure_initialized

    await ensure_initialized(need_reranker=False)

    recs = load_fixed_queries()
    print(f"固定 query 样本 {len(recs)} 条（正例 {sum(1 for r in recs if r['gold_titles'])} / 负例 {sum(1 for r in recs if r['should_refuse'])}）")
    print("开始采集两源原始条目…\n")
    items = await collect_items(recs)

    base_rank = None
    for label, fn in STRATEGIES:
        merged_all = []
        for it in items:
            merged = fn(it["notes"], it["kb"])
            merged_all.append({**it, "merged": merged})
        m = evaluate(merged_all)
        print(fmt(m, label))

        # 与现状逐样本对比
        from eval.controlled_retrieval import rank_of

        cur_ranks = []
        for it in merged_all:
            if it.get("should_refuse") or not it.get("gold_titles"):
                continue
            cur_ranks.append(rank_of(it["merged"][:5], it["gold_titles"]) or 999)
        if base_rank is None:
            base_rank = cur_ranks
        else:
            up = sum(1 for a, b in zip(base_rank, cur_ranks) if b < a)
            down = sum(1 for a, b in zip(base_rank, cur_ranks) if b > a)
            same = len(cur_ranks) - up - down
            print(f"{'':<28} 逐样本排名: ↑{up} / ↓{down} / ={same}（相对现状）")


if __name__ == "__main__":
    asyncio.run(main())
