"""
BM25 增量为 0 的真因：BM25 命中是否已被向量侧完全覆盖。

🔴 **实测结论（2026-10-26）：**
- 15 个 query，BM25 命中 **154 篇**，其中向量侧没有的 **18 篇（11.7%）**
  ⇒ **「BM25 无用」是错的**，它确实找到了向量漏的东西
- 但平均覆盖率 **88%**（12 个 query 里 BM25 完全被向量覆盖）
- 那 18 篇独占命中没体现在最终结果里，卡在**下游三重消耗**：
  ① 向量侧已放大 3 倍召回 60 条，BM25 只有 5~14 篇
     ⇒ RRF 融合后仍要过「距离过滤 → 席位上限 → 归一化混排 → 重排 → 截断 top5」
     ⇒ 新增的那 1~4 篇排在第 10~25 位，**在 top_k=5 处就被截断了**
  ② 去重时 `exclude_note_ids=set(best)` ⇒ 同 note_id 以**向量侧距离**为准，
     BM25 的词面排序优势被丢弃
  ③ 架构上是「向量为主 + BM25 补充候选池」，**不是「混合检索 + 融合排序」**
     ⇒ 代码注释原话：「RRF 只决定候选池怎么截到 top_k；距离仍是唯一的准入与最终排序依据」

⚠️ **BM25 边际价值为 0 是「当前语料规模 + 标题已进 embedding」的结论，
不是「BM25 无用」** —— 三个削弱因素：
① 标题已进 embedding ⇒ query 里的关键词向量也能匹配到
② 单库约 300 块 ⇒ BM25 要在大词表上才拉得开差距
③ 分块后按 note_id 去重 ⇒ 词面精确匹配的那块可能被去重丢掉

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
