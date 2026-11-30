"""
探针：重判「有 unsupported」的样本，用于验证编号映射改动

**背景**（2026-10-28 见 `docs/archive/citation-audit.md` §7）：
29 条 unsupported 里 8 条是编号错位 —— 模型写「第 3 轮的第 3 条」，
裁判按数组位置读成「数组第 3 条」。`build_judge_prompt` 改为按 `index`
分组后，同号候选会被并排列出，任一支撑即算 supported。
实测（`--rejudge`）：编号重复的 17 条样本 76.06% → 98.59%，编号唯一组零变化。

🔴 **`judgeable` 必须与 `run_eval.judge_record` 完全一致**
（`cited_in_range(answer, source_count)`）。用别的范围算出来的数字
**不能与报告对比** —— 实测 q_051 判 `[3][4][5]` 时 3/3 supported，
判 `[1..5]` 时同一批编号判 unsupported。判几个，会影响判多严。

用法：
    cd backend && ./.venv/Scripts/python.exe -m eval.probe_citation_mapping
    # 加 --dry 只打印将要重判的样本，不调模型
"""

import argparse
import asyncio
import json

from app.core.logger_handler import logger
from eval.bootstrap import ensure_initialized
from eval.judge import attach_full_text, build_judge_model, judge_citations
from eval.metrics import cited_in_range
from eval.run_eval import EVAL_USER_ID, HISTORY_DIR, REPORT_JSON


async def main(dry: bool = False, baseline: str = "report.before-remap.json") -> None:
    data = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    records = data["records"]
    # 🔴 旧判定必须取自**基线报告**，不能取自 `report.json`：
    # rejudge 之后 `report.json` 里已经是新判定，拿它当「旧值」等于自己跟自己比。
    base_path = HISTORY_DIR / baseline
    if not base_path.exists():
        raise SystemExit(f"找不到基线报告 {base_path}，请用 --baseline 指定")
    old_judgements = {
        j["id"]: j
        for j in json.loads(base_path.read_text(encoding="utf-8"))["judgements_full"]
    }
    print(f"基线：{base_path.name}")

    targets = [r for r in records if old_judgements.get(r["id"], {}).get("unsupported")]
    print(f"待重判：{len(targets)} 条样本"
          f"（旧 unsupported 共 {sum(len(old_judgements[r['id']]['unsupported']) for r in targets)} 条）\n")

    if dry:
        for r in targets:
            idx = [s.get("index") for s in r["sources"]]
            dup = len(idx) != len(set(idx))
            print(f"  {r['id']}  来源{len(idx)}  编号重复={dup}  "
                  f"旧 unsupported={old_judgements[r['id']]['unsupported']}")
        return

    await ensure_initialized(need_reranker=False)
    model = build_judge_model()

    rows = []
    for i, record in enumerate(targets, 1):
        sources = await attach_full_text(record.get("sources") or [], EVAL_USER_ID)
        judgeable = cited_in_range(record["answer"], record.get("source_count") or len(record["sources"]))
        got = await judge_citations(
            model, record["query"], record["answer"], sources, judgeable, use_full_text=True
        )
        old = old_judgements[record["id"]]
        if got is None:
            print(f"[{i}/{len(targets)}] {record['id']}  重判失败（超时或解析错），跳过")
            continue
        flipped = sorted(set(old["unsupported"]) - set(got["unsupported"]))
        broke = sorted(set(got["unsupported"]) - set(old["unsupported"]))
        rows.append({
            "id": record["id"],
            "dup_index": len({s.get("index") for s in record["sources"]}) != len(record["sources"]),
            "old_supported": old["supported"],
            "old_unsupported": old["unsupported"],
            "new_supported": got["supported"],
            "new_unsupported": got["unsupported"],
            "flipped_to_supported": flipped,
            "newly_unsupported": broke,
        })
        mark = "✅" if flipped and not broke else ("⚠️" if broke else "—")
        print(f"[{i}/{len(targets)}] {record['id']} {mark}  "
              f"转支持={flipped or '-'}  新增不支持={broke or '-'}")

    # ---- 汇总 ----
    n_old = sum(len(r["old_unsupported"]) for r in rows)
    n_new = sum(len(r["new_unsupported"]) for r in rows)
    print(f"\n{'='*62}")
    print(f"这 {len(rows)} 条样本：unsupported {n_old} → {n_new}（净减 {n_old - n_new}）")

    for label, pred in (("编号重复", True), ("编号唯一", False)):
        sub = [r for r in rows if r["dup_index"] is pred]
        if not sub:
            continue
        a = sum(len(r["old_unsupported"]) for r in sub)
        b = sum(len(r["new_unsupported"]) for r in sub)
        print(f"  {label}：{len(sub)} 条样本，unsupported {a} → {b}")

    out = HISTORY_DIR / "probe_citation_mapping.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n明细已写入 {out}")
    logger.info("【探针】编号映射修正完成")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="只列出样本，不调模型")
    ap.add_argument("--baseline", default="report.before-remap.json",
                    help="旧判定取自哪份历史报告（默认 report.before-remap.json）")
    args = ap.parse_args()
    asyncio.run(main(dry=args.dry, baseline=args.baseline))
