"""检索层基线（不跑 LLM、不调裁判）

**为什么单独一个脚本**：`run_eval` 跑全量 Agent 要 40–60 分钟，而且把
「工具选择 / 检索 / 生成 / 裁判判定」四类噪声混在一份报告里。改阈值、改席位、
改重排、改切分之后没法快速验证 —— 跑一次一小时，还不知道变化是检索带来的
还是模型随机性。

这里只调 `search_unified`，把「向量召回 → 距离阈值 → 单文档席位 → 重排 → 截断」
这一段单独测出来。66 条，2–3 分钟。

🔴 **必须关缓存**：`search_unified` 有字面缓存（5 分钟）和语义缓存（余弦 0.92），
不关的话第二条相似 query 会直接返回第一条的结果 —— 测的就不是检索而是缓存了。
本脚本强制 `SEARCH_CACHE_TTL=0`。

用法：
    python -m eval.run_retrieval              # 全量 66 条
    python -m eval.run_retrieval --limit 5    # 冒烟
    python -m eval.run_retrieval --no-rerank  # 关重排做对照

🔴 账号来自 `eval.corpus_spec.EVAL_USER_ID`，可用环境变量切换（灌库与评测必须同账号）：
    EVAL_USER_ID=evaluser0000000000000002 python -m eval.run_retrieval
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from datetime import datetime
from pathlib import Path

# 🔴 必须在任何重 import 之前采集内存基线（同 run_eval.py 的理由）：
# 后面 `search_unified` 会连带拉入 torch 的一千多个子模块（约 0.8GB），
# 等 precheck 时才读数，拿到的是「扣掉自己开销后」的余额 ⇒ 够用的机器被误判。
from eval.precheck import read_memory  # noqa: E402

_BASELINE_MEMORY = read_memory()

from eval.corpus_spec import EVAL_USER_ID  # noqa: E402 —— 与 seed_corpus / run_eval 共用同一账号来源

GOLDEN_PATH = Path(__file__).parent / "golden_set.json"
CORPUS_PATH = Path(__file__).parent / "corpus.json"
OUTPUT_PATH = Path(__file__).parent / "retrieval_baseline.json"


def _rank_histogram(ranks: list[int | None]) -> dict:
    """首命中排名分布 —— 区分「排序差」和「没召回」"""
    buckets = {"第1位": 0, "第2-3位": 0, "第4-5位": 0, "第6位以后": 0, "未召回": 0}
    for rank in ranks:
        if rank is None:
            buckets["未召回"] += 1
        elif rank <= 1:
            buckets["第1位"] += 1
        elif rank <= 3:
            buckets["第2-3位"] += 1
        elif rank <= 5:
            buckets["第4-5位"] += 1
        else:
            buckets["第6位以后"] += 1
    return buckets


def _doc_coverage(rows: list[dict]) -> float:
    """前 k 条**平均覆盖多少篇不同文档**（2026-11-29 加）。

    这是「同篇多块占位」的直接观测量：去掉单篇限席后它从 4.70 掉到 3.39
    （Recall@5 同步骤降 9 个点），重排后按文档收敛才回到 5.00。
    召回率只看「有没有」，这个看「名额分给了几篇」，两者要一起读。
    """
    counts = []
    for row in rows:
        titles = {t for t in (row.get("got_titles") or []) if t}
        if titles:
            counts.append(len(titles))
    return round(sum(counts) / len(counts), 2) if counts else 0.0


def _summarize(rows: list[dict], top_k: int) -> dict:
    total = len(rows)
    if not total:
        return {"total": 0}
    ranks = [row["rank"] for row in rows]
    recall_hits = sum(1 for r in ranks if r is not None and r <= top_k)
    any_hits = sum(1 for r in ranks if r is not None)
    p1_hits = sum(1 for r in ranks if r == 1)
    mrr = sum(1.0 / r for r in ranks if r) / total
    return {
        "total": total,
        "recall_at_k": recall_hits / total,
        "recall_hits": recall_hits,
        "recall_any": any_hits / total,
        "recall_any_hits": any_hits,
        "precision_at_1": p1_hits / total,
        "precision_at_1_hits": p1_hits,
        "mrr": mrr,
        "rank_histogram": _rank_histogram(ranks),
        "avg_latency": sum(row["elapsed"] for row in rows) / total,
        "doc_coverage": _doc_coverage(rows),
    }


async def main(
    limit: int | None,
    top_k: int,
    use_rerank: bool,
    out_path: Path = OUTPUT_PATH,
) -> int:
    # 🔴 关缓存必须在调用检索之前 —— 这两个开关都是运行时读 env
    os.environ["SEARCH_CACHE_TTL"] = "0"
    if not use_rerank:
        os.environ["RERANK_ENABLED"] = "0"

    from app.rag.knowledge_search import search_unified
    from app.utils.config import chroma_config
    from eval.bootstrap import ensure_initialized, preflight_search
    from eval.metrics import expected_titles, first_relevant_rank, normalize_title
    from eval.precheck import run_precheck

    # 3.5GB 的内存阈值是按「加载 2.27GB 本地重排模型」标定的 —— 不加载就别拿它拦。
    # 🔴 判据必须是「本地模型会不会被加载」，而不是「开不开重排」：
    # RERANK_PROVIDER=api 走远程打分、=off 直接不排，两者都不吃这 2.27GB。
    # 2026-11-29 实测被误拦：provider=api、可用 2.34GB，检查要求 3.5GB。
    rerank_provider = os.getenv("RERANK_PROVIDER", "local").strip().lower()
    rerank_local = use_rerank and rerank_provider == "local"
    print(
        f"重排后端：{rerank_provider}"
        f"（{'本地模型，检查内存' if rerank_local else '不加载本地模型，跳过内存检查'}）"
    )
    precheck = run_precheck(
        skip_judge=True,
        skip_memory=not rerank_local,
        baseline_mem=_BASELINE_MEMORY,
    )
    if not precheck["ok"]:
        print(f"前置检查未通过：{precheck['failed']} → 拒绝启动")
        return 2

    info = await ensure_initialized(need_reranker=use_rerank)
    print(f"初始化完成 {info}")

    preflight = await preflight_search(EVAL_USER_ID)
    print(f"检索链路预检：{preflight}")

    records = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    pool = [r for r in records if expected_titles(r)]
    if limit:
        pool = pool[:limit]
    print(f"待测 {len(pool)} 条（top_k={top_k}，rerank={'on' if use_rerank else 'off'}，缓存关闭）\n")

    corpus = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    kb_titles = {normalize_title(d["title"]) for d in corpus["kb_docs"]}

    rows: list[dict] = []
    for index, record in enumerate(pool, start=1):
        started = time.time()
        error = None
        try:
            items = await search_unified(EVAL_USER_ID, record["query"], top_k)
        except Exception as exc:  # noqa: BLE001 —— 单条失败不该中断整轮
            items, error = [], repr(exc)
        elapsed = time.time() - started

        # 复用 metrics 的口径：构造一条与全量评测同结构的记录，避免自己发明算法
        probe = {
            **record,
            "sources": [{"title": item.get("title") or ""} for item in items],
            "error": error,
        }
        rank = None if error else first_relevant_rank(probe)
        expected = expected_titles(record)

        source_kind = "note"
        if expected and all(normalize_title(t) in kb_titles for t in expected):
            source_kind = "knowledge_base"

        rows.append({
            "id": record["id"],
            "query": record["query"],
            "difficulty": record.get("difficulty"),
            "source": source_kind,
            "expected": expected,
            "got_titles": [item.get("title") for item in items],
            "got_scores": [round(float(item.get("score") or 0), 4) for item in items],
            "rank": rank,
            "hit": rank is not None and rank <= top_k,
            "elapsed": round(elapsed, 2),
            "error": error,
        })

        flag = "OK " if rows[-1]["hit"] else ("-- " if rank is None else f"#{rank}")
        print(f"[{index:>2}/{len(pool)}] {flag} {record['id']} {record['query'][:34]}")

    summary = _summarize(rows, top_k)
    by_source = {
        kind: _summarize([r for r in rows if r["source"] == kind], top_k)
        for kind in ("note", "knowledge_base")
    }
    misses = [
        {"id": r["id"], "query": r["query"], "expected": r["expected"], "got": r["got_titles"][:5]}
        for r in rows
        if not r["hit"]
    ]

    payload = {
        "meta": {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "eval_user_id": EVAL_USER_ID,
            "top_k": top_k,
            "total": len(rows),
            "rerank": use_rerank,
            "cache": "off",
            "agent_model": os.getenv("CHAT_MODEL"),
            "embed_model": os.getenv("ALIYUN_EMBED_MODEL_NAME"),
            "chunk_config": {
                "kb": {k: chroma_config.get(k) for k in (
                    "chunk_size", "chunk_overlap", "semantic_merge_threshold", "max_chunk_size"
                )},
            },
            "errors": sum(1 for r in rows if r["error"]),
            # 对照实验用：同一轮代码 + 不同开关，靠这两个字段区分结果文件
            "rerank_source_tag": os.getenv("RERANK_SOURCE_TAG", "1").strip().lower(),
        },
        "summary": summary,
        "by_source": by_source,
        "misses": misses,
        "records": rows,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 56)
    print(f"Recall@{top_k:<2}      {summary['recall_at_k']:.1%}  ({summary['recall_hits']}/{summary['total']})")
    print(f"Recall@any    {summary['recall_any']:.1%}  ({summary['recall_any_hits']}/{summary['total']})")
    print(f"Precision@1   {summary['precision_at_1']:.1%}")
    print(f"MRR           {summary['mrr']:.3f}")
    print(f"平均耗时      {summary['avg_latency']:.2f}s")
    print(f"排名分布      {summary['rank_histogram']}")
    print(f"文档覆盖      {summary['doc_coverage']:.2f} 篇/条（低于 top_k 说明同篇在占位）")
    print(f"分源          note {by_source['note']['recall_at_k']:.1%} / "
          f"kb {by_source['knowledge_base']['recall_at_k']:.1%}")
    print(f"未命中        {len(misses)} 条 → 明细见 {out_path.name}")
    print("=" * 56)
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="检索层基线（不跑 LLM）")
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 条（冒烟）")
    parser.add_argument("--top-k", type=int, default=5, help="返回条数，默认 5")
    parser.add_argument("--no-rerank", action="store_true", help="关重排做对照")
    parser.add_argument(
        "--out",
        type=Path,
        default=OUTPUT_PATH,
        help="结果写入路径，默认 retrieval_baseline.json（对照实验请另指文件）",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    raise SystemExit(
        asyncio.run(main(args.limit, args.top_k, not args.no_rerank, args.out))
    )
