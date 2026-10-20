"""
两源向量空间一致性探针（一次性诊断）

**要回答的问题**：q_046 归因时发现知识库侧距离整体比笔记侧大
（笔记0.861~1.023 / 知识库 0.999~1.240），两侧共用同一个 embedding 模型
（`_LazyEmbedding` → `init_manager.embed_model`），量纲差异不该来自模型。

若 embedding **未归一化**，则 l2 距离 ≈ 两条向量的范数差 + 夹角贡献：
长文本块的向量范数天然更大 ⇒ 距离系统性偏大 ⇒ `RELEVANCE_DISTANCE_CEILING=1.1`
这把**按混合内容统一标定的阈值**会系统性偏袒短笔记、饿死长知识库块。

本脚本实测两集合的向量范数分布，并验证「归一化后距离是否同量纲」。
"""

import asyncio
import json
import math
import statistics
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

EVAL_USER_ID = "evaluser0000000000000001"
OUT_DIR = BACKEND_DIR / "eval" / "_history"


async def probe(query: str) -> dict:
    from dotenv import load_dotenv

    from app.core.background_init import init_manager
    from app.rag.vector_store import VectorStoreService

    load_dotenv(BACKEND_DIR / ".env")
    from eval.bootstrap import ensure_initialized

    await ensure_initialized(need_reranker=True)

    store = VectorStoreService()
    notes_store = init_manager.note_service.notes_store

    def norm(v) -> float:
        return math.sqrt(sum(float(x) ** 2 for x in v))

    def cosine(v, q) -> float:
        n = norm(v) * norm(q)
        return sum(float(a) * float(b) for a, b in zip(v, q)) / n if n else 0.0

    qvec = await asyncio.to_thread(store.vectors_store.embeddings.embed_query, query)

    out: dict = {"query": query, "query_norm": round(norm(qvec), 4)}

    # ---- 知识库侧 ----
    raw = await asyncio.to_thread(
        store.vectors_store.get, include=["embeddings", "metadatas"], limit=60
    )
    kb_emb = raw.get("embeddings")
    if kb_emb is not None:
        norms = [norm(v) for v in kb_emb]
        dists = [math.sqrt(sum((float(a) - float(b)) ** 2 for a, b in zip(v, qvec))) for v in kb_emb]
        cos = [cosine(v, qvec) for v in kb_emb]
        out["kb"] = {
            "n": len(norms),
            "norm_mean": round(statistics.mean(norms), 4),
            "norm_min": round(min(norms), 4),
            "norm_max": round(max(norms), 4),
            "l2_mean": round(statistics.mean(dists), 4),
            "cos_mean": round(statistics.mean(cos), 4),
            "cos_max": round(max(cos), 4),
        }
    else:
        out["kb"] = {"error": "no embeddings"}

    # ---- 笔记侧 ----
    rawn = await asyncio.to_thread(
        notes_store.get, include=["embeddings", "metadatas"], limit=60
    )
    n_emb = rawn.get("embeddings")
    if n_emb is not None:
        norms = [norm(v) for v in n_emb]
        dists = [math.sqrt(sum((float(a) - float(b)) ** 2 for a, b in zip(v, qvec))) for v in n_emb]
        cos = [cosine(v, qvec) for v in n_emb]
        out["note"] = {
            "n": len(norms),
            "norm_mean": round(statistics.mean(norms), 4),
            "norm_min": round(min(norms), 4),
            "norm_max": round(max(norms), 4),
            "l2_mean": round(statistics.mean(dists), 4),
            "cos_mean": round(statistics.mean(cos), 4),
            "cos_max": round(max(cos), 4),
        }
    else:
        out["note"] = {"error": "no embeddings"}

    # 归一化后同量纲吗：把两边向量都单位化再算 l2
    def unit(v):
        n = norm(v)
        return [float(x) / n for x in v] if n else list(v)

    qu = unit(qvec)
    for key, emb in (("kb", kb_emb), ("note", n_emb)):
        if emb is None:
            continue
        ds = [math.sqrt(sum((float(a) - float(b)) ** 2 for a, b in zip(unit(v), qu))) for v in emb]
        out[key]["l2_after_normalize_mean"] = round(statistics.mean(ds), 4)
        out[key]["l2_after_normalize_max"] = round(max(ds), 4)
        out[key]["passes_ceiling_after_norm"] = sum(1 for d in ds if d <= 1.1)

    return out


def main() -> None:
    query = "准备分享 反复讲短 才敢发"
    data = asyncio.run(probe(query))
    print(json.dumps(data, ensure_ascii=False, indent=2))
    OUT_DIR.mkdir(exist_ok=True)
    p = OUT_DIR / "vector_space_consistency.json"
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n→ {p}")


if __name__ == "__main__":
    main()
