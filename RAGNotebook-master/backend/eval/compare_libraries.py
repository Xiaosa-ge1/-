"""
检索库对照（离线 · 只花 embedding，不调 LLM 裁判）

**做什么**：把**同一批 query**分别扔到两个向量库上跑一遍，只看「期望笔记有没有进前 5」。
唯一变量 = 库（也就是切分方案）。

**为什么要有这个脚本**：之前对照用的是 `%TEMP%` 里的临时脚本，跑完就找不回来了，
于是每次都得重写一遍，也没法验证上次的结果。落库之后它才是一条能反复用的尺子。
（对应 `docs/decision-tracking/retrieval-architecture-plan.md` §4 的 T1 级测试。）

**四套 query 是怎么来的**：
C 轮 / E 轮报告里每条样本都有 `search_attempts`（Agent 实际扔给检索的改写句，
可能改了几次）。取「首条」和「末条」，得到 4 套：

| 套 | 含义 |
|---|---|
| `C首` | C 轮第一次检索用的句子 |
| `C末` | C 轮最后一次（改写收敛后）的句子 |
| `E首` | E 轮第一次 |
| `E末` | E 轮最后一次 |

🔴 **为什么必须多套**：2026-10-05 的 2×2 只用了两套，结果自己打架 ——
换库的差在 C轮query 上是 **−4 条**，在 E轮query 上只有 **−1 条**。
只跑两套无法判断「回退」到底是真信号还是噪声。

🔴 **query 必须取 `search_attempts[].query`**（Agent 改写句），
**不是** `records[].query`（金标原句）—— 后者与线上不同源，
2026-10-05 那三批离线实验全栽在这个字段上，结论全部作废。

**判据在开跑前写死在脚本里**（见 `JUDGE_RULE`），避免跑完再挑解释。

用法：
    KMP_DUPLICATE_LIB_OK=TRUE ./.venv/Scripts/python.exe -u -m eval.compare_libraries
"""

import argparse
import asyncio
import json
import os
import statistics
import sys

os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
sys.path.insert(0, ".")

from eval.bootstrap import ensure_initialized  # noqa: E402
from eval.corpus_spec import EVAL_USER_ID  # noqa: E402
from eval.golden_quality import normalize_title  # noqa: E402

# ------------------------------------------------------------------ 常量

TOP_K = 20
EXPANSION = 3  # 与线上 NOTE_RECALL_EXPANSION 一致 ⇒ k = 60

# 🔴 「当前」库 = E 版切分（细切150 + 语义合并，289 块）
CUR_DIR = "data/chromadb"
CUR_COLLECTION = "notes_collection"

# 🔴 「对照」库 = C 版切分（400 连续切，128 块）
CMP_DIR = "data/chromadb_cmp"
CMP_COLLECTION = "notes_cmp400"

REPORT_C = "eval/_history/report.C-baseline-before-bm25.json"
REPORT_E = "eval/_history/report.E-newchunk-baseline.json"

GOLDEN = "eval/golden_set.json"
CORPUS = "eval/corpus.json"

# 判据（**开跑前**写死，跑完照此宣读，不做事后解释）
JUDGE_RULE = (
    "① 四套的换库差（C库 − E库）**同号**且极差 ≤ 2  ⇒ 回退稳定，改造可继续\n"
    "② 四套**不同号**（有正有负）                    ⇒ 回退不可分辨，改造紧迫性需重估\n"
    "③ 噪声基准（同库内四套的极差）≥ |换库差|         ⇒ 信号淹没在噪声里，测不出来"
)


# ------------------------------------------------------------------ 检索


async def rank_on(store, query: str, expected: set[str]) -> int | None:
    """在单个库上跑一次检索，返回期望笔记的名次（1 起）；没进榜单返回 None。"""
    docs = await asyncio.to_thread(
        store.similarity_search_with_score,
        query,
        k=TOP_K * EXPANSION,
        filter={"$and": [{"user_id": EVAL_USER_ID}, {"doc_type": "note"}]},
    )
    best: dict[str, tuple[float, str]] = {}
    for doc, score in docs:
        meta = doc.metadata or {}
        note_id = meta.get("note_id")
        if not note_id:
            continue
        if note_id not in best or score < best[note_id][0]:
            best[note_id] = (float(score), meta.get("title", ""))

    for index, (_, title) in enumerate(sorted(best.values(), key=lambda p: p[0]), 1):
        if normalize_title(title) in expected:
            return index
    return None


# ------------------------------------------------------------------ 样本与 query


