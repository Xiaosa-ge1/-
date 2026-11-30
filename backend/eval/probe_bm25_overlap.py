"""
量化：BM25 命中与向量召回的重叠度 —— **只出数据，不下结论**。

对每条 query 打印三件事，用来判断关键词通道究竟有没有找到向量漏掉的东西：

- BM25 命中多少篇
- 其中「向量侧没有」的有多少（= 关键词通道的独占候选）
- 这些独占候选最终落在了第几位 / 是否被截断

⚠️ 本脚本只采集事实。要判断「关键词通道值不值得开」，必须在**同口径、可归因**的
A/B 上重新取数（同 query、同模型、同分块，只切开关），不能拿历史记录当依据。

运行：`.venv/Scripts/python.exe -m eval.probe_bm25_overlap`
"""
import asyncio
import os
import sys

sys.path.insert(0, os.getcwd())
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

QUERIES = [
    "卡片笔记", "下单超时 联合复盘", "费曼技巧 教外行 检验是否真懂 流程",
    "AB 实验 设计 分流", "每步耗时 行数", "HTTP 缓存 Cache-Control ETag",
    "线上故障复盘 标准流程", "Postmortem 模板 字段", "笔记 统计 多少", "今天 复习 什么",
    "用户买东西一直转圈", "CDN 缓存 没刷新 旧页面", "老王 复述检验",
    "读书 复盘 时间 记录", "支付 网关 限流 降级",
]


async def main():
    from app.core.background_init import init_manager
    from app.rag.retrievers.hybrid_retriever import HybridRetriever
    from app.rag.retrievers.zh_tokenizer import tokenize_zh
    from eval.bootstrap import ensure_initialized
    from eval.corpus_spec import EVAL_USER_ID

    await ensure_initialized(need_reranker=False)
    notes_store = init_manager.note_service.notes_store
    retriever = HybridRetriever(notes_store, preprocess_func=tokenize_zh)
    bm25 = await retriever.get_bm25_retriever(EVAL_USER_ID, include_ids=True)
    if bm25 is None:
        print("BM25 索引不可用")
        return

    from app.rag.note_chunker import NOTE_RECALL_EXPANSION
    K = 20 * NOTE_RECALL_EXPANSION
    print(f"向量侧召回 k = 20 × {NOTE_RECALL_EXPANSION} = {K}（去重前）\n")
    print(f"{'query':<30}{'向量篇数':>9}{'BM25篇数':>9}{'BM25新增':>9}{'覆盖率':>8}")
    print("-" * 68)
    tot_new = tot_b = 0
    ratios = []
    for q in QUERIES:
        # 向量侧：与 _search_notes 同样口径
        docs = await asyncio.to_thread(
            notes_store.similarity_search_with_score, q, k=K,
            filter={"$and": [{"user_id": EVAL_USER_ID}, {"doc_type": "note"}]},
        )
        vec_ids = {(d.metadata or {}).get("note_id") for d, _s in docs}
        vec_ids.discard(None)
        # BM25
        bm25.k = 15
        bdocs = await asyncio.to_thread(bm25.invoke, q)
        b_ids = {(d.metadata or {}).get("note_id") for d in bdocs}
        b_ids.discard(None)
        new = b_ids - vec_ids
        ratio = len(new) / len(b_ids) if b_ids else 0
        ratios.append(ratio)
        tot_new += len(new)
        tot_b += len(b_ids)
        print(f"{q[:28]:<30}{len(vec_ids):>9}{len(b_ids):>9}{len(new):>9}{1-ratio:>7.0%}")
    print("-" * 68)
    print(f"合计：BM25 命中 {tot_b} 篇，其中向量侧没有的 {tot_new} 篇"
          f"（平均覆盖率 {1 - sum(ratios)/len(ratios):.0%}）")


if __name__ == "__main__":
    asyncio.run(main())
