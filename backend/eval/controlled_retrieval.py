"""
**受控检索实验**：用**固定 query** 隔离变量，只比较「合并策略」

🔴 **为什么需要这个**（2026-10-21 两次踩坑）：
- §15.7：抗干扰率「假涨」= 分母变了；
- §16.9：全量对比「全线回归」= **输入变了**（Agent 改写 query，45.5% 样本两次不同）。

根因是全量评测里 Agent 会自己改写 query，而这是 LLM 非确定性行为。
⇒ 想比较检索侧的改动（合并策略、阈值、配额），
**必须用固定 query**，否则测出来的差异里混着「输入变了」的噪声。

本模块的做法：
1. 从 `eval/calibration_report.json` 取**每条样本 Agent 实际用过的 query**
   （那是真实链路产出的 query，不是金标原句 —— 金标原句与实际检索语义有偏差）；
2. 对同一批固定 query，跑不同的合并策略；
3. 比较「标准来源在 top5 的排名」等**确定性**指标。

⚠️ 口径提醒：本模块**只测检索侧**，不测 Layer 3/4（那些还叠加了答案生成的非确定性）。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.corpus_spec import EVAL_USER_ID
from eval.golden_quality import normalize_title

REPORT_PATH = Path(__file__).parent / "calibration_report.json"


def load_fixed_queries(report_path: Path | None = None) -> list[dict]:
    """
    读标定报告，取出「固定 query + 标准来源 + 期望行为」。

    🔴 **标准来源来自金标文件，不来自标定报告** ——
    报告的 `rows` 里只有距离、没有标题（`expected_titles` 字段并不存在）。
    金标按 `id` 关联，标准来源用 `ground_truth_titles`。

    :return: [{"id", "query", "gold_titles", "should_refuse"}, ...]
        `should_refuse=True` 的样本用于测拒答/噪声；其余用于测召回。
    """
    path = report_path or REPORT_PATH
    data = json.loads(path.read_text(encoding="utf-8"))
    golden = {g["id"]: g for g in _load_golden()}
    out: list[dict] = []
    for row in data.get("rows") or []:
        query = row.get("query")
        if not query:
            continue
        g = golden.get(row.get("id"), {})
        out.append({
            "id": row.get("id"),
            "query": query,
            "gold_titles": [normalize_title(t) for t in (g.get("ground_truth_titles") or [])],
            "should_refuse": row.get("kind") == "negative",
        })
    return out


def _load_golden() -> list[dict]:
    """读金标集（标准来源的权威出处）"""
    golden_path = Path(__file__).parent / "golden_set.json"
    return json.loads(golden_path.read_text(encoding="utf-8"))


async def collect_items(records: list[dict], recall_k: int = 20) -> list[dict]:
    """
    用固定 query 跑真实检索，拿回两源的**原始条目**（不过阈值）。

    ⚠️ 走 `_search_notes` / `_search_knowledge_base` 直调而非 `search_unified` ——
    后者内部已过 `filter_relevant`，会把要比较的候选提前滤掉。

    :param records: `load_fixed_queries` 的产物
    :param recall_k: 每源召回条数
    :return: [{id, query, gold_titles, should_refuse, notes, kb}, ...]
    """
    from app.rag.knowledge_search import _search_knowledge_base, _search_notes

    out: list[dict] = []
    for rec in records:
        notes = await _search_notes(EVAL_USER_ID, rec["query"], recall_k)
        kb = await _search_knowledge_base(EVAL_USER_ID, rec["query"], recall_k)
        out.append({**rec, "notes": list(notes), "kb": list(kb)})
    return out


def rank_of(merged: list[dict], gold_titles: list[str]) -> int | None:
    """标准来源在合并结果里的排名（1 起）；未出现返回 None"""
    if not gold_titles:
        return None
    golds = set(gold_titles)
    for idx, item in enumerate(merged, 1):
        if normalize_title(item.get("title") or "") in golds:
            return idx
    return None


def evaluate(merged_all: list[dict], top_k: int = 5) -> dict:
    """
    在固定 query 上算检索侧指标（全部确定性，无 LLM 参与）。

    :param merged_all: `collect_items` 的结果，每项需含 merged / gold_titles / should_refuse
    :param top_k: 截断位置
    :return: 指标字典
    """
    pos_ranks: list[int] = []
    for rec in merged_all:
        if rec.get("should_refuse") or not rec.get("gold_titles"):
            continue
        r = rank_of(rec["merged"][:top_k], rec["gold_titles"])
        pos_ranks.append(r if r is not None else 999)

    n = len(pos_ranks)
    hit5 = sum(1 for r in pos_ranks if r <= 5)
    hit1 = sum(1 for r in pos_ranks if r == 1)
    hit23 = sum(1 for r in pos_ranks if r in (2, 3))
    hit45 = sum(1 for r in pos_ranks if r in (4, 5))
    miss = n - hit5
    mrr = sum(1.0 / r for r in pos_ranks if r < 999) / n if n else 0.0

    # 负例：合并池里**一条都不该有**（判「库里有无关内容」）
    neg_total = 0
    neg_empty = 0
    for rec in merged_all:
        if not rec.get("should_refuse"):
            continue
        neg_total += 1
        if not rec["merged"][:top_k]:
            neg_empty += 1

    return {
        "pos_total": n,
        "recall_at_5": hit5 / n if n else 0.0,
        "recall_at_5_hits": hit5,
        "precision_at_1": hit1 / n if n else 0.0,
        "mrr": mrr,
        "rank_hist": {
            "第1位": hit1, "第2-3位": hit23, "第4-5位": hit45, "未召回": miss,
        },
        "neg_total": neg_total,
        "neg_clean": neg_empty / neg_total if neg_total else None,
    }


def fmt(metrics: dict, label: str) -> str:
    """把指标格式化成一行，便于对比"""
    hist = metrics["rank_hist"]
    neg = metrics["neg_clean"]
    neg_s = "n/a" if neg is None else f"{neg:.1%}"
    return (
        f"{label:<28} Recall@5 {metrics['recall_at_5']:6.1%} ({metrics['recall_at_5_hits']:2d}/{metrics['pos_total']})"
        f"  P@1 {metrics['precision_at_1']:6.1%}"
        f"  MRR {metrics['mrr']:.4f}"
        f"  | 分布 {hist['第1位']}/{hist['第2-3位']}/{hist['第4-5位']}/{hist['未召回']}"
        f"  | 负例干净 {neg_s}"
    )


if __name__ == "__main__":
    # 冒烟：验证模块可用
    async def _main() -> None:
        os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
        from eval.bootstrap import ensure_initialized

        await ensure_initialized(need_reranker=False)
        recs = load_fixed_queries()
        print(f"固定 query 样本: {len(recs)} 条")
        items = await collect_items(recs[:3])
        for it in items:
            print(f"  {it['id']}: 笔记 {len(it['notes'])} 条 / 知识库 {len(it['kb'])} 条")

    asyncio.run(_main())
