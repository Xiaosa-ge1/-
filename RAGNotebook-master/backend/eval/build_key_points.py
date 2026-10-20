"""
离线提炼 Layer 4 要点集（`eval/key_points.json` 的生成入口）

**为什么独立成脚本而不是并进 run_eval**：
要点是**语料的属性**，不是某轮评测的属性 —— 语料不变，要点就不该变。
并进 run_eval 会导致每轮都重新提炼（约 20 次调用）、且中途改语料就会让
Layer 4 的历史数字失去可比性。

**增量更新**：已有要点且篇目/原文都没变的会跳过（用 `content_hash` 判定），
只有新增篇目或改过原文的才重新提炼。所以重复运行几乎零成本。

用法：
    # 全量（只提炼缺的那些）
    python -m eval.build_key_points

    # 只提炼指定篇目（调试用）
    python -m eval.build_key_points --title 费曼学习法实践指南

    # 列出所有需要 Layer 4 评分的样本涉及的语料篇目
    python -m eval.build_key_points --list
"""

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
BACKEND_DIR = EVAL_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

REPORT_JSON = EVAL_DIR / "report.json"
KEY_POINTS_JSON = EVAL_DIR / "key_points.json"

#: 这些 difficulty 进 Layer 4 分母。
#: `simple`（定位型：问「我那篇笔记在哪」）正确答案是**位置**而非内容，
#: 拿要点去卡必然 0分，是假阴性 —— 与 eval-plan.md §二 Layer 4 的分池规定一致。
LAYER4_DIFFICULTIES = ("medium", "hard", "multi_source")


def content_hash(content: str) -> str:
    return hashlib.md5(content.encode("utf-8")).hexdigest()[:12]


def collect_required_titles() -> list[str]:
    """
    收集需要 Layer 4 要点的语料篇目

    🔴 **不排除 `gold_ambiguity` 样本**（口径曾在这里出过错）：
    要点集是**语料级资产**，一篇语料该有没有要点，跟「本轮有几条样本指向它」
    无关。只收「可信样本用到的篇目」时，会出现
    `run_eval._judge_coverage_all` 要判某篇、而要点集里没有它的错配 ——
    实测因此让 5 条样本被静默跳过（日志里有warning，但指标分母悄悄少了 5条）。

    真正的歧义排除发生在**汇总层**（`metrics.summary_layer4`），不在这里。
    """
    if not REPORT_JSON.exists():
        return []
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    titles = {
        r.get("ground_truth_title")
        for r in report["records"]
        if r.get("difficulty") in LAYER4_DIFFICULTIES and not r.get("error")
    }
    return sorted(t for t in titles if t)


def load_existing() -> dict[str, dict]:
    if not KEY_POINTS_JSON.exists():
        return {}
    data = json.loads(KEY_POINTS_JSON.read_text(encoding="utf-8"))
    return {doc["title"]: doc for doc in data.get("docs") or [] if doc.get("title")}


async def main_async(titles: list[str], force: bool) -> None:
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env")

    from eval.key_points import build_key_points, load_corpus, save_key_points

    corpus = load_corpus()
    existing = load_existing()

    todo: list[str] = []
    reused: list[dict] = []
    for title in titles:
        doc = corpus.get(title)
        if not doc:
            continue
        h = content_hash(doc["content"])
        old = existing.get(title)
        if not force and old and old.get("content_hash") == h:
            reused.append(old)
        else:
            todo.append(title)

    print(f"需提炼 {len(todo)} 篇，复用 {len(reused)} 篇")
    if todo:
        for t in todo:
            print(f"  提炼：{t}")

    fresh = await build_key_points(todo) if todo else {"docs": []}

    # 合并时给每篇补content_hash（供下次增量比对）
    merged = []
    for doc in fresh.get("docs") or []:
        content = corpus.get(doc["title"], {}).get("content", "")
        merged.append(doc | {"content_hash": content_hash(content)})

    by_title = {d["title"]: d for d in merged}
    for doc in reused:
        by_title[doc["title"]] = doc

    # **保留不在本轮需求里的已有篇目** —— 要点集是语料级资产，
    # 下一轮金标分布变了不该让旧要点消失
    needed = set(titles)
    for title, doc in existing.items():
        if title not in needed and title not in by_title:
            by_title[title] = doc

    result = {
        "total": len(by_title),
        "ok": sum(1 for d in by_title.values() if d.get("ok")),
        "docs": sorted(by_title.values(), key=lambda d: d["title"]),
    }
    path = save_key_points(result)

    failed = [d for d in result["docs"] if not d.get("ok")]
    print(f"\n→ {path}")
    print(f"要点集：{result['ok']}/{result['total']} 篇合格")
    if failed:
        print("未合格篇目：")
        for doc in failed:
            print(f"  ✗ {doc['title']}：{doc.get('reason')}")


def main() -> None:
    ap = argparse.ArgumentParser(description="离线提炼 Layer 4 要点集")
    ap.add_argument("--title", help="只提炼指定篇目")
    ap.add_argument("--list", action="store_true", help="列出需要 Layer 4 的语料篇目")
    ap.add_argument("--force", action="store_true", help="忽略已有要点，全部重新提炼")
    args = ap.parse_args()

    if args.list:
        titles = collect_required_titles()
        print(f"Layer 4 需覆盖 {len(titles)} 篇：")
        for t in titles:
            print(f"  - {t}")
        return

    if args.title:
        titles = [args.title]
    else:
        titles = collect_required_titles()
    if not titles:
        raise SystemExit("没有需要提炼的篇目（先跑一次 run_eval 生成 report.json）")

    asyncio.run(main_async(titles, args.force))


if __name__ == "__main__":
    main()
