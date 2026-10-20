"""
单条漏召回的链路归因探针（一次性诊断，不属于常规评测流程）

**要回答的问题**：q_046「上次为准备分享，我把一个东西反复讲短才敢发」
的金标《费曼学习法实践指南》里明明白白写着「模拟教学：假设向非专业听众解释」
和「简化重构：用更短更清晰的语言重写」，Agent 却答「你的资料里没有记录这个事件」。

这是 2026-10-20 全量评测中**唯一确认的金标无误、模型真漏召回**的样本
（其余 18 条经裁判判定为 ambiguous/wrong，属标注问题）。要定位它到底卡在哪一层：
向量召回？距离准入？BM25？重排？还是压根没进候选池？

逐层打一遍，比读代码推测可靠 —— 检索链路上「看起来该命中却没进结果」的原因
通常有四五个，不实测根本猜不到是哪个。

⚠️ **一次性诊断脚本**，不进常规评测链。只读，不改任何数据。
输出写到 `eval/_history/`，避免覆盖正式报告。

用法：
    python -m eval.probe_retrieval_trace --case q_046
    python -m eval.probe_retrieval_trace --case q_046 --layers
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
BACKEND_DIR = EVAL_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

REPORT_JSON = EVAL_DIR / "report.json"
GOLDEN_JSON = EVAL_DIR / "golden_set.json"
OUT_DIR = EVAL_DIR / "_history"

# 评测用的隔离用户，与真实数据互不可见
EVAL_USER_ID = "evaluser0000000000000001"


def _load_case(case_id: str) -> tuple[dict, dict]:
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    golden = {g["id"]: g for g in json.loads(GOLDEN_JSON.read_text(encoding="utf-8"))}
    record = next((r for r in report["records"] if r.get("id") == case_id), None)
    if not record:
        raise SystemExit(f"report.json 里没有 {case_id}")
    return record, golden.get(case_id, {})


def _sync_config() -> None:
    """加载 .env 并初始化向量库/模型（与 eval.run_eval 同口径）"""
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env")


async def probe_layers(record: dict, golden: dict, deep: bool) -> dict:
    """
    逐层打：向量召回 → 距离准入 → BM25 → 重排后 top5。
    每层都记录金标文档**是否出现**及其排名/距离 —— 这是判断卡点的唯一依据。
    """
    from app.core.background_init import init_manager
    from app.rag import knowledge_search as ks
    from app.rag.vector_store import VectorStoreService
    from eval.bootstrap import ensure_initialized

    # 与 run_eval 同口径初始化（含重排器，否则复现不出线上链路）
    await ensure_initialized(need_reranker=True)

    gold_titles = set()
    if golden.get("ground_truth_title"):
        gold_titles.add(golden["ground_truth_title"])
    gold_titles.update(golden.get("ground_truth_titles") or [])

    queries = [a.get("query") for a in (record.get("search_attempts") or []) if a.get("query")]
    if not queries:
        queries = [record.get("query") or ""]

    result = {"case": record["id"], "gold_titles": sorted(gold_titles), "queries": []}

    # 知识库侧走 VectorStoreService（filter 只有 user_id，与 knowledge_search 一致）
    vector_store = VectorStoreService()

    for q in queries:
        entry = {"query": q, "layers": {}}

        # ---- 层1：知识库侧纯向量召回（未截断，看金标在不在原始候选里）----
        try:
            recall_k = ks._recall_k(ks_top_k())
            raw = await asyncio.to_thread(
                vector_store.vectors_store.similarity_search_with_score,
                q,
                k=recall_k,
                filter={"user_id": EVAL_USER_ID},
            )
            ranked = []
            for doc, score in raw:
                md = doc.metadata or {}
                title = md.get("original_filename") or md.get("title") or ""
                title = title[:-3] if title.lower().endswith(".md") else title
                ranked.append({"title": title, "score": round(float(score), 4),
                               "chunk_id": md.get("chunk_id", "")})
            entry["layers"]["kb_vector"] = {
                "recall_k": recall_k,
                "returned": len(ranked),
                "gold_present": any(t in gold_titles for t in (x["title"] for x in ranked)),
                "gold_rank": next(
                    (i for i, x in enumerate(ranked, 1) if x["title"] in gold_titles), None
                ),
                "gold_score": next(
                    (x["score"] for x in ranked if x["title"] in gold_titles), None
                ),
                "top5": [x["title"] for x in ranked[:5]],
                "all": ranked if deep else None,
            }
        except Exception as e:  # noqa: BLE001
            entry["layers"]["kb_vector"] = {"error": f"{type(e).__name__}: {e}"}

        # ---- 层2：笔记侧纯向量召回 ----
        notes_store = init_manager.note_service.notes_store
        try:
            raw_n = await asyncio.to_thread(
                notes_store.similarity_search_with_score,
                q,
                k=notes_recall_k(),
                filter={"$and": [{"user_id": EVAL_USER_ID}, {"doc_type": "note"}]},
            )
            seen, n_ranked = set(), []
            for doc, score in raw_n:
                md = doc.metadata or {}
                nid = md.get("note_id")
                if not nid or nid in seen:
                    continue
                seen.add(nid)
                n_ranked.append({"note_id": nid, "title": md.get("title", ""),
                                 "score": round(float(score), 4)})
            entry["layers"]["note_vector"] = {
                "returned": len(n_ranked),
                "gold_present": any(x["title"] in gold_titles for x in n_ranked),
                "top5": [x["title"] for x in n_ranked[:5]],
            }
        except Exception as e:  # noqa: BLE001
            entry["layers"]["note_vector"] = {"error": f"{type(e).__name__}: {e}"}

        # ---- 层3：BM25（字面匹配，专治语义漂移）----
        try:
            if ks._bm25_enabled():
                bm = await ks._bm25_note_hits(EVAL_USER_ID, q, 20)
                entry["layers"]["bm25_note"] = {
                    "enabled": True,
                    "returned": len(bm),
                    "note_ids": sorted(bm.keys()),
                }
            else:
                entry["layers"]["bm25_note"] = {"enabled": False}
        except Exception as e:  # noqa: BLE001
            entry["layers"]["bm25_note"] = {"error": f"{type(e).__name__}: {e}"}

        # ---- 层4：完整统一检索（走重排），看最终给模型的到底是什么 ----
        try:
            t0 = time.time()
            final = await ks.search_unified(
                user_id=EVAL_USER_ID, query=q, top_k=ks_top_k()
            )
            titles = [(item if isinstance(item, dict) else {}).get("title", "") for item in final]
            entry["layers"]["unified_after_rerank"] = {
                "returned": len(titles),
                "gold_present": any(t in gold_titles for t in titles),
                "gold_rank": next(
                    (i for i, t in enumerate(titles, 1) if t in gold_titles), None
                ),
                "titles": titles,
                "elapsed_s": round(time.time() - t0, 2),
            }
        except Exception as e:  # noqa: BLE001
            entry["layers"]["unified_after_rerank"] = {"error": f"{type(e).__name__}: {e}"}

        result["queries"].append(entry)
        _print_entry(entry)

    return result


def ks_top_k() -> int:
    """
    最终返回条数。

    ⚠️ 取 `search_knowledge_tool` 的**函数默认值 5**，不是读 settings ——
    该工具的 `top_k` 是模型可传参，没有配置项；线上绝大多数调用走默认 5
    （本轮 99 条评测的实际返回条数中位数 5，佐证）。
    """
    return 5


def notes_recall_k() -> int:
    """笔记侧召回量：最终条数 × 分块放大倍数，与 _search_notes 同口径"""
    from app.rag.note_chunker import NOTE_RECALL_EXPANSION

    return ks_top_k() * NOTE_RECALL_EXPANSION


def _print_entry(entry: dict) -> None:
    print(f"\n  query: {entry['query']!r}")
    for name, layer in entry["layers"].items():
        if "error" in layer:
            print(f"    {name:22} 🔴 {layer['error'][:70]}")
            continue
        if name == "bm25_note":
            state = "开" if layer.get("enabled") else "关"
            print(f"    {name:22} {state}" +
                  (f"  命中 {layer.get('returned', 0)} 篇" if layer.get("enabled") else ""))
            continue
        mark = "✅" if layer.get("gold_present") else "❌"
        extra = ""
        if layer.get("gold_rank"):
            extra = f"  金标在第 {layer['gold_rank']} 位"
        print(f"    {name:22} {mark} 返回 {layer.get('returned', 0)} 条{extra}")


def summarize(result: dict) -> str:
    """给出归因结论：卡在哪一层"""
    lines = ["", "=" * 60, "归因结论", "=" * 60]
    for entry in result["queries"]:
        q = entry["query"]
        L = entry["layers"]
        vec = L.get("kb_vector", {})
        bm = L.get("bm25_note", {})
        uni = L.get("unified_after_rerank", {})
        print(f"\nquery {q!r}")
        if vec.get("gold_present") and not uni.get("gold_present"):
            lines.append("  → 金标进了向量候选但没出现在最终结果：**重排或截断把它挤掉了**")
            if vec.get("gold_rank", 99) > 5:
                lines.append(f"     （向量侧原排第 {vec['gold_rank']} 位，top5 截断足以解释）")
            else:
                lines.append("     （向量侧原排就在前 5，**是重排把它降下去了** —— 重排比向量更差）")
        elif not vec.get("gold_present"):
            lines.append("  → 金标**没进向量候选**：语义召回不到，换 embedding 或加 BM25 字面通道")
            if bm.get("enabled") and bm.get("returned"):
                lines.append(f"     （BM25 侧返回 {bm['returned']} 篇，但 BM25 只搜笔记、不搜知识库）")
        else:
            lines.append("  → 金标出现在最终结果里，与报告不符，需复查比对键")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="单条漏召回的链路归因探针")
    ap.add_argument("--case", default="q_046", help="样本 id")
    ap.add_argument("--deep", action="store_true", help="输出完整候选列表")
    args = ap.parse_args()

    _sync_config()
    record, golden = _load_case(args.case)
    print(f"样本 {args.case}：{record.get('query')}")
    print(f"金标：{golden.get('ground_truth_title')}")

    result = asyncio.run(probe_layers(record, golden, args.deep))
    OUT_DIR.mkdir(exist_ok=True)
    out = OUT_DIR / f"retrieval_trace-{args.case}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(summarize(result))
    print(f"\n→ {out}")


if __name__ == "__main__":
    main()
