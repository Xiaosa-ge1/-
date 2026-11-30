"""
金标合理性探针（一次性诊断，不属于常规评测流程）

**要回答的问题**：Recall@5 报的 8 条「未召回」里，有多少其实是**金标标注本身有问题**，
而不是检索真的没找到。

起因（2026-10-20）：本轮 Recall@5 = 80.3%（49/61），12 条未召回。人工翻了几条发现两种混在一起：
  · q_046 金标《费曼学习法实践指南》里明明写了「模拟教学：假设向非专业听众解释」
    和「简化重构：用更短更清晰的语言重写」，Agent 却答「你的资料里没有记录这个事件」
    —— 这是**真·召回失败**，金标是对的。
  · q_001 题目是「我记的卡片笔记那篇」，语料里至少两篇都叫卡片笔记相关，
    金标只认长的那篇，Agent 答了短的那篇——这更像**指代本身有歧义**，
    判谁错都不公平。
所以不能靠眼看，得让裁判逐条判「金标文档是否真的唯一且必然地回答了这个问题」。

⚠️ **一次性诊断脚本**，不进常规评测链。它回答的是「金标质量」这个问题，
与 `run_eval` 回答的「检索质量」是两个正交问题，不要混为一谈。
输出写到 `eval/_history/`，避免覆盖正式报告。

零 API 成本的部分（把金标与实得文档正文并排打印）先落 `_gold_probe_pairs.json`，
人工可先看；再加 `--with-judge` 才花裁判额度。

用法：
    python -m eval.probe_gold_quality
    python -m eval.probe_gold_quality --with-judge
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
BACKEND_DIR = EVAL_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

HISTORY_DIR = EVAL_DIR / "_history"
REPORT_JSON = EVAL_DIR / "report.json"
CORPUS_JSON = EVAL_DIR / "corpus.json"
GOLDEN_JSON = EVAL_DIR / "golden_set.json"
OUT_JSON = HISTORY_DIR / "gold-probe-20261020.json"
PAIRS_JSON = HISTORY_DIR / "gold_probe_pairs.json"

# 金标文档正文截断上限。判「是否回答了这个问题」需要看实质内容，
# 但笔记可达 2000+ 字，全塞进 prompt 会又慢又贵；1200 字足够看出主题与要点。
GOLD_CONTENT_LIMIT = 1200
ANSWER_LIMIT = 900

JUDGE_SYSTEM_PROMPT = (
    "你是评测金标的质量审核员。用户会给一条评测问题、金标文档、以及被测 Agent 的回答。"
    "请判断**这条金标本身标注得对不对**，与Agent 的对错无关。"
    "\n\n判断标准（按优先级）：\n"
    "1. 金标正确：语料里只有金标这一篇能回答该问题，或它明显是最贴切的一篇。\n"
    "2. 金标有歧义：语料里存在多篇都合理地能回答该问题，指代（如「那篇」「我记的那个」）"
    "无法唯一定位，选谁都可能是用户想要的。此时应判「有歧义」。\n"
    "3. 金标错误：金标文档实际内容与问题无关，或语料里存在明显更贴切的文档而金标没指。\n"
    "\n只输出 JSON，不要任何解释文字。"
)

JUDGE_SCHEMA_HINT = (
    '{"verdict": "correct"|"ambiguous"|"wrong",'
    ' "reason": "一句话说明依据",'
    ' "better_candidate": "若金标错误或非唯一，此处给出更贴切文档的标题；否则为空字符串"}'
)


def _load() -> tuple[list, dict, dict]:
    if not REPORT_JSON.exists():
        raise SystemExit(f"找不到 {REPORT_JSON}，先跑 python -m eval.run_eval")
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    corpus = json.loads(CORPUS_JSON.read_text(encoding="utf-8"))
    golden = json.loads(GOLDEN_JSON.read_text(encoding="utf-8"))
    return report.get("records") or [], corpus, {g["id"]: g for g in golden}


def _doc_index(corpus: dict) -> dict:
    """标题 → {content, kind}。语料分notes / kb_docs，两边合并成一张表。"""
    index: dict = {}
    for kind, key in (("note", "notes"), ("kb", "kb_docs")):
        for item in corpus.get(key) or []:
            title = (item.get("title") or "").strip()
            if not title:
                continue
            # 知识库来源带 .md 后缀，比对前先剥掉（与 metrics.normalize_title 同源规则）
            index[title] = {"content": item.get("content") or "", "kind": kind}
    return index


def collect_missed(records: list, corpus: dict) -> list:
    """
    挑出「有金标但期望标题一个都没出现」的样本 —— 即被记为未召回的那些。
    在这里筛选（而不是 import metrics）是为了让本脚本连torch 都不必加载。
    """
    docs = _doc_index(corpus)
    missed = []
    for r in records:
        if r.get("error"):
            continue
        titles = []
        if r.get("ground_truth_title"):
            titles.append(r["ground_truth_title"])
        titles.extend(r.get("ground_truth_titles") or [])
        titles = [t for t in titles if t]
        if not titles:
            continue
        got = {(s.get("title") or "").strip() for s in (r.get("sources") or [])}
        if any(t in got for t in titles):
            continue  # 召回了，不在本次诊断范围

        entry = {
            "id": r.get("id"),
            "query": r.get("query"),
            "gold_titles": titles,
            "agent_answer": (r.get("answer") or "")[:ANSWER_LIMIT],
            "agent_sources": [s.get("title") for s in (r.get("sources") or [])][:8],
            "gold_docs": [
                {"title": t, "kind": docs.get(t, {}).get("kind", "?"),
                 "content": docs.get(t, {}).get("content", "")[:GOLD_CONTENT_LIMIT]}
                for t in titles
            ],
            "gold_found_in_corpus": all(t in docs for t in titles),
        }
        # 把 Agent 实际引用的文档正文也带上：判断「是否答非所问」必须看到它答的是什么
        for s in (r.get("sources") or [])[:3]:
            t = (s.get("title") or "").strip()
            if t in docs:
                entry.setdefault("agent_docs", []).append(
                    {"title": t, "content": docs[t]["content"][:GOLD_CONTENT_LIMIT]}
                )
        missed.append(entry)
    return missed


async def judge_batch(entries: list) -> list:
    from eval.judge import build_judge_model

    model = build_judge_model()
    sem = asyncio.Semaphore(4)

    async def one(e: dict) -> dict:
        gold_txt = "\n\n".join(
            f"【金标文档《{d['title']}》】\n{d['content']}" for d in e["gold_docs"]
        )
        agent_txt = "\n\n".join(
            f"【Agent 实际引用的《{d['title']}》】\n{d['content']}"
            for d in (e.get("agent_docs") or [])
        )
        user = (
            f"评测问题：{e['query']}\n\n"
            f"─────金标文档─────\n{gold_txt or '（金标文档不在语料中！）'}\n\n"
            f"─────Agent 的回答─────\n{e['agent_answer']}\n\n"
            f"{agent_txt}\n\n"
            f"请判断金标是否标注得当。严格按此JSON 输出：\n{JUDGE_SCHEMA_HINT}"
        )
        async with sem:
            try:
                resp = await model.ainvoke([("system", JUDGE_SYSTEM_PROMPT), ("human", user)])
                raw = getattr(resp, "content", "") or ""
                start, end = raw.find("{"), raw.rfind("}")
                data = json.loads(raw[start : end + 1]) if start >= 0 and end > start else {}
            except Exception as e:  # noqa: BLE001 —— 探针不该因单条失败中断
                data = {"verdict": "judge_failed", "reason": f"{type(e).__name__}: {e}"}
        e["judge"] = data
        print(f"  {e['id']} → {data.get('verdict')} | {data.get('reason', '')[:60]}", flush=True)
        return e

    return await asyncio.gather(*(one(e) for e in entries))


def main() -> None:
    ap = argparse.ArgumentParser(description="金标合理性诊断（一次性探针）")
    ap.add_argument("--with-judge", action="store_true", help="调裁判判定（花API 额度）")
    args = ap.parse_args()

    records, corpus, golden = _load()
    missed = collect_missed(records, corpus)
    print(f"被记为未召回的样本：{len(missed)} 条")

    absent = [e for e in missed if not e["gold_found_in_corpus"]]
    if absent:
        print(f"🔴 其中金标文档根本不在语料里：{len(absent)} 条 —— 这是确定性错误")
        for e in absent:
            print(f"   {e['id']}: {e['gold_titles']}")

    HISTORY_DIR.mkdir(exist_ok=True)
    PAIRS_JSON.write_text(json.dumps(missed, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"→ 原文对照已落{PAIRS_JSON}")

    if not args.with_judge:
        print("\n加 --with-judge 才调裁判（花额度）。")
        return

    print("\n调裁判判定金标是否标注得当：")
    judged = asyncio.run(judge_batch(missed))

    verdict_count: dict = {}
    for e in judged:
        v = (e.get("judge") or {}).get("verdict", "unknown")
        verdict_count[v] = verdict_count.get(v, 0) + 1
    summary = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "missed_total": len(missed),
        "gold_absent_from_corpus": len(absent),
        "verdict_count": verdict_count,
        "entries": judged,
    }
    OUT_JSON.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + "=" * 56)
    print(f"金标判定汇总：{verdict_count}")
    print(f"→ {OUT_JSON}")
    for v, n in verdict_count.items():
        print(f"  {v}: {n}")


if __name__ == "__main__":
    main()
