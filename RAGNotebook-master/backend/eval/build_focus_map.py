"""
离线构建 Layer 4 粒度对齐表（`eval/focus_map.json`）

**为什么要独立成脚本**：理由与 `build_key_points.py` 完全相同 ——
focus 是「金标 query × 要点集」的属性，不是某一轮评测的属性。
独立落盘 + hash 增量，`--rejudge` 才能零额外调用地复用。

用法：
    # 全量（只算缺指纹的那些）
    python -m eval.build_focus_map

    # 看某条样本选出了哪些要点（调试用）
    python -m eval.build_focus_map --show q_010

    # 强制重算（改了金标问法或要点集之后）
    python -m eval.build_focus_map --force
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

FOCUS_MAP_JSON = EVAL_DIR / "focus_map.json"
REPORT_JSON = EVAL_DIR / "report.json"

#: 与 `build_key_points.LAYER4_DIFFICULTIES` 同口径。
#: 两处必须一致，否则会出现「要点集没提炼但 focus 建了」这类半成品状态。
LAYER4_DIFFICULTIES = ("medium", "hard", "multi_source")


def collect_samples() -> list[dict]:
    """
    收集需要做粒度对齐的样本

    ⚠️ **不排除 `gold_ambiguity`**：与要点集同一口径 ——
    focus 只是「这条问题关心哪几条要点」，跟金标本身有没有歧义无关。
    歧义排除只发生在汇总层（`metrics.summary_layer4`）。

    🔴 **同时排除「没有要点」的篇目**：这类样本无法做粒度对齐
    （没有清单可裁）。若混进来会得到「金标篇目没要点」的静默跳过，
    分母悄悄少几条 —— 与 `collect_required_titles` 曾犯的错同类。
    """
    from eval.key_points import load_key_points

    if not REPORT_JSON.exists():
        return []

    report = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    key_points = load_key_points()

    samples = []
    for record in report.get("records") or []:
        if record.get("error"):
            continue
        if record.get("difficulty") not in LAYER4_DIFFICULTIES:
            continue
        title = record.get("ground_truth_title")
        points = key_points.get(title) if title else None
        if not points:
            continue
        samples.append(
            {
                "id": record.get("id"),
                "query": record.get("query") or "",
                "title": title,
                "key_points": points,
            }
        )
    return samples


def load_existing() -> dict:
    if not FOCUS_MAP_JSON.exists():
        return {}
    raw = json.loads(FOCUS_MAP_JSON.read_text(encoding="utf-8"))
    return raw if isinstance(raw, dict) else {}


async def main_async(force: bool) -> None:
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env")

    from eval.focus_points import build_focus_map, focus_signature, save_focus_map

    samples = collect_samples()
    if not samples:
        raise SystemExit("没有可做粒度对齐的样本（先跑一次 run_eval 生成 report.json）")

    existing = load_existing()
    samples_map = existing.get("samples")
    if not isinstance(samples_map, dict):
        samples_map = {}

    todo: list[dict] = []
    reused: dict[str, dict] = {}
    for sample in samples:
        sid = sample["id"]
        signature = focus_signature(sample["query"], sample["key_points"])
        old = samples_map.get(sid)
        if not force and old and old.get("signature") == signature and old.get("ok"):
            reused[sid] = old
        else:
            todo.append(sample)

    print(f"需计算 {len(todo)} 条，复用 {len(reused)} 条")
    for sample in todo:
        print(f"  待算：{sample['id']} 《{sample['title']}》")

    fresh = await build_focus_map(todo) if todo else {}

    merged = dict(samples_map)
    merged.update(fresh)
    merged.update(reused)

    path = save_focus_map(
        {
            "total": len(merged),
            "ok": sum(1 for v in merged.values() if v.get("ok")),
            "focus_miss": sum(
                1 for v in merged.values() if v.get("reason") == "no_relevant_point"
            ),
            "samples": merged,
        }
    )

    empty = [sid for sid, v in merged.items() if v.get("reason") == "no_relevant_point"]
    failed = [
        (sid, v.get("reason"))
        for sid, v in merged.items()
        if not v.get("ok")
    ]

    print(f"\n→ {path}")
    print(f"粒度对齐：{sum(1 for v in merged.values() if v.get('ok'))}/{len(merged)} 条成功")
    if empty:
        print(f"⚠️ 提问与要点集无交集 {len(empty)} 条（这些样本会标focus_miss，不计入分母）：")
        for sid in empty:
            print(f"  - {sid}")
    if failed:
        print("失败条目：")
        for sid, reason in failed:
            print(f"  ✗ {sid}：{reason}")


def show_one(sample_id: str) -> None:
    """打印单条样本的 focus 结果，附人工核对清单"""
    samples = {s["id"]: s for s in collect_samples()}
    sample = samples.get(sample_id)
    if not sample:
        raise SystemExit(f"{sample_id} 不在待对齐样本里")

    entry = load_existing().get("samples", {}).get(sample_id)
    print(f"【{sample_id}】{sample['title']}")
    print(f"\nquery: {sample['query']}\n")
    for i, kp in enumerate(sample["key_points"], 1):
        mark = ""
        if entry and entry.get("ok"):
            mark = " ← 选中" if i in (entry.get("focus") or []) else ""
        print(f"  {i}. {kp['point']}{mark}")

    if not entry:
        print("\n（尚未计算，先跑 python -m eval.build_focus_map）")
        return
    if not entry.get("ok"):
        print(f"\n计算失败：{entry.get('reason')}")
        return

    print(f"\n选中：{entry.get('focus')}")
    if entry.get("dropped"):
        print("被丢弃（依据校验不通过）：")
        for item in entry["dropped"]:
            print(f"  - {item.get('reason')}：{item.get('item')}")
    print(
        "\n人工核对清单：\n"
        "  1. 选中的每条，问题里是否真的问到了？\n"
        "  2. 有没有该选却漏选的要点？\n"
        "  3. 有没有跟问题无关却被选上的要点？"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="离线构建 Layer 4 粒度对齐表")
    ap.add_argument("--show", help="打印指定样本的要点与选中情况")
    ap.add_argument("--force", action="store_true", help="忽略已有结果，全部重算")
    args = ap.parse_args()

    if args.show:
        show_one(args.show)
        return

    asyncio.run(main_async(args.force))


if __name__ == "__main__":
    main()