def load_cases(pick) -> list[tuple[str, dict]]:
    """构造样本集：笔记题（排除知识库题）+ 两轮都能取到 query。

    :param pick: 从 `search_attempts` 里挑哪一条 —— `"first"` / `"last"`
    :return: `[(record_id, {"C": query, "E": query, "exp": set(标题)}), ...]`
    """
    golden = json.loads(open(GOLDEN, encoding="utf-8").read())
    corpus = json.loads(open(CORPUS, encoding="utf-8").read())
    kb_titles = {normalize_title(d["title"]) for d in corpus["kb_docs"]}

    reports = {
        "C": {r["id"]: r for r in json.loads(open(REPORT_C, encoding="utf-8").read())["records"]},
        "E": {r["id"]: r for r in json.loads(open(REPORT_E, encoding="utf-8").read())["records"]},
    }

    def pick_query(record):
        attempts = record.get("search_attempts") or []
        if not attempts:
            return None
        item = attempts[0] if pick == "first" else attempts[-1]
        return (item or {}).get("query")

    cases = []
    for entry in golden:
        if entry.get("should_refuse"):
            continue
        titles = entry.get("ground_truth_titles") or []
        if not titles or all(normalize_title(t) in kb_titles for t in titles):
            continue  # 无标准标题 / 纯知识库题 → 只搜笔记库没意义
        queries = {k: pick_query(reports[k].get(entry["id"], {})) for k in ("C", "E")}
        if all(queries.values()):
            cases.append(
                (
                    entry["id"],
                    {
                        "C": queries["C"],
                        "E": queries["E"],
                        "exp": {normalize_title(t) for t in titles},
                    },
                )
            )
    return cases


# ------------------------------------------------------------------ 主流程


async def main() -> None:
    parser = argparse.ArgumentParser(description="两库检索对照（T1 级，离线）")
    parser.add_argument(
        "--picks",
        nargs="+",
        default=["first", "last"],
        help="从 search_attempts 里取哪几条（默认 first + last）",
    )
    args = parser.parse_args()

    from langchain_chroma import Chroma

    from app.core.background_init import init_manager

    await ensure_initialized(need_reranker=False)
    embed = init_manager.note_service._embed_model

    libs = {
        "C库(400连续切)": Chroma(
            collection_name=CMP_COLLECTION, embedding_function=embed, persist_directory=CMP_DIR
        ),
        "E库(150+合并)": init_manager.note_service.notes_store,
    }

    for name, store in libs.items():
        total = len(
            (
                await asyncio.to_thread(
                    store.get, where={"user_id": EVAL_USER_ID}, include=[]
                )
            )["ids"]
        )
        print(f"  {name}: {total} 块", flush=True)
    print(flush=True)

    # 套 = (取自哪一轮, 取首条还是末条)
    suites = [(round_name, pick) for round_name in ("C", "E") for pick in args.picks]

    grid: dict[tuple[str, tuple[str, str]], dict] = {}
    for suite in suites:
        round_name, pick = suite
        cases = load_cases(pick)
        for lib_name, store in libs.items():
            ranks = []
            for _, case in cases:
                ranks.append(await rank_on(store, case[round_name], case["exp"]))
            hit5 = sum(1 for r in ranks if r and r <= 5)
            got = [r for r in ranks if r]
            grid[(lib_name, suite)] = {
                "n": len(cases),
                "hit5": hit5,
                "miss": sum(1 for r in ranks if r is None),
                "avg_rank": (sum(got) / len(got)) if got else 0.0,
            }
            print(
                f"  [{lib_name}] + [{round_name}轮·{pick}] → 进前5 {hit5}/{len(cases)} "
                f"({hit5 / len(cases) * 100:.1f}%)  未召回 {grid[(lib_name, suite)]['miss']}  "
                f"平均名次 {grid[(lib_name, suite)]['avg_rank']:.1f}",
                flush=True,
            )
        print(flush=True)

    # ---------------------------------------------------------- 汇总与判据
    print("=" * 78, flush=True)
    print(f"换库差（C库 − E库），分母 {grid[(list(libs)[0], suites[0])]['n']}", flush=True)
    print(f"  {'query 套':<16}{'C库':>8}{'E库':>8}{'差':>8}", flush=True)

    diffs = []
    for suite in suites:
        c = grid[("C库(400连续切)", suite)]["hit5"]
        e = grid[("E库(150+合并)", suite)]["hit5"]
        diffs.append(c - e)
        print(f"  {suite[0]}轮·{suite[1]:<10}{c:>8}{e:>8}{c - e:>+8}", flush=True)

    c_vals = [grid[("C库(400连续切)", s)]["hit5"] for s in suites]
    e_vals = [grid[("E库(150+合并)", s)]["hit5"] for s in suites]

    noise = max(max(c_vals) - min(c_vals), max(e_vals) - min(e_vals))
    print(flush=True)
    print(f"  换库差：{diffs}  均值 {statistics.mean(diffs):+.1f}  极差 "
          f"{max(diffs) - min(diffs)}", flush=True)
    print(f"  噪声基准（同一库内，不同 query 套之间的极差）：{noise}", flush=True)
    print(flush=True)
    print("判据（开跑前写死）：", flush=True)
    print(f"  {JUDGE_RULE}", flush=True)
    print(flush=True)

    same_sign = all(d > 0 for d in diffs) or all(d < 0 for d in diffs)
    if not same_sign:
        verdict = "② 四套不同号 ⇒ 回退不可分辨"
    elif max(diffs) - min(diffs) <= 2:
        verdict = "① 四套同号且极差 ≤ 2 ⇒ 回退稳定"
    elif noise >= abs(statistics.mean(diffs)):
        verdict = "③ 噪声 ≥ 换库差 ⇒ 信号淹没在噪声里"
    else:
        verdict = "处于 ① 与 ③ 之间：同号但离散偏大，需更多 query 套才能定"
    print(f"  ⇒ 结论：{verdict}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
