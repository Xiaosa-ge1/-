"""
**L4 覆盖度裁判的误判探针**（2026-10-21）

🔴 **要回答的问题**：
L4 要点覆盖率的分母被少数样本主导（q_052 占 20.8%、q_045 占 16.7%，
两条合计 38%）。而 §13.5 记录过「裁判仍有残余的字面匹配倾向，未清零」。

本探针：
1. 取 q_045 / q_052 的**真实答案**与**真实要点**；
2. 用**当前的 prompt** 重跑裁判，打印**原始输出**（未经 align_coverage）；
3. 人工可读地打印「要点 / 答案对应段落」，供判断是「裁判误判」还是「答案真没答到」。

⚠️ 本探针**不修改任何金标或指标**，只做诊断。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TARGETS = ("q_045", "q_052")


async def main() -> None:
    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

    from eval.judge import build_coverage_prompt, parse_coverage_result
    from eval.key_points import load_key_points

    report_path = Path(__file__).parent / "_history" / "report_cap_20261021.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    records = {r["id"]: r for r in report["records"]}
    key_points = load_key_points()

    from eval.run_eval import build_judge_model

    judge_model = build_judge_model()

    for qid in TARGETS:
        rec = records[qid]
        title = (rec.get("ground_truth_titles") or [None])[0]
        points = key_points.get(title) or []
        if not points:
            print(f"=== {qid}: 要点集为空（title={title}）===\n")
            continue

        query = rec["query"]
        answer = rec.get("answer") or ""

        print("=" * 70)
        print(f"=== {qid} ===")
        print(f"query: {query}")
        print(f"title: {title}")
        print(f"要点数: {len(points)}")
        print(f"上次判定: {json.dumps(rec.get('coverage'), ensure_ascii=False)[:200]}")
        print("-" * 70)

        prompt = build_coverage_prompt(query, answer, points)
        response = await judge_model.ainvoke(prompt)
        text = response.content if hasattr(response, "content") else str(response)
        raw = parse_coverage_result(text)
        print(f"裁判原始输出: {text.strip()[:300]}")
        print(f"解析结果: {json.dumps(raw, ensure_ascii=False)}")
        print("-" * 70)
        print("逐要点（供人工判断）：")
        for i, kp in enumerate(points, 1):
            mark = "✔" if raw and i in raw.get("covered", []) else "✘"
            print(f"  {mark} 要点{i}: {kp['point']}")
        print()


if __name__ == "__main__":
    asyncio.run(main())
