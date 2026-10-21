"""
距离阈值标定（`RELEVANCE_DISTANCE_CEILING`）

**为什么需要**：阈值 1.1 是 2026-09-25 在「整篇一个向量 / 400 字块」结构上标定的。
2026-10-04 两侧改为「细切 150 → 语义合并 → 上限 400/1000」后**块变细 3 倍**，
向量语义更集中 → **距离分布整体下移** → 原阈值可能已失效。
本脚本在**当前**块结构上重新测两组距离分布，给出新阈值的依据。

**判据来源**（`docs/decision-tracking/chunking-unify-plan.md` §6 阶段 3）：

| 组 | 是什么 | 期望 |
|---|---|---|
| 正例 | 有标准来源的样本，**标准来源那一块的距离** | 全部 < 阈值 |
| 负例 | `should_refuse` 样本，**所有块里的最小距离** | 全部 > 阈值 |

⚠️ **两条铁律**（踩过坑）：
1. **必须用 Agent 改写后的 query**，不能用金标原句 —— Agent 会自己换关键词，
   金标原句不是等价输入。3c 曾用原句验拒答，得出过**假红灯**。
2. **不能在评测集上网格搜最优阈值** —— 那是把评测集变成训练集。
   本脚本只输出**分布**，选阈值由人根据两组是否分离来决定。

**不跑 Agent 全量、不调裁判**：只跑「Agent 决策 + 一次检索」，比全量评测快得多。
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.core.logger_handler import logger  # noqa: E402
from eval.corpus_spec import EVAL_USER_ID  # noqa: E402
from eval.golden_quality import normalize_title  # noqa: E402
from eval.sampling import sample_by_kind as _sample_by_kind  # noqa: E402

GOLDEN_PATH = BACKEND / "eval" / "golden_set.json"
REPORT_PATH = BACKEND / "eval" / "calibration_report.json"

# 跑 Agent 时每条的超时（秒）。要留够「检索 → 换词 → 再检索」的余量。
AGENT_TIMEOUT = 180.0


# ---------------------------------------------------------------- 纯函数（可离线单测）

def pick_threshold(positives: list[float], negatives: list[float]) -> dict:
    """根据两组分布给阈值建议。

    ⚠️ **不做网格搜索**、不碰 Recall 指标 —— 只看两组是否分离。
    选阈值的依据是「两组之间的空隙」，不是「哪个数指标最好」。

    :param positives: 正例距离（标准来源那一块的距离）
    :param negatives: 负例距离（最小距离）
    :return: 阈值建议与依据说明
    """
    if not positives or not negatives:
        return {
            "threshold": None,
            "verdict": "数据不足",
            "reason": f"正例 {len(positives)} 条 / 负例 {len(negatives)} 条，两组都必须非空",
        }

    p_max = max(positives)
    n_min = min(negatives)
    p_med = _median(positives)
    n_med = _median(negatives)

    info = {
        "positive_count": len(positives),
        "negative_count": len(negatives),
        "positive_min": min(positives),
        "positive_median": p_med,
        "positive_max": p_max,
        "negative_min": n_min,
        "negative_median": n_med,
        "negative_max": max(negatives),
    }

    if p_max < n_min:
        # 完全分离：空隙 [p_max, n_min]，取中点，两侧余量相等
        info["gap"] = (p_max, n_min)
        info["threshold"] = round((p_max + n_min) / 2, 3)
        info["margin"] = round(n_min - p_max, 3)
        info["verdict"] = "完全分离"
        info["reason"] = (
            f"正例最大 {p_max:.3f} < 负例最小 {n_min:.3f}，中间是空隙，"
            f"取中点 {info['threshold']}，两侧余量各 {info['margin'] / 2:.3f}"
        )
        return info

    # 有重叠：只能取舍。优先保「拒答正确」（负例少误判为有结果），
    # 因为阈值放宽的代价是编造，收紧的代价是漏答。
    info["gap"] = None
    info["overlap"] = sorted([p for p in positives if p >= n_min])
    info["false_pass_at_p_max"] = sum(1 for n in negatives if n <= p_max)
    info["missed_positives"] = len(info["overlap"])
    info["threshold"] = round(p_max, 3)
    info["verdict"] = "存在重叠"
    info["reason"] = (
        f"正例最大 {p_max:.3f} ≥ 负例最小 {n_min:.3f}，两组重叠 "
        f"{info['missed_positives']} 条正例落在负例区间内。"
        f"取 p_max={p_max:.3f} 作阈值 → 负例误判「有结果」{info['false_pass_at_p_max']} 条，"
        f"代价是正例漏判 {info['missed_positives']} 条。"
        f"🔴 重叠严重时先查切分是否改坏了，别直接调阈值。"
    )
    return info


def _median(values: list[float]) -> float:
    """中位数。偶数条取中间两个的均值（与 `eval/corpus_utils.py:131` 同口径）。"""
    if not values:
        return 0.0
    return round(statistics.median(values), 4)


def describe(values: list[float]) -> dict:
    """一组距离的分位数摘要（用于报告留档）

    分位用 `statistics.quantiles(..., method="inclusive")`（线性插值），
    与直觉的「n//k 下标」在偶数/小样本时可能差一位，这里统一到标准实现。
    """
    if not values:
        return {}
    ordered = sorted(values)
    n = len(ordered)
    out = {
        "n": n,
        "min": round(ordered[0], 4),
        "max": round(ordered[-1], 4),
        "median": _median(ordered),
    }
    if n >= 4:
        # quantiles 要求至少 2 个数据点，切成 4 段取分位；n<4 时样本太少，分位无意义
        q = statistics.quantiles(ordered, n=4, method="inclusive")
        out["p25"] = round(q[0], 4)
        out["p75"] = round(q[2], 4)
    return out


def match_source_distance(
    items: list[dict], expected_titles: list[str]
) -> float | None:
    """从检索结果里找出「标准来源那一块」的距离。

    🔴 必须复用 `normalize_title` —— 知识库来源标题带 `.md` 后缀，
    不归一化会把全部知识库样本误判成「未召回」（`golden_quality.py:67-71`）。

    :param items: `_search_notes` / `_search_knowledge_base` 的返回条目
    :param expected_titles: 归一化后的标准来源标题集合
    :return: 命中的最小距离；未命中返回 None
    """
    if not expected_titles:
        return None
    expected = set(expected_titles)
    hits = [
        item["score"]
        for item in items
        if normalize_title(item.get("title") or "") in expected
    ]
    return min(hits) if hits else None


def min_distance(items: list[dict]) -> float | None:
    """一组条目里的最小距离（负例组用）"""
    scores = [item["score"] for item in items if item.get("score") is not None]
    return min(scores) if scores else None


def split_by_source(items: list[dict]) -> tuple[list[dict], list[dict]]:
    """按来源把条目分成「笔记侧」与「知识库侧」。

    🔴 **为什么要拆**（P2 根因，2026-10-20 实测 → 2026-10-21 落地）：
    `RELEVANCE_DISTANCE_CEILING` 一直是**一把尺子量两个语域**，而实测两源
    距离分布几乎不重叠 —— 同一个 query 下笔记侧 0.86~1.02、知识库侧 1.00~1.24，
    于是知识库块被系统性挤出 top5（q_046 即因此漏召回）。

    ⚠️ **来源判定必须用 `source_type`，不能用「标题有没有 `.md`」**：
    后者是 `normalize_title` 的清洗规则，不是来源标记 ——
    笔记标题也可能带 `.md`，用它会把笔记误分到知识库侧。
    条目缺 `source_type` 时按 `note_id` / `original_filename` 兜底，
    与 `build_source_item` 的判定顺序一致（见 `source_formatter.py:256-259`）。

    :param items: `_search_notes` / `_search_knowledge_base` 的返回条目
    :return: `(笔记侧条目, 知识库侧条目)`
    """
    note_side: list[dict] = []
    kb_side: list[dict] = []
    for item in items:
        source_type = item.get("source_type")
        if not source_type:
            # 与 `build_source_item` 同样的兜底顺序
            source_type = "note" if item.get("note_id") else "knowledge_base"
        (note_side if source_type == "note" else kb_side).append(item)
    return note_side, kb_side


def per_source_distance(
    items: list[dict], expected_titles: list[str]
) -> dict:
    """分别取笔记侧 / 知识库侧的标准来源距离与最小距离。

    :return: ``{side: {"positive": float|None, "negative": float|None}}``，
        side ∈ ``{"note", "kb"}``；缺失的键值为 None（表示该侧无数据）
    """
    expected = set(expected_titles or [])
    note_side, kb_side = split_by_source(items)
    out: dict = {}
    for side, group in (("note", note_side), ("kb", kb_side)):
        out[side] = {
            "positive": match_source_distance(group, list(expected)) if expected else None,
            "negative": min_distance(group),
        }
    return out


# ---------------------------------------------------------------- 真链路取距离

async def collect_distances(records: list[dict]) -> list[dict]:
    """跑真实 Agent 拿到它实际用的 query，再取该 query 下的**原始距离**。

    🔴 **两处不能省**：
    1. 用 `search_attempts` 里的 query（Agent 改写后的），**不是金标原句**。
    2. 直接调 `_search_notes` / `_search_knowledge_base` 而**不是** `search_unified`
       —— 后者内部已过 `filter_relevant`（阈值过滤），负例会被滤掉、
       分布就看不到真实边界了。

    :param records: 已选好的样本（**正负例必须都非空**，抽样见 `_sample_by_kind`）。
        本函数**不做再切片** —— 切片交给调用方，否则会静默丢掉排在后面的负例。
    :return: 每条样本的 {id, kind, query, positive_distance, negative_distance}
    """
    from langchain_core.messages import HumanMessage

    from app.agent.agent import agent_factory
    from app.agent.agent_tools import set_current_user_id
    from app.rag.knowledge_search import _recall_k, _search_knowledge_base, _search_notes
    from eval.trace import extract_run_trace

    agent = agent_factory.create_agent()
    recall_k = _recall_k(5)
    out: list[dict] = []

    for index, record in enumerate(records, start=1):
        record_id = record.get("id")
        kind = "negative" if record.get("should_refuse") else "positive"
        raw_titles = [
            normalize_title(t)
            for t in (record.get("ground_truth_titles") or [])
            if t
        ]

        # 只对「有标准来源」和「应拒答」两类取距离；
        # 其余（工具型 / 管理型）没有检索语义，跳过。
        if kind == "positive" and not raw_titles:
            continue

        set_current_user_id(EVAL_USER_ID)
        logger.info(f"[标定] ({index}/{len(records)}) {record_id} · {record['query'][:40]}")
        try:
            response = await asyncio.wait_for(
                agent.ainvoke({"messages": [HumanMessage(record["query"])]}),
                timeout=AGENT_TIMEOUT,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(f"[标定] {record_id} Agent 调用失败：{exc}")
            out.append({
                "id": record_id, "kind": kind, "error": f"agent_failed: {exc}",
                "query": None, "positive_distance": None, "negative_distance": None,
            })
            continue

        trace = extract_run_trace(response.get("messages", []))
        queries = [a["query"] for a in trace.get("search_attempts", []) if a.get("query")]
        if not queries:
            # Agent 没调检索（纯管理类）→ 负例组不适用，正例组说明工具选错了
            out.append({
                "id": record_id, "kind": kind, "error": "no_search_attempt",
                "query": None, "positive_distance": None, "negative_distance": None,
            })
            continue

        # 只用**第一次**检索的 query —— 换词重试后的 query 语义已偏移，
        # 拿它标定会把「Agent 的检索策略」混进「块结构对距离分布的影响」。
        query = queries[0]

        notes = await _search_notes(EVAL_USER_ID, query, recall_k)
        kb = await _search_knowledge_base(EVAL_USER_ID, query, recall_k)
        items = list(notes) + list(kb)

        entry = {
            "id": record_id,
            "kind": kind,
            "query": query,
            "attempts": len(queries),
            "candidate_count": len(items),
            "positive_distance": match_source_distance(items, raw_titles) if raw_titles else None,
            "negative_distance": min_distance(items),
        }
        # ---- 分源（P2 根因）：同一 query 下两源各自的正例距/ 最小距 ----
        # ⚠️ 保留上面的合并口径不动 —— 报告里的既有数字仍按「融合池」算，
        # 分源数据是**新增维度**，不替换旧口径，避免历史报告无法对照。
        per_src = per_source_distance(items, raw_titles)
        entry["per_source"] = per_src
        for side, dists in per_src.items():
            logger.info(
                f"[标定] {record_id} {side} 侧"
                f" 正例距={dists['positive']} 最小距={dists['negative']}"
            )
        out.append(entry)
        logger.info(
            f"[标定] {record_id} query=「{query[:30]}」候选 {len(items)} 条"
            f" 正例距={entry['positive_distance']} 最小距={entry['negative_distance']}"
        )

    return out


# ---------------------------------------------------------------- 入口

def _check_composition(rows: list[dict]) -> None:
    """跑完先验样本构成：两类样本都在，才谈得上「两组是否分离」。

    🔴 曾两次因抽样把负例丢掉（`--limit` 按原顺序取前 N 条 + 二次切片），
    而表现只是「负例组无数据」—— 看不出是 bug 还是真没数据。
    """
    if not rows:
        raise RuntimeError("没有任何样本被处理，请检查金标路径与抽样参数")

    negatives = [r for r in rows if r["kind"] == "negative"]
    positives = [r for r in rows if r["kind"] == "positive"]
    if not negatives:
        raise RuntimeError(
            f"负例样本 0 条（正例 {len(positives)} 条）—— 无法标定。"
            "阈值要卡在两组之间，只有一组不成立。检查抽样是否漏掉 should_refuse 的样本"
        )
    failed = [r["id"] for r in rows if r.get("error")]
    if failed:
        logger.warning(
            f"[标定] 有 {len(failed)} 条样本未取到距离（{', '.join(failed[:8])}"
            f"{'...' if len(failed) > 8 else ''}），不计入分布"
        )


def summarize_per_source(rows: list[dict]) -> dict:
    """把 `rows` 的 `per_source` 汇总成分源分布 + 分源阈值建议。

    🔴 **分源口径下正例可能为空**：一条样本只有一个标准来源，
    它要么在笔记侧、要么在知识库侧 ⇒ 任一源的正例组都会比合并口径少。
    这是**预期**，不是采样出错 —— 所以任一源数据不足时只标「数据不足」，
    不用它覆盖已有阈值（宁可不改，也不要用一个样本量不足的数去调拒答）。

    ⚠️ **分源不是「各自独立拒答」**：召回是两源合并后取 top-k，
    拒答判定是「**任一**源有相关命中就不拒答」。分源阈值只应**放宽**
    偏严的那一侧（知识库），**不得收紧**笔记侧 —— 收紧笔记侧会让
    原本能答的题变成拒答，是净损失。
    """
    out: dict = {"note": {}, "kb": {}}
    for side in ("note", "kb"):
        positives = [
            r["per_source"][side]["positive"]
            for r in rows
            if (r.get("per_source") or {}).get(side, {}).get("positive") is not None
        ]
        negatives = [
            r["per_source"][side]["negative"]
            for r in rows
            if r.get("kind") == "negative"
            and (r.get("per_source") or {}).get(side, {}).get("negative") is not None
        ]
        out[side] = {
            "positive_distribution": describe(positives),
            "negative_distribution": describe(negatives),
            "suggestion": pick_threshold(positives, negatives),
        }
    return out


async def main(limit: int | None, dump: str | None) -> None:
    from eval.bootstrap import ensure_initialized, preflight_search

    init_info = await ensure_initialized(need_reranker=False)
    logger.info(f"[标定] 初始化完成：{init_info}")

    # 🔴 **检索链路预检**（2026-10-21 事故后加）：
    # 上一次标定跑了 26 分钟，产出却全是被污染的距离数据 ——
    # 起因是运行中的进程 import 了半成品模块，`search_unified` 全程 NameError，
    # 而表面现象只是日志里一片「统一知识检索失败」，**没有任何一层报警**。
    # 预检失败宁可启动即崩，也不要产出废数据。
    preflight = await preflight_search(EVAL_USER_ID)
    logger.info(f"[标定] 检索链路预检通过：{preflight}")

    records = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    if limit:
        # 🔴 必须**按类别各取 N 条**，不能取金标前 N 条 ——
        # `should_refuse` 的 8 条（q_074~q_081）集中在数组尾部，
        # 按原顺序取前 N 条永远取不到负例 → 冒烟验不到「两组是否分离」这个核心逻辑。
        records = _sample_by_kind(records, limit)
    logger.info(f"[标定] 参与标定的样本 {len(records)} 条，开始取距离（不跑裁判、不算指标）")

    started = time.time()
    rows = await collect_distances(records)

    # 🔴 先检查样本构成再统计 —— 否则「负例被静默丢掉」会一路走到最后，
    # 只表现为「负例组无数据」，看不出是抽样出了问题还是真没数据。
    _check_composition(rows)

    positives = [r["positive_distance"] for r in rows
                 if r.get("positive_distance") is not None]
    # 负例组只取「Agent 确实调了检索」的样本；没调的不构成距离证据
    negatives = [r["negative_distance"] for r in rows
                 if r["kind"] == "negative" and r.get("negative_distance") is not None]

    suggestion = pick_threshold(positives, negatives)
    # 从真实常量读，而不是硬编码 1.1 —— 硬编码会在阈值变更后静默说谎，
    # 报告里「当前代码里的阈值」这一行恰恰是用来对照的。
    try:
        from app.rag.source_formatter import RELEVANCE_DISTANCE_CEILING as _current

        current_threshold = _current
    except Exception:  # pragma: no cover - 常量不可导入时不影响标定主流程
        current_threshold = None
    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_sec": round(time.time() - started, 1),
        "current_threshold": current_threshold,
        "positive_distribution": describe(positives),
        "negative_distribution": describe(negatives),
        "suggestion": suggestion,
        "per_source": summarize_per_source(rows),
        "rows": rows,
    }

    GOLDEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    _print_report(report, dump)


# `_sample_by_kind` 已抽到 `eval/sampling.py`（run_eval 的 `--limit` 也要用同一套，
# 避免「取前 N 条」把尾部的负例丢掉 —— 那个坑两边各踩过一次）。

def _print_report(report: dict, dump: str | None) -> None:
    pos = report["positive_distribution"]
    neg = report["negative_distribution"]
    sg = report["suggestion"]

    print("\n" + "=" * 68)
    print("距离阈值标定报告")
    print("=" * 68)
    print(f"生成时间：{report['generated_at']}   耗时 {report['elapsed_sec']}s")
    print(f"当前代码里的阈值：{report['current_threshold']}")
    print()

    def row(name, d):
        if not d:
            print(f"  {name:<8} （无数据）")
            return
        parts = [f"n={d['n']}", f"min {d['min']:.3f}", f"中位 {d['median']:.3f}"]
        if "p25" in d:
            parts.insert(2, f"p25 {d['p25']:.3f}")
        if "p75" in d:
            parts.append(f"p75 {d['p75']:.3f}")
        parts.append(f"max {d['max']:.3f}")
        print(f"  {name:<8} " + " / ".join(parts))

    print("【正例】标准来源那一块的距离（应 < 阈值）")
    row("正例", pos)
    print()
    print("【负例】应拒答样本的最小距离（应 > 阈值）")
    row("负例", neg)
    print()
    print("-" * 68)
    print(f"判定：{sg['verdict']}")
    print(f"建议阈值：{sg['threshold']}")
    print(f"依据：{sg['reason']}")
    if sg.get("gap"):
        print(f"空隙区间：[{sg['gap'][0]:.3f}, {sg['gap'][1]:.3f}]")
    print("-" * 68)

    # ---- 分源（P2）----
    ps = report.get("per_source") or {}
    if ps:
        print("【分源】同一query 下两源的距离分布（P2 根因）")
        for side, label in (("note", "笔记侧"), ("kb", "知识库侧")):
            seg = ps.get(side) or {}
            pos_d = seg.get("positive_distribution") or {}
            neg_d = seg.get("negative_distribution") or {}
            s = seg.get("suggestion") or {}
            print(f"  ── {label} ──")
            if pos_d:
                row("正例", pos_d)
            else:
                print("  正例（无数据）")
            if neg_d:
                row("负例", neg_d)
            else:
                print("  负例（无数据）")
            print(f"    判定 {s.get('verdict')} / 建议阈值 {s.get('threshold')}")
        print("-" * 68)

    print(f"明细已写入：{REPORT_PATH}")
    if dump:
        _dump_rows(report["rows"])
    print()


def _dump_rows(rows: list[dict]) -> None:
    """逐条打印 query 与距离。

    🔴 人工核对这一环不能省：标定结论完全建立在「Agent 实际用了什么 query」
    之上。若某条正例的 Agent 改写跑偏（搜的根本不是那篇），它的距离会虚高，
    把阈值往错误方向推 —— 而这种错误在看数字时完全看不出来。
    """
    print("-" * 68)
    print("逐条明细（核对重点：正例的 query 是否真的在搜那篇笔记）")
    print("-" * 68)
    for row in rows:
        if row.get("error"):
            print(f"  {row['id']:<8} [{row['kind']:<8}] ⚠ {row['error']}")
            continue
        if row["kind"] == "positive":
            distance = row.get("positive_distance")
            label = "正例距" if distance is not None else "未命中"
        else:
            distance = row.get("negative_distance")
            label = "最小距" if distance is not None else "无候选"
        shown = f"{distance:.3f}" if distance is not None else "—"
        print(f"  {row['id']:<8} [{row['kind']:<8}] {label} {shown:>6}  "
              f"候选 {row.get('candidate_count', 0):>2} 条  「{(row.get('query') or '')[:34]}」")
    print("-" * 68)


def main_sync() -> None:
    parser = argparse.ArgumentParser(description="标定距离阈值 RELEVANCE_DISTANCE_CEILING")
    parser.add_argument("--limit", type=int, default=None,
                        help="冒烟：正例与负例**各取 N 条**（不是取前 N 条）")
    parser.add_argument("--dump", action="store_true",
                        help="打印每条样本的 query 与距离明细")
    args = parser.parse_args()
    asyncio.run(main(args.limit, args.dump))


if __name__ == "__main__":
    main_sync()
