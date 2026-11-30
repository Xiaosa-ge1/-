"""
Layer 4 裁判自检：打印裁判实际看到的 prompt，人工核对（一次性脚本）

**这一步不能跳过**（`eval-next-steps-plan.md` §1 明确要求）：
本轮已经吃过三次「跑完才发现口径 bug」的亏——拒答口径、`.md` 归一化、
`--rejudge` 静默失效，三者都是脚本不报错、数字却错的类型。
Layer 4 全靠裁判主观打分，prompt 里的口径偏差**没有任何自动化手段能发现**。

因此分两步：
  1. `--extract` 对一篇真实语料提炼要点，打印提炼结果 → 人工判断「要点抽得准不准」
  2. 打印覆盖度判定 prompt（用真实 Agent 回答）→ 人工判断「问法会不会诱导裁判」

用法：
    python -m eval.probe_layer4_prompt --title费曼学习法实践指南
    python -m eval.probe_layer4_prompt --case q_046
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


def _load_case(case_id: str) -> dict:
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    return next((r for r in report["records"] if r.get("id") == case_id), {})


def _load_golden(case_id: str) -> dict:
    golden = {g["id"]: g for g in json.loads(GOLDEN_JSON.read_text(encoding="utf-8"))}
    return golden.get(case_id, {})


async def run_extract(title: str) -> None:
    """第 1 步：对一篇真实语料提炼要点并打印"""
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env")

    from eval.judge import build_judge_model
    from eval.key_points import extract_one, load_corpus

    corpus = load_corpus()
    if title not in corpus:
        raise SystemExit(f"语料里没有《{title}》，可选：{list(corpus)[:5]}")

    doc = corpus[title]
    print("=" * 68)
    print(f"第 1 步 · 要点提炼自检：《{title}》（{doc['source']}）")
    print("=" * 68)
    print(f"\n原文 {len(doc['content'])} 字\n")

    result = await extract_one(build_judge_model(), title, doc["content"])
    print(f"提炼结果 ok={result['ok']} reason={result.get('reason', 'ok')}")
    for i, kp in enumerate(result["key_points"], 1):
        print(f"\n  {i}. {kp['point']}")
        print(f"     evidence: {kp['evidence'][:90]}")

    print("\n" + "-" * 68)
    print("人工核对清单：")
    print("  □ 要点是否**原文真实写了**（不是模型觉得该考什么）")
    print("  □ 要点是否为可判定的陈述句（不是「讲了什么」的标题式短语）")
    print("  □ 3~5 条是否都属**核心信息**（有没有混进边角料）")
    print("  □ 有没有把「常识/套话」当成要点（如「要重视复盘」）")


async def run_coverage(case_id: str) -> None:
    """第 2 步：打印覆盖度判定 prompt（用该样本的真实 Agent 回答）"""
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env")

    from eval.judge import build_coverage_prompt
    from eval.key_points import load_key_points

    record = _load_case(case_id)
    golden = _load_golden(case_id)
    title = golden.get("ground_truth_title") or record.get("ground_truth_title")

    points = load_key_points()
    if title not in points:
        print(f"⚠️ 要点集里还没有《{title}》，请先跑 --extract 生成")
        return

    query = record.get("query") or ""
    answer = record.get("answer") or ""
    print("=" * 68)
    print(f"第 2 步 · 覆盖度判定 prompt 自检：{case_id}")
    print("=" * 68)
    print(f"\n语料篇目：《{title}》（{len(points[title])} 条要点）\n")
    print("-" * 68)
    print(build_coverage_prompt(query, answer, points[title]))
    print("-" * 68)
    print(f"\n真实回答（{len(answer)} 字）：\n{answer[:600]}")
    print("\n人工核对清单：")
    print("  □ 要点清单是否与「这份资料的真实内容」对得上")
    print("  □ 「宁松勿严 / 同义改写算命中」是否会被裁判理解成「宽松到算过」")
    print("  □ 「只判覆盖不判正确」是否说清（否则会与 Layer 3 混淆）")
    print("  □ 参考原文会不会让裁判误以为「必须逐字一致」")


def main() -> None:
    ap = argparse.ArgumentParser(description="Layer 4 裁判 prompt 自检")
    ap.add_argument("--title", help="对指定语料提炼要点并打印")
    ap.add_argument("--case", help="打印该样本的覆盖度判定 prompt")
    args = ap.parse_args()

    if args.title:
        asyncio.run(run_extract(args.title))
    elif args.case:
        asyncio.run(run_coverage(args.case))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
