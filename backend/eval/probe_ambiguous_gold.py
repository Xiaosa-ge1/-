"""
歧义金标复核（一次性诊断，不属于常规评测流程）

**要回答的问题**：现有 21 条 `gold_ambiguity` 标记里，有多少是**真歧义**？

起因（2026-10-21）：这批标记是**按「同主题有几篇兄弟篇」机械打的**，
不是按「题目能否唯一定位到金标篇目」。两种情况被混为一谈：

- **真歧义**：「上次把直觉和理性判断一起整理的那篇」（q_042）——
  4 篇兄弟篇都讲系统一/系统二，题面给不出区分信息，判谁都不公平。
- **可能不是歧义**：「我五月份吃饭花多了，下午还总困」（q_008）——
  题面带「五月 + 餐饮超支 + 下午困」这类具体信息，兄弟篇都是 1 月的排期/复盘。

⚠️ **本脚本是对第一版方案的自我否决的记录**（保留在此以免重犯）

第一版 `probe_gold_ambiguity.py` 的做法是「把兄弟篇正文摆给裁判，
让它逐篇标 `matches_question`，多于一篇匹配就是歧义」。**实测不可靠，已删除**：

- 8 条里6 条被判「不歧义」，**这个一边倒的结果本身就是危险信号** ——
  真有金标问题时不该出现这种一致性。
- 逐条核对 q_014 即发现矛盾：题面问「讲脑子两套机制的那篇」，
  而兄弟篇《系统一和系统二的日常应用》**开篇就在讲**
  「系统一负责快速直觉、系统二负责慢速审慎」—— 正是「两套机制」本身。
  裁判以「重心是锚定效应」为由排除它，但题面并未要求「专门讲机制」。
- 更根本的是**校验闸门可被绕过**：裁判只要把金标那篇标 true、
  兄弟篇全标 false，就能通过「多篇匹配」检查，而它的排除理由不受任何验证
  （我只校验了金标篇的 evidence，兄弟篇的没校验）。

⇒ 结论：**「让裁判逐篇判断相关性」这个方法本身就不可靠，不该用来改金标。**
下面这版改为复用 `probe_gold_quality` 的可靠结构：判定标准是
「金标是否唯一且必然地回答了这个问题」，且**兄弟篇正文与金标正文并排给出**，
由裁判综合判断 —— 不要求它做逐篇的二元匹配判断。

用法：
    # 只打印并排材料（零 API 成本），人工先看
    python -m eval.probe_ambiguous_gold

    # 调裁判判定（花 API 额度），结果写 _history/
    python -m eval.probe_ambiguous_gold --with-judge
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
GOLDEN_JSON = EVAL_DIR / "golden_set.json"
CORPUS_JSON = EVAL_DIR / "corpus.json"
OUT_JSON = HISTORY_DIR / "ambiguous-gold-probe.json"

#: 每篇正文上限。与 `probe_gold_quality` 同口径：1200 字足够看出主题与要点。
GOLD_CONTENT_LIMIT = 1200

#: 只复核进 Layer 4 分母的难度。`simple` 是定位型、本来就不进 Layer 4，
#: 复核它们对 Layer 4 样本量没有帮助（13 条歧义样本全是 simple）。
LAYER4_DIFFICULTIES = ("medium", "hard", "multi_source")

JUDGE_SYSTEM_PROMPT = (
    "你是评测金标的审核员。你要判断一道题的「标准答案」是否标注得当。"
    "判断要严格，不要为了让指标好看而放宽。"
)

JUDGE_SCHEMA_HINT = (
    '{"verdict": "unique" | "ambiguous" | "wrong", "reason": "理由"}'
)


def load_corpus() -> dict[str, dict]:
    raw = json.loads(CORPUS_JSON.read_text(encoding="utf-8"))
    docs: dict[str, dict] = {}
    for key in ("notes", "kb_docs"):
        for doc in raw.get(key) or []:
            docs[doc["title"]] = {
                "kind": key,
                "content": doc.get("content") or "",
            }
    return docs


def collect() -> list[dict]:
    """收集待复核的歧义样本（含并排材料）"""
    docs = load_corpus()
    golden = json.loads(GOLDEN_JSON.read_text(encoding="utf-8"))
    out: list[dict] = []
    for sample in golden:
        if not sample.get("gold_ambiguity"):
            continue
        if sample.get("difficulty") not in LAYER4_DIFFICULTIES:
            continue
        gold = sample.get("ground_truth_title") or ""
        siblings = (sample.get("gold_ambiguity") or {}).get("sibling_titles") or []
        entry = {
            "id": sample.get("id"),
            "difficulty": sample.get("difficulty"),
            "query": sample.get("query"),
            "gold_title": gold,
            "gold_content": docs.get(gold, {}).get("content", "")[:GOLD_CONTENT_LIMIT],
            "gold_in_corpus": gold in docs,
            "siblings": [
                {
                    "title": t,
                    "in_corpus": t in docs,
                    "content": docs.get(t, {}).get("content", "")[:GOLD_CONTENT_LIMIT],
                }
                for t in siblings
                if t and t != gold
            ],
        }
        out.append(entry)
    return out


def print_pairs(entries: list[dict]) -> None:
    for e in entries:
        print("=" * 78)
        print(f"【{e['id']}】{e['difficulty']}")
        print(f"query : {e['query']}")
        print(f"gold  : {e['gold_title']}")
        if not e["gold_in_corpus"]:
            print("       ⚠️ 金标不在语料里")
        print(f"\n── 金标正文 ──\n{e['gold_content'][:500]}")
        for s in e["siblings"]:
            mark = "" if s["in_corpus"] else "（⚠️ 不在语料）"
            print(f"\n── 兄弟篇《{s['title']}》{mark} ──\n{s['content'][:300]}")
        print()


async def judge_batch(entries: list[dict]) -> None:
    from eval.judge import build_judge_model

    model = build_judge_model()
    sem = asyncio.Semaphore(3)

    async def one(e: dict) -> dict:
        sib_txt = "\n\n".join(
            f"【同主题的其他篇目《{s['title']}》】\n{s['content'] or '（不在语料）'}"
            for s in e["siblings"]
        )
        user = (
            f"评测问题：{e['query']}\n\n"
            f"─────标准答案（金标）─────\n"
            f"《{e['gold_title']}》\n{e['gold_content']}\n\n"
            f"─────同主题的其他篇目─────\n{sib_txt or '（无）'}\n\n"
            "请判断这道题的「标准答案」是否标注得当，三档：\n"
            "- unique：只有金标这一篇真正回答了这个问题，别人都答不上/答偏\n"
            "- ambiguous：有两篇及以上都同样符合题面，判谁都不公平\n"
            "- wrong：金标那篇并不是最合理的答案\n"
            "⚠️ 关键：判断依据是**题面信息能否排除其他篇目**。\n"
            "兄弟篇存在不等于歧义——只有当题面无法把它们排除掉时才算 ambiguous。\n"
            "请务必逐篇对照正文判断，不要只看标题。\n\n"
            f"严格按此 JSON 输出：\n{JUDGE_SCHEMA_HINT}"
        )
        async with sem:
            try:
                resp = await model.ainvoke(
                    [("system", JUDGE_SYSTEM_PROMPT), ("human", user)]
                )
                raw = getattr(resp, "content", "") or ""
                start, end = raw.find("{"), raw.rfind("}")
                data = (
                    json.loads(raw[start : end + 1])
                    if start >= 0 and end > start
                    else {}
                )
            except Exception as exc:  # noqa: BLE001 —— 探针不该因单条失败中断
                data = {"verdict": "judge_failed", "reason": f"{type(exc).__name__}: {exc}"}
        e["judge"] = data
        print(
            f"  {e['id']} → {data.get('verdict')} | {str(data.get('reason', ''))[:80]}",
            flush=True,
        )
        return e

    await asyncio.gather(*(one(e) for e in entries))


def main() -> None:
    ap = argparse.ArgumentParser(description="歧义金标复核（一次性探针）")
    ap.add_argument(
        "--with-judge", action="store_true", help="调裁判判定（花 API 额度）"
    )
    args = ap.parse_args()

    entries = collect()
    print(f"待复核 {len(entries)} 条（medium/hard 且带gold_ambiguity）\n")
    for e in entries:
        print(f"  {e['id']}  {e['difficulty']}  {e['query']}")

    if not args.with_judge:
        print("\n（加 --with-judge 调裁判；当前只打印并排材料）")
        print_pairs(entries)
        return

    print()
    asyncio.run(judge_batch(entries))

    counts: dict[str, int] = {}
    for e in entries:
        v = (e.get("judge") or {}).get("verdict", "judge_failed")
        counts[v] = counts.get(v, 0) + 1

    HISTORY_DIR.mkdir(exist_ok=True)
    OUT_JSON.write_text(
        json.dumps(
            {
                "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "total": len(entries),
                "verdict_count": counts,
                "entries": entries,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    print(f"\n{'=' * 70}")
    print(f"判定汇总：{counts}")
    print(f"→ {OUT_JSON}")

    print(
        "\n⚠️ **这份结论只能作为「人工复核的线索」，不能直接用来改金标。**\n"
        "  第一版方案（逐篇标 matches_question）实测会被裁判系统性偏袒，\n"
        "  8 条里6 条判「不歧义」，而手工核对 q_014 就发现矛盾。\n"
        "  任何要写回 golden_set.json 的改动，都必须先人工核对逐条理由。"
    )


if __name__ == "__main__":
    main()
