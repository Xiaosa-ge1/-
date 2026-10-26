"""
量化：BM25 的候选**能不能过距离准入**？

🔴 **实测结论（2026-10-26）：BM25 的候选绝大部分过了距离准入**
（平均只卡掉 **11%**）⇒ **「BM25 增量为 0 是因为候选被距离卡死」
这个解释是错的**（我最初就是这么猜的，被数据推翻）。

真正的卡点在下游 —— 见 `probe_bm25_overlap.py` 与
`docs/archive/eval-next-steps-log.md`（仓库根起算）。

运行：`.venv/Scripts/python.exe -m eval.probe_bm25_admission`
"""
import asyncio
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

# 真实评测里出现过的 query（取自带标准来源的那些，看 BM25 有没有找到标准来源）
QUERIES = [
    ("卡片笔记", "《卡片笔记》第二次读"),
    ("下单超时 联合复盘", "下单超时联合复盘笔记"),
    ("费曼技巧 教外行 检验是否真懂 流程", "费曼学习法实践指南"),
    ("AB 实验 设计 分流", "AB实验设计"),
    ("每步耗时 行数", "PostgreSQL EXPLAIN"),
    ("HTTP 缓存 Cache-Control ETag", "HTTP 缓存机制详解"),
    ("线上故障复盘 标准流程", "线上故障复盘的标准流程"),
    ("Postmortem 模板 字段", "线上故障复盘的标准流程"),
    ("笔记 统计 多少", "笔记统计"),
    ("今天 复习 什么", "每日回顾"),
]


async def main():
    from app.core.background_init import init_manager
    from app.rag.retrievers.hybrid_retriever import HybridRetriever
    from app.rag.retrievers.zh_tokenizer import tokenize_zh
    from eval.bootstrap import ensure_initialized

    await ensure_initialized(need_reranker=False)
    from eval.corpus_spec import EVAL_USER_ID

    notes_store = init_manager.note_service.notes_store
    retriever = HybridRetriever(notes_store, preprocess_func=tokenize_zh)
    bm25 = await retriever.get_bm25_retriever(EVAL_USER_ID, include_ids=True)
    if bm25 is None:
        print("BM25 索引不可用")
        return

    query_vector = await asyncio.to_thread(notes_store.embeddings.embed_query, "卡片笔记")

    import numpy as np

    from app.rag.knowledge_search import RELEVANCE_DISTANCE_CEILING

    print(f"距离准入阈值 CEILING = {RELEVANCE_DISTANCE_CEILING}")
    print(f"\n{'query':<32}{'BM25命中':>9}{'过准入':>8}   被卡掉的比例")
    print("-" * 78)
    for q, _label in QUERIES:
        bm25.k = 15
        docs = await asyncio.to_thread(bm25.invoke, q)
        picked = {}
        for d in docs:
            nid = (d.metadata or {}).get("note_id")
            if nid and nid not in picked:
                picked[nid] = d
        if not picked:
            print(f"{q[:30]:<32}{0:>9}{'-':>8}")
            continue
        chroma_ids = [(d.metadata or {}).get("_chroma_id") for d in picked.values()]
        raw = await asyncio.to_thread(notes_store.get, ids=chroma_ids, include=["embeddings"])
        _ids = raw.get("ids")
        _emb = raw.get("embeddings")
        by_id = dict(zip(_ids if _ids is not None else [], _emb if _emb is not None else []))
        admitted = 0
        for nid, cid in zip(picked, chroma_ids):
            v = by_id.get(cid)
            if v is None:
                continue
            emb = np.asarray(v, dtype=np.float32)
            qv = np.asarray(query_vector, dtype=np.float32)
            dist = float(np.linalg.norm(emb - qv) / np.linalg.norm(qv))
            if dist <= RELEVANCE_DISTANCE_CEILING:
                admitted += 1
        n = len(picked)
        ratio = (n - admitted) / n if n else 0
        print(f"{q[:30]:<32}{n:>9}{admitted:>8}   {ratio:.0%} 被距离卡掉")


if __name__ == "__main__":
    asyncio.run(main())
