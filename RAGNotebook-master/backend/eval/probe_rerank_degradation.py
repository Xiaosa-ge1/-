"""
重排劣化探针：把「融合候选池」和「重排打分」全量导出（一次性诊断）

**要回答的问题**：q_046 的金标《费曼学习法实践指南》在知识库向量侧排第 1 位
（距离 0.9986），为什么经过 merge_sources + rerank 后从 top5 里消失？

上一版 probe_retrieval_trace.py 只看了「每层进出」，看不到**中间态**——
候选池里到底有哪些条目、它们的距离各是多少、reranker 给它们打了多少分。
本脚本把这三样一次导出，才能区分三种完全不同的病因：

  ① **准入就没进来**：金标距离 > 1.1 被filter_relevant 砍掉 → 融合池里根本没有它
     （此时 reranker 是无辜的，病在向量侧距离过远）
  ② **准入进来了但排在 top5 之外**：融合池里有一堆笔记的距离明显更小
     → 病在 embedding（知识库侧距离整体偏大 / 跨空间不同量纲）
  ③ **进池且距离占优，仍被重排挤掉**：病在 reranker 或 rerank 文本构造

⚠️ **一次性诊断脚本**，只读，不改任何数据。输出写到 `eval/_history/`。

用法：
    python -m eval.probe_rerank_degradation --case q_046
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
BACKEND_DIR = EVAL_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

REPORT_JSON = EVAL_DIR / "report.json"
GOLDEN_JSON = EVAL_DIR / "golden_set.json"
OUT_DIR = EVAL_DIR / "_history"

EVAL_USER_ID = "evaluser0000000000000001"


def _load_case(case_id: str) -> tuple[dict, dict]:
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    golden = {g["id"]: g for g in json.loads(GOLDEN_JSON.read_text(encoding="utf-8"))}
    record = next((r for r in report["records"] if r.get("id") == case_id), None)
    if not record:
        raise SystemExit(f"report.json 里没有 {case_id}")
    return record, golden.get(case_id, {})


async def probe(case_id: str, record: dict, golden: dict) -> dict:
    """拦截 merge_sources 与 _rerank_items 的输入输出，还原完整中间态"""
    from app.rag import knowledge_search as ks
    from app.rag.source_formatter import RELEVANCE_DISTANCE_CEILING
    from eval.bootstrap import ensure_initialized
    from eval.golden_quality import normalize_title

    await ensure_initialized(need_reranker=True)

    # ⚠️ 必须归一化标题：知识库来源的 title 带 `.md` 后缀（build_source_item 取的是
    # original_filename），而金标没有。不归一化会把「在池里」误判成「没进池」——
    # 我就是这么误诊过一次（见该函数 normalize_title 的 docstring）。
    gold_titles = {normalize_title(golden.get("ground_truth_title"))}
    gold_titles.update(normalize_title(t) for t in (golden.get("ground_truth_titles") or []))
    gold_titles.discard("")

    def is_gold(title: str) -> bool:
        return normalize_title(title or "") in gold_titles

    query = next(
        (a.get("query") for a in (record.get("search_attempts") or []) if a.get("query")),
        record.get("query") or "",
    )

    captured: dict = {}

    # ---- 拦截点1：merge_sources 的输入（两源原始 + 各自过阈值后的结果） ----
    real_merge = ks.merge_sources

    def spy_merge(note_items, kb_items):
        captured["note_raw"] = [
            {"title": it.get("title"), "distance": it.get("score")} for it in note_items
        ]
        captured["kb_raw"] = [
            {"title": it.get("title"), "distance": it.get("score")} for it in kb_items
        ]
        merged = real_merge(note_items, kb_items)
        captured["pool"] = [
            {
                "title": it.get("title"),
                "source_type": it.get("source_type"),
                "distance": it.get("distance"),
                "similarity": round(float(it.get("score") or 0), 4),
                "snippet_len": len(it.get("snippet") or ""),
                "rerank_text_len": len(it.get("rerank_text") or ""),
                "is_gold": is_gold(it.get("title")),
            }
            for it in merged
        ]
        return merged

    ks.merge_sources = spy_merge

    # ---- 拦截点 2：_rerank_items 的输出（带 rerank_score） ----
    real_rerank = ks._rerank_items

    async def spy_rerank(q, items):
        captured["pre_rerank_order"] = [
            {"title": it.get("title"), "similarity": round(float(it.get("score") or 0), 4),
             "is_gold": is_gold(it.get("title"))}
            for it in items
        ]
        out = await real_rerank(q, items)
        captured["post_rerank"] = [
            {"title": it.get("title"), "rerank_score": it.get("rerank_score"),
             "is_gold": is_gold(it.get("title"))}
            for it in out
        ]
        return out

    ks._rerank_items = spy_rerank
    try:
        final = await ks.search_unified(user_id=EVAL_USER_ID, query=query, top_k=5)
    finally:
        ks.merge_sources = real_merge
        ks._rerank_items = real_rerank

    return {
        "case": case_id,
        "query": query,
        "gold_titles": sorted(gold_titles),
        "ceiling": RELEVANCE_DISTANCE_CEILING,
        "distances": {
            "note_min": min((x["distance"] for x in captured.get("note_raw", [])
                             if x["distance"] is not None), default=None),
            "note_max": max((x["distance"] for x in captured.get("note_raw", [])
                             if x["distance"] is not None), default=None),
            "kb_min": min((x["distance"] for x in captured.get("kb_raw", [])
                           if x["distance"] is not None), default=None),
            "kb_max": max((x["distance"] for x in captured.get("kb_raw", [])
                           if x["distance"] is not None), default=None),
        },
        "final": [it.get("title") for it in final],
        **captured,
    }


def diagnose(data: dict) -> str:
    """按「金标在池内/不在池内」二分，给出病因"""
    pool = data.get("pool", [])
    gold_pool = [p for p in pool if p["is_gold"]]
    post = data.get("post_rerank", [])
    gold_post = next((p for p in post if p["is_gold"]), None)

    lines = ["", "=" * 64, "归因", "=" * 64]
    lines.append(f"query: {data['query']!r}")
    d = data["distances"]
    lines.append(
        f"距离量纲对比：笔记 {d['note_min']}~{d['note_max']} / "
        f"知识库 {d['kb_min']}~{d['kb_max']}（阈值 {data['ceiling']}）"
    )
    lines.append(f"融合池 {len(pool)} 条，重排后 {len(post)} 条，最终 {len(data['final'])} 条")

    if not gold_pool:
        lines.append("\n🔴 金标**没进融合池** —— 卡在距离准入（filter_relevant）")
        lines.append("   病根在向量侧：embedding 把金标算得离 query 太远，重排是无辜的")
    else:
        gp = gold_pool[0]
        rank = pool.index(gp) + 1
        lines.append(
            f"\n金标在融合池第 {rank}/{len(pool)} 位"
            f"（相似度 {gp['similarity']}，snippet {gp['snippet_len']} 字，"
            f"rerank_text {gp['rerank_text_len']} 字）"
        )
        if gold_post is None:
            lines.append("   🔴 但重排后不见了 → 病根在 reranker 或 rerank 文本构造")
        else:
            post_rank = post.index(gold_post) + 1
            lines.append(
                f"   重排后金标在第 {post_rank}/{len(post)} 位"
                f"（rerank_score {gold_post['rerank_score']}）"
            )
            top = post[0]
            lines.append(
                f"   榜首《{top['title']}》rerank_score {top['rerank_score']}"
            )
            if post_rank <= len(data["final"]):
                lines.append("   → 金标本该进 top5，与报告不符，需复查比对键")
            else:
                gap = post_rank - len(data["final"])
                #⚠️ 必须比「池内原位」与「重排后位置」，不能只看绝对名次：
                # 19 → 7 是**提升**，说成「重排让它变差」就是把结论说反了
                # （我第一次就是这么误诊的）。
                delta = rank - post_rank
                trend = (
                    f"重排把它从第 {rank} 位提到第 {post_rank} 位（**帮了它**）"
                    if delta > 0
                    else f"重排把它从第 {rank} 位压到第 {post_rank} 位（**变差了**）"
                    if delta < 0
                    else f"重排后仍在第 {rank} 位（**没动**）"
                )
                lines.append(
                    f"   → 落在 top{len(data['final'])} 之外，**差 {gap} 名**；"
                    f"{trend} —— 所以卡点是「重排也救不回来」，"
                    f"根因在重排之前的距离排序"
                )
            if gp["rerank_text_len"] == 0:
                lines.append(
                    "   ℹ️ 金标无 rerank_text：`RERANK_EVIDENCE_EXPAND` 默认关，"
                    "走「标题+snippet」兜底（不是 bug）"
                )
            # rerank_score 是 logits，量纲随 query 浮动；全池都贴近 0 说明
            # 「bge-reranker-v2-m3 对这个 query 几乎没有置信度」，与排序结果无关
            lo = min(p["rerank_score"] for p in post if p["rerank_score"] is not None)
            hi = max(p["rerank_score"] for p in post if p["rerank_score"] is not None)
            if hi - lo < 0.02:
                lines.append(
                    f"   ⚠️ 全池 rerank_score 挤在 {lo:.4f}~{hi:.4f}"
                    f"（极差 {hi - lo:.4f}）—— reranker 对这个 query 基本没置信度，"
                    f"此时排序结果接近噪声"
                )
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="重排劣化探针")
    ap.add_argument("--case", default="q_046", help="样本 id")
    args = ap.parse_args()

    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env")

    record, golden = _load_case(args.case)
    data = asyncio.run(probe(args.case, record, golden))

    OUT_DIR.mkdir(exist_ok=True)
    out = OUT_DIR / f"rerank_degradation-{args.case}.json"
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(diagnose(data))
    print(f"\n→ {out}")


if __name__ == "__main__":
    main()
