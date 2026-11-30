"""
评测运行器

逐条问题走**真实 Agent**（真模型、真检索、真工具），捕获完整轨迹后计算指标。

用法：
    python -m eval.run_eval --limit 3     # 冒烟：只跑前 3 条，验证链路
    python -m eval.run_eval               # 全量（真模型真检索，约 4 分钟）
    python -m eval.run_eval --rejudge     # 不重跑 Agent，只用已有轨迹重算 Layer 2

产出：
    eval/report.json  结构化明细（含每条样本的轨迹，便于复盘）
    eval/report.md    可读报告

--rejudge 的用途：指标口径调整（如裁判判定范围修正）后复算，
不必再花几分钟跑一次不可复现的 Agent 调用；也不会加载 torch，规避页面文件问题。
"""

# 🔴 **必须在任何重 import 之前**采集内存基线（2026-10-15）
#
# `import langchain_text_splitters`（本文件顶部经eval.trace → knowledge_search →
# note_chunker 间接引入）会连带拉入 1197 个 torch 子模块、约 0.8GB。
# 若等main() 里调precheck 时才测，拿到的已是「扣掉这0.8GB 后」的余额
# ⇒ 一台物理可用 3.78GB 的够用机器会被误判成内存不足（实测稳定复现）。
#
# 因此这里抢在任何业务 import 之前先把「进程刚起来时」的读数存下来，
# 判定时以基线与当前中物理可用更大者为准（见 eval/precheck.py: judge_memory）。
# ⚠️ 只修正「自身开销」造成的误判，**不放宽真实阈值**：基线本身不够照样拦。
_BASELINE_MEMORY = None
try:
    import ctypes as _ctypes

    class _MemoryStatusEx(_ctypes.Structure):
        """Windows GlobalMemoryStatusEx 结构（wmic / PowerShell 在本环境均不可用）"""

        _fields_ = [
            ("dwLength", _ctypes.c_ulong),
            ("dwMemoryLoad", _ctypes.c_ulong),
            ("ullTotalPhys", _ctypes.c_ulonglong),
            ("ullAvailPhys", _ctypes.c_ulonglong),
            ("ullTotalPageFile", _ctypes.c_ulonglong),
            ("ullAvailPageFile", _ctypes.c_ulonglong),
            ("ullTotalVirtual", _ctypes.c_ulonglong),
            ("ullAvailVirtual", _ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", _ctypes.c_ulonglong),
        ]

    _st = _MemoryStatusEx()
    _st.dwLength = _ctypes.sizeof(_MemoryStatusEx)
    if _ctypes.windll.kernel32.GlobalMemoryStatusEx(_ctypes.byref(_st)):
        _gib = 2 ** 30
        _BASELINE_MEMORY = {
            "total_phys_gb": _st.ullTotalPhys / _gib,
            "avail_phys_gb": _st.ullAvailPhys / _gib,
            "total_commit_gb": _st.ullTotalPageFile / _gib,
            "avail_commit_gb": _st.ullAvailPageFile / _gib,
            "load_pct": _st.dwMemoryLoad,
        }
except Exception:  # noqa: BLE001 —— 取不到基线不影响运行，判定退回当前读数
    _BASELINE_MEMORY = None

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage

from app.core.logger_handler import logger
from eval.bootstrap import ensure_initialized, preflight_search
from eval.corpus_spec import EVAL_USER_ID
from eval.judge import (
    attach_full_text,
    build_judge_model,
    judge_citations,
    judge_coverage,
    summarize_judgement,
    vote_coverage,
)
from eval.key_points import load_key_points
from eval.metrics import (
    FAILURE_TYPES,
    LAYER4_DIFFICULTIES,
    cited_in_range,
    is_enumeration_question,
    summarize_failures,
    summarize_latency,
    summarize_layer1,
    summarize_layer2,
    summarize_reference_ambiguity,
    summary_layer4,
    summary_layer_retrieval,
)
from eval.post_cleanup import purge_created_notes
from eval.precheck import run_precheck
from eval.report_io import archive_report, compare_comparability, config_fingerprint
from eval.sampling import assert_both_kinds, sample_by_kind
from eval.timing import TimingCallback
from eval.trace import extract_run_trace

load_dotenv()

GOLDEN_PATH = Path(__file__).parent / "golden_set.json"
REPORT_JSON = Path(__file__).parent / "report.json"
REPORT_MD = Path(__file__).parent / "report.md"
HISTORY_DIR = Path(__file__).parent / "_history"

# 裁判失败率超过它 → 报告里标「L3 不可信」（见 judge_health）
JUDGE_FAILURE_ALERT_RATIO = 0.2

# 金标标题在库里的覆盖率低于它 → 告警（重灌后金标可能已过期）
GOLDEN_COVERAGE_WARN_RATIO = 0.95

# 单条问题的超时。Agent 可能要「检索→换词→取全文→作答」多轮，给足时间
PER_QUERY_TIMEOUT = 180.0


async def run_one(agent, record: dict) -> dict:
    """
    跑单条样本并回填轨迹

    单条失败不影响整轮：记下错误继续跑，失败样本会被指标函数排除在分母外。
    """
    from app.agent.agent_tools import set_current_user_id

    result = {**record}
    set_current_user_id(EVAL_USER_ID)

    # 耗时插桩：只观测，不改被测行为（仍是一次 ainvoke）
    timing = TimingCallback()
    start = time.time()
    try:
        response = await asyncio.wait_for(
            agent.ainvoke(
                {"messages": [HumanMessage(record["query"])]},
                config={"callbacks": [timing]},
            ),
            timeout=PER_QUERY_TIMEOUT,
        )
        trace = extract_run_trace(response.get("messages", []))
        result.update(trace)
        result["source_count"] = len(trace["sources"])
    except Exception as e:
        logger.error(f"【评测】{record['id']} 执行失败: {e}")
        result["error"] = f"{type(e).__name__}: {e}"
        result.setdefault("tools_called", [])
        result.setdefault("search_attempts", [])
        result.setdefault("sources", [])
        result.setdefault("answer", "")
        result.setdefault("tokens", {"input": 0, "output": 0})
        result["source_count"] = 0

    result["latency"] = round(time.time() - start, 1)
    result["latency_detail"] = timing.summary()
    logger.info(
        f"【评测】{record['id']} [{record['difficulty']}] "
        f"工具={result['tools_called']} 来源={result['source_count']} 耗时={result['latency']}s "
        f"token={result.get('tokens', {}).get('input', 0)}+{result.get('tokens', {}).get('output', 0)}"
    )
    return result


async def judge_record(judge_model, record: dict, use_full_text: bool = False) -> dict | None:
    """
    对单条记录做引用判定

    只有「回答里实际出现且在来源范围内」的编号才送裁判；
    编号越界（硬幻觉）由 layer2_auto 确定性统计，不在此处重复。
    判定结果带上 id，避免只看位置对齐时出现错配。

    :param judge_model: 裁判模型（异源，见 judge.build_judge_model），
                        与上面跑 Agent 用的模型必须是两个不同的实例
    :param use_full_text: True 则按 source_id 取原文全文再判（修正「裁判只看得到
                          前 200 字」的口径缺陷，见 judge.attach_full_text）。
                          False 沿用一级检索片段 snippet。
    """
    if record.get("error") or not record.get("answer"):
        return None

    source_count = record.get("source_count")
    if source_count is None:
        source_count = len(record.get("sources") or [])
    judgeable = cited_in_range(record["answer"], source_count)

    sources = record.get("sources") or []
    if use_full_text:
        sources = await attach_full_text(sources, EVAL_USER_ID)

    judged = await judge_citations(
        judge_model, record["query"], record["answer"], sources, judgeable,
        use_full_text=use_full_text,
    )
    if judged is None:
        return None
    return {"id": record["id"], **judged}


# 裁判进度日志间隔（每 N 条一次）。
# 🔴 2026-10-05：原先全程**零输出**，外面无法区分「正在安静地串行跑」和「真的卡死」——
# 复算就因此被当成卡死误杀过一次（实为正常跑，只是慢且无声）。
# 取 1（每条都报）：单条最慢 50s+，间隔一大就又要等几分钟才知道死活。
JUDGE_PROGRESS_EVERY = 1

# 🔴 **Layer 4 判定的投票次数**（2026-10-21）
#
# 实测：同一份 prompt、同一批数据**连跑两次**，判定就有 3/11 条样本不一致，
# 覆盖率从 66.67% 掉到 58.33%（**±8.33pt**）——
# **判定方差 ≈ 全部 prompt 调整带来的收益（+12.5pt）**。
# 在这种方差下比较方案等于在噪声里挑结果。
#
# ⇒ 判 N 次取**要点级多数**（self-consistency），把方差压下去。
# 3 票：多数阈值 = 2；成本约 3 倍（L4 只判 ~18 条，每次约 1 秒，可接受）。
# 设为 1 即退回单次判定（旧行为）。
LAYER4_JUDGE_VOTES = 3


async def _judge_all(judge_model, records: list[dict]) -> tuple[list, list]:
    """
    跑两版裁判：一级片段版（snippet）与全文版（full text）

    双版并报是刻意的（D8）：全文变长后更容易「找到」支持，
    **支持率上升不全是好事** —— 只报全文会掩盖这一点，两个数并列才看得出差异。

    :return: (judgements_snippet, judgements_full)
    """
    snippet = await _judge_pass(judge_model, records, use_full_text=False)
    full = await _judge_pass(judge_model, records, use_full_text=True)
    return snippet, full


async def _judge_pass(judge_model, records: list[dict], use_full_text: bool) -> list:
    """
    跑一遍裁判，并**逐条打进度**。

    串行执行，单条最慢可达 50s+（官方端点关不掉思考）→ 没有进度输出时，
    「在跑」和「卡死」从外面看一模一样。
    """
    label = "全文" if use_full_text else "片段"
    out: list = []
    judged = failed = 0
    for index, record in enumerate(records, start=1):
        got = await judge_record(judge_model, record, use_full_text=use_full_text)
        out.append(got)
        if got is None:
            failed += 1
        else:
            judged += 1
        if index % JUDGE_PROGRESS_EVERY == 0 or index == len(records):
            logger.info(
                f"【裁判】{label}口径 {index}/{len(records)}（已判 {judged}，空 {failed}）"
            )
    return out


async def judge_coverage_record(judge_model, record: dict, key_points: dict) -> dict | None:
    """
    对单条记录做 Layer 4 要点覆盖判定

    🔴 **只对 medium / hard / multi_source 判定**，理由见
    `metrics.LAYER4_DIFFICULTIES`：`simple` 是定位型（问「我那篇笔记在哪」），
    正确答案是**位置**而不是内容，拿要点去卡必然 0 分 —— 那是口径造的假阴性。

    ⚠️ 这里**不**排除 `gold_ambiguity`：那些样本同样要判定并写进 `coverage`，
    否则 `summary_layer4` 的 `unjudged_records` 会把「主动排除」误报成「裁判失败」。
    口径上的排除统一在 `summary_layer4` 里做，且排除条数会被显式输出。

    :param key_points: `{title: [要点, ...]}`，来自 `eval/key_points.py`
    :return: 覆盖度结果；不参与判定或调用失败返回 None
    """
    if record.get("error") or not record.get("answer"):
        return None
    if record.get("difficulty") not in LAYER4_DIFFICULTIES:
        return None

    # 🔴 **枚举/清单型问题要在判定之前就跳过**（不能等到汇总层）。
    #
    # 实测踩过：这些题（「骑行相关的记录有哪几篇」）问的是「一份清单」，
    # 而单篇要点集里一条都对不上，于是被标成 `focus_miss` ——
    # 既白花一次裁判调用，**原因也记错了**（不是粒度缺口，是问题类型）。
    #汇总层虽也会排除枚举型，但到那时它们已经以 focus_miss 的身份留在报告里，
    # 让人以为「10 条样本的要点集有缺口」，实际是6 条枚举 + 4 条真缺口。
    if is_enumeration_question(record):
        record["enumeration_excluded"] = True
        logger.info(
            f"【Layer4】{record.get('id')} 是枚举/清单型问题，跳过覆盖度判定"
        )
        return None

    title = record.get("ground_truth_title")
    points = key_points.get(title) if title else None
    if not points:
        # 金标篇目没有要点 → 无法判定。要显式跳过而不是让裁判空判，
        # 空判会被 align_coverage 算成「全部 missed」，制造一个假的 0 分。
        logger.warning(
            f"【Layer4】{record.get('id')} 的金标《{title}》没有要点，跳过覆盖度判定"
        )
        return None

    # 🔴 **粒度对齐：把要点全集裁成本次提问真正关心的子集**。
    #
    # 不裁的话分母是「整篇要点数」，而一次提问通常只问其中一个侧面 ——
    # 首轮 Layer 4 的 34.1% 就是这么来的：数字测的不是答案质量，
    # 而是「提问的侧面有没有被提炼成要点」。详见 `eval/focus_points` 模块文档。
    #
    # ⚠️ 裁剪只动**分母**（判哪些要点），不改动判定标准本身。
    # 三种情况分别处理，**每一种都显式记账**，不做静默回退：
    #   · focus 缺失（还没建表）→ 标focus_missing，用全集但注明口径
    #   · focus 为空（问的是要点集没覆盖的内容）→ 标 focus_miss，**返回 None**
    #   · focus 越界（表与要点集对不上）→ 视为缺失，走上面第一条
    scoped_points, focus_meta = _scoped_points(record, points)

    if scoped_points is None:
        # 🔴 focus_miss **不是一种情况，是三种**，处置完全不同：
        #
        #   ① Agent 如实回答「资料里没有记录这件事」→这是**正确行为**
        #      （与Layer 1 的正确拒答同源）。拿要点去卡它必然 0 分，
        #      等于惩罚「诚实」。必须单独标记，不能混进分母缺口。
        #   ② 回答引用的是**另一篇**的内容→ 金标指向的篇目与答案不符，
        #      属于检索/金标层面的问题，Layer 4 判不了。
        #   ③ 真的问的是内容但要点集没覆盖 → 要点集需要补，是真缺陷。
        #
        # 混在一个 `focus_miss` 里，报告就会把「Agent 做对了」和
        # 「要点集有缺口」显示成同一个数字，读者无法判断该修哪一侧。
        reason = _classify_focus_miss(record)
        logger.warning(
            f"【Layer4】{record.get('id')} 提问与要点集无交集"
            f"（{reason}），标记 focus_miss，不计入分母"
        )
        # 必须显式打标记而不是直接返回 None：`coverage is None` 在
        # `summary_layer4` 里表示「裁判没判出来」，把focus_miss 混进去会让
        # 分母缺口看起来像裁判故障 —— 而这两件事的处理方式完全不同
        # （一个要查 API 额度，一个要回去补要点或改金标）。
        record["focus_miss"] = True
        record["focus_miss_reason"] = reason
        return None

    # 🔴 **多次判定 + 要点级多数投票**（2026-10-21 实测）：
    # 同一份 prompt 连跑两次，判定就有 3/11 条样本不一致，覆盖率波动 8.33pt
    # —— 方差 ≈ 全部 prompt 调整的收益。在这种方差下比较方案等于在噪声里挑。
    # ⇒ 判 N 次取多数（self-consistency），并把**分歧率**记进结果 ——
    # 分歧率是「这个指标有多可信」的直接度量，必须能被看到。
    runs: list[dict] = []
    for _ in range(max(1, LAYER4_JUDGE_VOTES)):
        one = await judge_coverage(
            judge_model, record["query"], record["answer"], scoped_points
        )
        if one is None:
            break
        runs.append(one)

    if not runs:
        return None

    voted = vote_coverage(runs, len(scoped_points))
    judged = {
        "covered": voted["covered"],
        "missed": voted["missed"],
    }

    # 🔴 **编号要映射回全集**：判定用的是子集，`covered`/`missed` 是子集内的
    # 局部编号，直接带出去会让人以为「第 2 条没答到」而实际是全集第 4 条。
    # `focus_index_map` 记录局部编号 → 全集编号的对应关系。
    to_global = focus_meta["index_map"]

    # 把漏掉的要点原文带出来，报告里能直接看出「漏了什么」而不只是「漏了几个」
    missed_points = [
        scoped_points[i - 1]["point"]
        for i in judged["missed"]
        if 1 <= i <= len(scoped_points)
    ]

    return {
        "id": record["id"],
        # ⚠️ `covered` / `missed` 是**要点编号列表**（与judge.align_coverage 同构），
        # 而 `covered_count` 才是数量。两者必须并存且命名区分：
        # 曾经只存编号、汇总时当数量用，直接 TypeError 崩掉整个复算。
        # 存的是**全集编号**，与 `missed_points` 的下标口径一致。
        "covered": sorted(to_global[i] for i in judged["covered"]),
        "missed": sorted(to_global[i] for i in judged["missed"]),
        "covered_count": len(judged["covered"]),
        "missed_count": len(judged["missed"]),
        # 分母是**裁剪后的子集大小**，不是整篇要点数
        "total": len(scoped_points),
        "coverage_rate": (len(judged["covered"]) / len(scoped_points)) if scoped_points else 0.0,
        "missed_points": missed_points,
        # ---- 投票留痕：分歧率是「这个指标有多可信」的直接度量 ----
        "judge_votes": voted["votes"],
        "judge_runs": voted["runs"],
        "judge_disputed": sorted(to_global[i] for i in voted["disputed"] if i in to_global),
        "judge_disagreement_rate": voted["disagreement_rate"],
        # ---- 粒度对齐留痕：这三个字段让「分母为什么是这个数」可追溯 ----
        "focus_total": len(points),
        "focus_ids": sorted(to_global[i] for i in to_global),
        "scope": focus_meta["scope"],
        "granularity_note": focus_meta["note"],
    }


def _classify_focus_miss(record: dict) -> str:
    """
    给 focus_miss 归类（**纯本地判定，零 API 成本**）

    focus_miss 只说明「提问与该篇要点集无交集」，但成因有别，
    而三种成因要**修的地方完全不同**：

    - `correct_refusal`：Agent 如实说「资料里没记录这件事」。
      这是**该表扬的行为**，不是缺陷 —— 与 Layer 1 的正确拒答同源。
      判据用 `metrics.has_refusal_language`，与拒答指标同一套措辞表。
    - `cross_document`：回答里引用了**别的篇目**。
      说明金标指向的篇目与实际答案来源不符，属检索/金标层面的问题，
      Layer 4 判不了（判了只会得出「漏了全部要点」的假0 分）。
    - `key_point_gap`：问的确实是本篇内容，只是要点集没覆盖那个侧面。
      这才是**真缺陷**，要回去补要点。

    ⚠️ 归类顺序有讲究：先看拒答措辞。回答可能既说「没记录」又补了
    相近做法（q_046 就是这样），那种情况属于正确拒答而非缺口 ——
    所以必须在判 cross_document 之前判掉。
    """
    from eval.metrics import has_refusal_language

    answer = record.get("answer") or ""

    if has_refusal_language(answer):
        return "correct_refusal"

    # 答案里引用了金标篇目之外的篇目 → 答的不是这一篇
    cited = {
        s.get("title") or ""
        for s in (record.get("sources") or [])
        if s.get("title")
    }
    gold = record.get("ground_truth_title")
    others = [t for t in cited if t and t != gold]
    if others:
        return "cross_document"

    return "key_point_gap"


def _scoped_points(record: dict, points: list[dict]) -> tuple[list[dict] | None, dict]:
    """
    按focus 裁剪要点集

    :param record: 评测记录（提供 id 与 query）
    :param points: 该篇的要点全集
    :return: `(裁剪后的要点子集, 留痕信息)`；要点子集为 None 表示 focus_miss
    """
    from eval.focus_points import resolve_focus

    sample_id = record.get("id")
    query = record.get("query") or ""

    entry = resolve_focus(sample_id, query, points)

    if entry is None:
        return points, {
            "scope": "full",
            "index_map": {i: i for i in range(1, len(points) + 1)},
            "note": "未找到可用的粒度对齐结果，分母为整篇要点数",
        }

    focus = [i for i in (entry.get("focus") or []) if 1 <= i <= len(points)]
    if not focus:
        # 🔴 **「本来就没有 focus」与「focus 全被越界过滤掉」必须分开处理**。
        #
        # 越界说明要点集被重新提炼过（编号变了），而 focus 表还没跟着重算 ——
        # 这是**缓存过期**，该退回全集重算，不是「提问与要点集无交集」。
        # 两者混为一谈的后果很具体：缓存一过期，样本就会被静默踢出分母，
        # 而指标看起来一切正常。
        raw_focus = entry.get("focus") or []
        if raw_focus:
            logger.warning(
                f"【Layer4】{sample_id} 的 focus 编号 {raw_focus} 全部越界"
                f"（要点集可能已重新提炼），按整篇分母处理"
            )
            return points, {
                "scope": "full",
                "index_map": {i: i for i in range(1, len(points) + 1)},
                "note": f"focus 编号越界（{raw_focus}），已退回整篇分母，请重跑 build_focus_map",
            }

        # 空 = 提问与要点集无交集。这是**合法结论**，退回全集就等于把
        # 粒度错配又请回来，而且没人看得见 —— 所以返回 None 让上层记账。
        return None, {
            "scope": "miss",
            "index_map": {},
            "note": "提问与该篇要点集无交集，不计入分母",
        }

    return (
        [points[i - 1] for i in focus],
        {
            "scope": "focus",
            "index_map": {local: global_i for local, global_i in enumerate(focus, 1)},
            "note": "",
        },
    )


async def _judge_coverage_all(judge_model, records: list[dict]) -> dict[str, dict]:
    """
    跑 Layer 4 覆盖度判定，把结果按 id 索引回写到 record 的 `coverage` 字段

    **就地回写**而不是另返列表：`summary_layer4` 直接读 `record['coverage']`，
    这样它与 Layer 2/3 读同一份 records，不存在两份数据对不齐的风险
    （上轮 `--rejudge` 静默失效就是两份数据不同步造成的）。
    """
    key_points = load_key_points()
    if not key_points:
        logger.warning("【Layer4】要点集为空，跳过覆盖度判定（先跑 eval.build_key_points）")
        return {}

    pool = [
        r for r in records
        if r.get("difficulty") in LAYER4_DIFFICULTIES and not r.get("error")
    ]
    if not pool:
        return {}

    ok = failed = 0
    for index, record in enumerate(pool, start=1):
        result = await judge_coverage_record(judge_model, record, key_points)
        if result is None:
            failed += 1
        else:
            record["coverage"] = result
            ok += 1
        if index % JUDGE_PROGRESS_EVERY == 0 or index == len(pool):
            logger.info(
                f"【Layer4】覆盖度判定 {index}/{len(pool)}（已判 {ok}，跳过 {failed}）"
            )
    return {r["id"]: r["coverage"] for r in pool if r.get("coverage")}


def _context_chars() -> dict:
    """
    上下文占用（字符数，不是 token）

    工具 description 全部常驻 system prompt —— 工具从 8 个涨到 20 个之后这块
    大概翻倍，同时吃成本和首字延迟，但此前从未量过。用字符数而非 token，
    是因为不同 provider 的 tokenizer 不一致；字符数至少反映**变化趋势**。
    """
    try:
        from app.agent.agent import agent_factory

        tools = agent_factory._get_default_tools()
        schema = json.dumps(
            [{"name": t.name, "description": t.description} for t in tools],
            ensure_ascii=False,
        )
        prompt = agent_factory.default_system_prompt or ""
        return {
            "system_prompt": len(prompt),
            "tools_schema": len(schema),
            "tool_count": len(tools),
        }
    except Exception as e:  # 取不到不该让整轮评测失败
        logger.warning(f"【评测】上下文占用统计失败: {e}")
        return {}


def _model_meta() -> dict:
    """
    记录本轮实际使用的模型与开关

    换模型后旧报告不可比（`eval-plan.md` 的口径），所以模型名必须落进报告留痕，
    否则事后无法判断某份 report.json 是哪套配置跑出来的。
    """
    return {
        "llm_type": os.getenv("LLM_TYPE", "ALIYUN"),
        "agent_model": os.getenv("CHAT_MODEL") or os.getenv("CHAT_MODEL_NAME"),
        "agent_thinking": os.getenv("CHAT_ENABLE_THINKING", "true"),
        "judge_model": os.getenv("JUDGE_MODEL"),
        "judge_thinking": os.getenv("JUDGE_ENABLE_THINKING", "false"),
        "judge_max_tokens": os.getenv("JUDGE_MAX_TOKENS"),
    }


def judge_health(layer2_judge: dict, layer2_judge_full: dict) -> dict:
    """
    裁判健康度：失败率超阈值就标记「L3 不可信」。

    🔴 2026-10-05 实测：裁判额度耗尽（111 次 `402 Insufficient Balance`），
    脚本**照常输出支持率数字**（56.1% 是在 49/99 条上算出来的），没有任何告警 ——
    极易被误读成真实结果。这个函数把它显式标出来。
    """
    health = {"alert_ratio": JUDGE_FAILURE_ALERT_RATIO, "untrusted": False, "detail": {}}
    for name, summary in (("snippet", layer2_judge), ("full", layer2_judge_full)):
        judged = summary.get("judged_records", 0)
        unjudged = summary.get("unjudged_records", 0)
        total = judged + unjudged
        ratio = unjudged / total if total else 0.0
        health["detail"][name] = {
            "judged": judged,
            "unjudged": unjudged,
            "failure_ratio": round(ratio, 4),
        }
        if ratio > JUDGE_FAILURE_ALERT_RATIO:
            health["untrusted"] = True
    if health["untrusted"]:
        health["message"] = (
            f"🔴 L3（引用准确性）不可信：裁判失败率超过 {JUDGE_FAILURE_ALERT_RATIO:.0%}，"
            "本报告的 citation_support_rate 不可用于对比"
        )
    return health


async def check_golden_against_store(records: list[dict]) -> dict:
    """
    校验金标的「标准来源标题」是否都能在**当前库里**找到。

    🔴 为什么需要（2026-10-05 教训）：`cleanup --yes` → `seed_corpus` 会**重建笔记**，
    金标里写死的标识随之全部失效，而**没有任何机制会告警** —— 当时金标的
    `expected_source_ids`（note_id）就是静默全灭的。该字段现已删除，
    这里改为校验**稳定键（标题）**，兜住同一类风险（重灌 / 灌库不全 / 金标过期）。

    :return: {total, missing_count, missing, coverage, ok}
    """
    from app.core.background_init import init_manager
    from app.rag.vector_store import VectorStoreService
    from eval.golden_quality import normalize_title

    stores = [init_manager.note_service.notes_store]
    try:  # 知识库来源另存于 rag_collection
        stores.append(VectorStoreService().vectors_store)
    except Exception as exc:  # pragma: no cover
        logger.warning(f"【金标校验】知识库集合不可用，只校验笔记侧：{exc}")

    in_store: set[str] = set()
    for store in stores:
        try:
            got = await asyncio.to_thread(store.get, where={"user_id": EVAL_USER_ID})
        except Exception as exc:  # pragma: no cover
            logger.warning(f"【金标校验】读取集合失败：{exc}")
            continue
        for meta in (got or {}).get("metadatas") or []:
            title = normalize_title((meta or {}).get("title") or "")
            if not title:
                title = normalize_title((meta or {}).get("original_filename") or "")
            if title:
                in_store.add(title)

    expected: set[str] = set()
    for record in records:
        raw = list(record.get("ground_truth_titles") or [])
        if record.get("ground_truth_title"):
            raw.append(record["ground_truth_title"])
        for name in raw:
            normalized = normalize_title(name or "")
            if normalized:
                expected.add(normalized)

    missing = sorted(t for t in expected if t not in in_store)
    coverage = (len(expected) - len(missing)) / len(expected) if expected else 1.0
    return {
        "total": len(expected),
        "missing_count": len(missing),
        "missing": missing[:10],
        "coverage": round(coverage, 4),
        "ok": coverage >= GOLDEN_COVERAGE_WARN_RATIO,
    }


async def _purge_created(results: list[dict], enabled: bool = True) -> list[str]:
    """
    清理本轮 `create_note` 样本真实创建的笔记

    失败不阻断评测：清理是「保持下一轮前提一致」的卫生措施，
    不该因为它出错就让整轮报告作废（但要留下显眼日志）。

    :param results: 评测记录
    :param enabled: False 时跳过（`--no-purge`，用于排查清理本身的问题）
    """
    if not enabled:
        logger.info("【清理】已按 --no-purge 跳过后置清理")
        return []
    try:
        return await purge_created_notes(results, EVAL_USER_ID)
    except Exception as e:
        logger.error(f"【清理】后置清理失败（不影响本轮指标）: {e}")
        return []


async def main(limit: int | None = None, purge: bool = True) -> None:
    # 🔴 开跑前的四项检查（内存 / 裁判额度 / 依赖服务）。
    # 10-05 实测：内存不足 → 加载 reranker 段错误，白跑一小时；
    #           裁判额度耗尽 → 99 条跑完才发现 L3 全是废数据。都不该等到跑完才知道。
    # 内存判定用「进程启动时的基线」修正本文件顶部 import torch 造成的自身开销。
    precheck = run_precheck(baseline_mem=_BASELINE_MEMORY)
    if not precheck["ok"]:
        logger.error(
            f"【评测】前置检查未通过：{'、'.join(precheck['failed'])} → 拒绝启动"
        )
        raise SystemExit(2)

    records = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    if limit:
        # 🔴 不能取前 N 条：负例（should_refuse）集中在金标数组尾部（q_074~q_081），
        # 「取前 N 条」永远取不到负例 → 冒烟验不到拒答逻辑，而且不报错。
        # 详见 eval/sampling.py
        records = sample_by_kind(records, limit)
        assert_both_kinds(records, f"--limit {limit} 冒烟")
        logger.info(f"【评测】冒烟抽样 {len(records)} 条（正例/负例各取 {limit}）")

    # need_reranker=True：线上会加载重排序，评测不加载就得到「评测链路 ≠ 线上」，
    # 历史上 report.json 里 reranker_ready=false 就是这个缺口（见 archive/eval-chain-audit.md）
    init_info = await ensure_initialized(need_reranker=True)
    logger.info(f"【评测】初始化完成 {init_info}")

    # 🔴 **检索链路预检**（2026-10-21 事故后加）：
    # 评测是 35 分钟量级的长跑，若检索链路本身是坏的（例如 import 到半成品模块
    # 导致 `search_unified` 全程 NameError），跑完只会得到一份「全错」的报告，
    # 而表面现象只是日志里一片「统一知识检索失败」—— 没有任何一层会报警。
    # 预检失败宁可启动即崩，也不要产出一份看起来正常、实则全错的报告。
    preflight = await preflight_search(EVAL_USER_ID)
    logger.info(f"【评测】检索链路预检通过：{preflight}")

    # 金标 ↔ 库 一致性：重灌会重建笔记，金标可能已过期（10-05 就是这么静默失效的）
    golden_check = await check_golden_against_store(records)
    if golden_check["ok"]:
        logger.info(
            f"【评测】金标一致性 OK：{golden_check['total']} 个标准标题覆盖 "
            f"{golden_check['coverage']:.1%}"
        )
    else:
        logger.warning(
            f"【评测】🔴 金标一致性告警：仅 {golden_check['coverage']:.1%} 的标准标题能在库里找到"
            f"（缺 {golden_check['missing_count']} 个，例：{golden_check['missing'][:3]}）"
            " → 可能重灌后金标已过期或灌库不全，本轮指标会失真"
        )

    # 每轮评测前把「今日回顾」预置状态摆回原样（幂等，可反复调用）。
    # P1（2026-09-30 自检）：`mark_reviewed_tool` 跑一轮就会把预置记录推到未来，
    # 不重置则第二轮起 `get_today_reviews` 返回空 → q_064 / q_065 退化、A/B 不可比。
    from eval.seed_corpus import reset_review_records

    review_reset = await reset_review_records(EVAL_USER_ID)
    logger.info(f"【评测】回顾记录已重置 {len(review_reset)} 条")

    from app.agent.agent import agent_factory

    # ⚠️ 两者必须分开：被测 Agent 用 CHAT_*，裁判用 JUDGE_*。
    # 早前两者共用 agent_factory._create_chat_model()，导致「换模型」换不掉同源问题，
    # eval-plan.md §1 要求的异源裁判落不了地。
    #
    # `streaming=False`：评测关心最终输出、不关心中间流，少一层分块解析的变量。
    #
    # 🔴 历史上这里是被**迫**关掉的：SiliconFlow 的 DeepSeek 流式下每个 chunk 都上报
    # 累计 usage，LangChain 逐块相加 → 平方膨胀 → `_used_tokens` 第 2 轮就判超预算
    # → 工具全被拦 → 死循环（实测 0 条样本跑完却烧掉 85 万 token）。
    # 该问题已在 `app/utils/stream_usage.py` 根治，流式/非流式 usage 现在一致
    # （实测 input 37 vs 37）。所以这里是**取舍**，不是限制 —— 想改回流式随时可以。
    agent = agent_factory.create_agent(streaming=False)
    judge_model = build_judge_model()

    results: list[dict] = []
    for record in records:
        results.append(await run_one(agent, record))

    # ---- Layer 1：工具调用正确性 ----
    layer1 = summarize_layer1(results)

    # ---- 检索质量（方案里的「Layer 2 检索质量」）----
    # ⚠️ 命名提示：`eval-plan.md` 的 Layer 2 = 检索质量，Layer 3 = 引用准确性。
    # 但本文件历史字段 `layer2_auto` / `layer2_judge` 装的其实是**引用准确性**（方案 Layer 3）。
    # 为不破坏 report.json 既有字段可比性，这里**新增** `layer2_retrieval` 字段承载检索质量，
    # 而不去重命名旧字段。
    layer2_retrieval = summary_layer_retrieval(results)
    reference_ambiguity = summarize_reference_ambiguity(results)

    # ---- 引用准确性（旧字段名 layer2_auto/layer2_judge）----
    # 裁判跑两版：`layer2_judge` = 一级片段口径（沿用历史，可比），
    # `layer2_judge_full` = 按 source_id 取全文口径（修正「只看得到前 200 字」的缺陷）。
    layer2_auto = summarize_layer2(results)
    judgements, judgements_full = await _judge_all(judge_model, results)
    layer2_judge = summarize_judgement(judgements)
    layer2_judge_full = summarize_judgement(judgements_full)

    # ---- Layer 4 答案正确性（要点覆盖率）----
    # 必须在 Layer 2/3 判定之后：它复用同一批 judge_model，
    # 而顺序串行执行能避免两个阶段并发打爆第三方网关。
    await _judge_coverage_all(judge_model, results)
    layer4 = summary_layer4(results)

    # ---- 失败归因 / 耗时与成本（2026-11-17 新增）----
    # 这两块不影响任何既有指标的计算，只是把「错了 14 条」拆成「错在哪几类」，
    # 以及把 latency 一个总时长拆成 llm / tools / overhead。
    failure_types = summarize_failures(results)
    latency_summary = summarize_latency(results)

    # ---- 后置清理：删掉 create_note 样本真实创建的笔记 ----
    # 不做的话，evaluser 语料每跑一轮就多 3 篇 → 下一轮前提变了、指标不可比。
    purged = await _purge_created(results, purge)

    report = {
        "meta": {
            "golden_set_size": len(records),
            "eval_user_id": EVAL_USER_ID,
            "init": init_info,
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "purged_note_ids": purged,
            "review_reset": review_reset,
            # 配置指纹：切分参数 / 重排开关。没有它，事后无法判断这份报告是哪套配置跑的
            "config": config_fingerprint(),
            # 金标与库的一致性（防止「重灌后金标静默过期」再次发生）
            "golden_consistency": golden_check,
            # 上下文占用：工具描述常驻 system prompt，工具数从 8 涨到 20 后这部分翻倍，
            # 同时影响成本与首字延迟，所以单独留痕（字符数，不是 token）
            "context_chars": _context_chars(),
            **_model_meta(),
        },
        "layer1": layer1,
        "layer2_retrieval": layer2_retrieval,
        "reference_ambiguity": reference_ambiguity,
        "layer2_auto": layer2_auto,
        "layer2_judge": layer2_judge,
        "layer2_judge_full": layer2_judge_full,
        # 裁判失败率超阈值 → 显式标「L3 不可信」，避免 49/99 条算出的数字被当真实结果
        "judge_health": judge_health(layer2_judge, layer2_judge_full),
        "layer4": layer4,
        "failure_types": failure_types,
        "latency_summary": latency_summary,
        "records": results,
        "judgements": judgements,
        "judgements_full": judgements_full,
    }

    # 🔴 **可比性检查**（2026-10-21 两次踩坑后加）：
    # Agent 自己改写 query 是 LLM 非确定性行为 —— 实测两次相邻评测
    # 有 45.5% 的样本首次 query 不同，其中 q_037 只是分词差一个空格
    # 就让标准来源从第 4 名掉出 top5，造成「全线回归」的假象。
    # ⇒ A/B 的前提「除被测变量外一切不变」必须**被验证**。
    # 比对对象是**即将被覆盖的那份 report.json**（即上一轮结果），
    # 所以要在 archive_report 之前读。
    previous_records = None
    if REPORT_JSON.exists():
        try:
            previous_records = json.loads(REPORT_JSON.read_text(encoding="utf-8")).get("records")
        except Exception:  # pragma: no cover - 旧报告坏了就当没有基线
            previous_records = None

    if previous_records:
        comparability = compare_comparability(results, previous_records)
        report["meta"]["comparability"] = comparability
        if not comparability["comparable"]:
            logger.warning(f"【评测】🔴 {comparability['note']}")
        else:
            logger.info(f"【评测】可比性 OK：{comparability['note']}")
    else:
        report["meta"]["comparability"] = {
            "comparable": None,
            "note": "没有可比的上一轮报告（首跑或旧报告不可读）",
        }

    archived = archive_report(REPORT_JSON, REPORT_MD, HISTORY_DIR)
    if archived:
        logger.info(f"【评测】已归档旧报告 {len(archived)} 份 → {HISTORY_DIR}")

    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REPORT_MD.write_text(render_markdown(report), encoding="utf-8")

    print_summary(report)


async def rejudge() -> None:
    """
    只重算 Layer 2，不重跑 Agent

    复用 report.json 里已有的回答与来源轨迹，因此：
    - 结果可复现（同样的轨迹 → 同样的指标）
    - 不加载重排器（torch），规避页面文件不足问题

    ⚠️ 但**全文版裁判**需要按 `source_id` 取原文（MySQL / Chroma），
    故这里仍要 `ensure_initialized(need_reranker=False)`（只等模型与 note_service，
    不等 reranker，因此不加载 torch）。
    """
    # 🔴 复算**不加载重排器**（见下方 need_reranker=False），所以跳过内存检查 ——
    # 内存阈值是按加载 2.27GB reranker 标定的，对复算是误拦。
    # 同理跳过重排探活：复算复用已有轨迹，一次检索都不跑。
    precheck = run_precheck(skip_memory=True, skip_rerank=True)
    if not precheck["ok"]:
        logger.error(
            f"【评测】前置检查未通过：{'、'.join(precheck['failed'])} → 拒绝启动"
        )
        raise SystemExit(2)

    if not REPORT_JSON.exists():
        logger.error(f"【评测】找不到 {REPORT_JSON}，请先跑一次全量评测")
        return

    data = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    records = data["records"]

    # 🔴 2026-10-20：用**最新金标**覆盖标注类字段，轨迹仍复用旧的。
    # 为什么必须这一步：rejudge 只重算指标、不重跑 Agent，所以轨迹来自上一次全量。
    # 但金标可能已经更新过（本轮新增了 `gold_ambiguity` 指代歧义标记）——
    # 若不覆盖，旧 records 里没有这些字段，新指标会静默算成「0 条歧义」，
    # 看起来一切正常，实则整个新指标形同虚设。这是**静默失效**，最难发现。
    # 只覆盖标注（annotation）字段，sources/answer/tools_called 等轨迹一律保留。
    golden = {
        g["id"]: g
        for g in json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
        if isinstance(g, dict) and g.get("id")
    }
    refreshed = 0
    for rec in records:
        g = golden.get(rec.get("id"))
        if not g:
            continue
        for key in ("ground_truth_title", "ground_truth_titles",
                    "distractor_titles", "difficulty", "gold_ambiguity"):
            if key in g:
                rec[key] = g[key]
        refreshed += 1
    if refreshed:
        logger.info(f"【评测】已用最新金标刷新 {refreshed} 条样本的标注字段")

    # 全文版裁判要取原文 → 需要 DB 与向量库就绪（但不加载重排器，不碰 torch）
    init_info = await ensure_initialized(need_reranker=False)
    logger.info(f"【评测】复算初始化完成 {init_info}")

    # 复算只用裁判模型：Agent 轨迹直接复用，所以这里**不能**创建被测 Agent。
    judge_model = build_judge_model()

    data["layer2_auto"] = summarize_layer2(records)
    judgements, judgements_full = await _judge_all(judge_model, records)
    data["layer2_judge"] = summarize_judgement(judgements)
    data["layer2_judge_full"] = summarize_judgement(judgements_full)
    data["judgements"] = judgements
    data["judgements_full"] = judgements_full
    # 检索质量同样可以复用轨迹（依赖 record["sources"]，不依赖 Agent 重跑）
    data["layer2_retrieval"] = summary_layer_retrieval(records)
    data["reference_ambiguity"] = summarize_reference_ambiguity(records)
    # 🔴 复算前必须清掉旧 `coverage`：若上轮判定过而本轮要点集变了（或判定被跳过），
    # 残留的 coverage 会让 summary_layer4 用**上一轮的口径**算出本轮的数字，
    # 且不报错 —— 与本函数上方记录的 `gold_ambiguity` 静默失效同一类错误。
    stale = sum(1 for r in records if r.pop("coverage", None) is not None)
    if stale:
        logger.info(f"【评测】已清除 {stale} 条样本的旧覆盖度结果，准备按当前要点集重判")
    # 🔴 `focus_miss` / `enumeration_excluded` 与 `coverage` 同属**本轮判定产生的标记**，
    # 同样必须先清。它们是「判定结论」而不是「样本固有属性」——
    # 实测残留后果：上一轮被标focus_miss 的枚举型样本，本轮虽然已被枚举规则
    # 正确拦下，旧的 focus_miss 标记却还留着，于是同一条样本同时出现在
    # `focus_miss_ids` 和 `excluded_enumeration_ids` 里，两个数字都虚高。
    for record in records:
        record.pop("focus_miss", None)
        record.pop("enumeration_excluded", None)
    await _judge_coverage_all(judge_model, records)
    data["layer4"] = summary_layer4(records)
    data["meta"]["rejudged_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    data["meta"]["judge_model"] = os.getenv("JUDGE_MODEL")
    data["meta"]["judge_thinking"] = os.getenv("JUDGE_ENABLE_THINKING", "false")
    data["meta"]["judge_max_tokens"] = os.getenv("JUDGE_MAX_TOKENS")
    # 重算后 Layer 1 不变，仍以本轮 records 为准重新聚合，避免口径漂移
    data["layer1"] = summarize_layer1(records)
    data["judge_health"] = judge_health(data["layer2_judge"], data["layer2_judge_full"])

    archived = archive_report(REPORT_JSON, REPORT_MD, HISTORY_DIR)
    if archived:
        logger.info(f"【评测】已归档旧报告 {len(archived)} 份 → {HISTORY_DIR}")

    REPORT_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    REPORT_MD.write_text(render_markdown(data), encoding="utf-8")

    print_summary(data)


def render_markdown(report: dict) -> str:
    """把评测结果渲染成可读报告"""
    layer1 = report["layer1"]
    retrieval = report.get("layer2_retrieval") or {}
    ambiguity = report.get("reference_ambiguity") or {}
    auto = report["layer2_auto"]
    judge = report["layer2_judge"]
    judge_full = report.get("layer2_judge_full") or {}
    meta = report["meta"]
    failures = report.get("failure_types") or {}
    ls = report.get("latency_summary") or {}
    # 复算过的报告要标出来，否则看报告的人会把旧口径的数字当成本轮结论
    stamp = f"> 生成时间：{meta['generated_at']}"
    if meta.get("rejudged_at"):
        stamp += f"　Layer 2 复算于：{meta['rejudged_at']}"

    reranker_ready = (meta.get("init") or {}).get("reranker_ready")

    lines = [
        "# 知识库 Agent 评测报告",
        "",
        stamp,
        f"> 样本数：{meta['golden_set_size']}　评测用户：`{meta['eval_user_id']}`（与真实数据隔离）",
        f"> 被测模型：`{meta.get('agent_model') or '-'}`（思考={meta.get('agent_thinking')}）"
        f"　裁判模型：`{meta.get('judge_model') or '-'}`（思考={meta.get('judge_thinking')}）",
        f"> 重排序：{'已加载（与线上一致）' if reranker_ready else '⚠️ 未加载 → 评测链路 ≠ 线上'}",
    ]

    # 🔴 可比性警告放在报告**最顶部** —— 不放这里就等于没有。
    # A/B 归因的前提是「除被测变量外一切不变」，
    # 而 Agent 改写 query 是 LLM 非确定性行为（实测 45.5% 样本两次不同）。
    _cmp = (meta.get("comparability") or {})
    if _cmp.get("comparable") is False:
        lines += [
            "",
            f"> 🔴 **与上一轮不可直接对比**：仅 {_cmp.get('same_query')}/{_cmp.get('total')} "
            f"个样本的首次检索 query 一致 ⇒ 本报告与上一轮的指标差异"
            f"**不能**归因于被测变量。做 A/B 请改用「首次 query 相同」的子集。",
        ]
    elif _cmp.get("comparable") is True:
        lines += [
            "",
            f"> ✅ 与上一轮可比：{_cmp.get('same_query')}/{_cmp.get('total')} 个样本首次检索 query 一致",
        ]

    lines += [
        "",
        "## 一、Layer 1 工具调用正确性",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 有效样本 | {layer1['total']}（执行失败 {layer1['error_count']} 条，不计入分母） |",
        f"| 工具选择准确率 | {layer1['tool_selection_accuracy']:.1%}（{layer1['tool_selection_correct']}/{layer1['total']}） |",
        f"| 过度调用次数 | {layer1['over_call_count']} |",
        f"| 正确拒答率 | {layer1['refusal_accuracy']:.1%}（{layer1['refusal_correct']}/{layer1['refusal_total']}） |",
        f"| 二次检索成功率 | {layer1['second_retrieval_rate']:.1%}（{layer1['second_retrieval_success']}/{layer1['second_retrieval_total']}） |",
        f"| 超出调用上限 | {layer1.get('over_budget_count', 0)} 条 |",
        "",
        "### 1.1 失败归因",
        "",
        "> 互斥标签，按上游先后取第一个命中：工具都选错了，它带回来的结果不该再拿来评召回。",
        "",
        "| 类型 | 条数 | 说明 |",
        "|---|---|---|",
    ]

    for _key, _desc in FAILURE_TYPES.items():
        lines.append(f"| `{_key}` | {failures.get(_key, 0)} | {_desc} |")

    lines += [
        "",
        "### 1.2 耗时与成本",
        "",
        "> 评测是**无缓存、每轮新会话**的冷启动场景，这些数字是上界，不能当线上体验对外说。",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 单条耗时 P50 / P95 / 最长 | {ls.get('p50', '-')}s / {ls.get('p95', '-')}s / {ls.get('max', '-')}s |",
        f"| 平均 LLM / 工具 / 其他 | {ls.get('avg_llm', '-')}s / {ls.get('avg_tools', '-')}s / {ls.get('avg_overhead', '-')}s |",
        f"| 首字延迟（覆盖 {ls.get('ttft_coverage', '-')}） | "
        f"{ls.get('avg_ttft') if ls.get('avg_ttft') is not None else '未采集'} |",
        f"| token 合计（输入 + 输出） | {ls.get('tokens_in', 0):,} + {ls.get('tokens_out', 0):,} |",
        "",
        "## 二、Layer 2 检索质量",
        "",
        "> 分母：有标准来源的样本（含多来源）。比对键为**标题**（已归一化去 `.md`），",
        "> 不用易变 UUID。抗干扰率的分母**排除标准来源未召回的样本**——那是 Recall 的锅。",
        "",
    ]

    if retrieval.get("retrieval_total"):
        lines += [
            "| 指标 | 数值 |",
            "|---|---|",
            f"| 检索型样本 | {retrieval['retrieval_total']} |",
            f"| Recall@{retrieval['recall_at_k']} | {retrieval['recall']:.1%}（{retrieval['recall_hits']}/{retrieval['retrieval_total']}） |",
        ]
        # 召回率(不限位置)：区分「排序靠后」与「根本没召回」——两者在 Recall@5 里同为 0 分，
        # 但只有前者是重排能救的，后者是召回层的问题。不改 Recall@5 定义，只做补充。
        if "recall_any" in retrieval:
            lines += [
                f"| 召回率(不限位置) | {retrieval['recall_any']:.1%}"
                f"（{retrieval['recall_any_hits']}/{retrieval['retrieval_total']}） |",
            ]
        lines += [
            f"| MRR | {retrieval['mrr']:.3f} |",
            f"| Precision@1 | {retrieval['precision_at_1']:.1%}（{retrieval['precision_at_1_hits']}/{retrieval['retrieval_total']}） |",
            f"| 抗干扰率 | {retrieval['distractor_resistance']:.1%}（{retrieval['distractor_resistant_hits']}/{retrieval['distractor_total']}） |",
            "",
        ]
        if retrieval.get("rank_histogram"):
            order = ["第1位", "第2-3位", "第4-5位", "第6-10位", "第11位以后", "未召回"]
            parts = [f"{k} {retrieval['rank_histogram'][k]}" for k in order if retrieval["rank_histogram"].get(k)]
            lines += [
                "> 期望来源首命中排名分布：" + " · ".join(parts),
                "> 「第6-10位」是在候选集里但被 top5 切掉的，属排序问题；「未召回」是召回层问题。",
                "",
            ]
    else:
        lines += ["（本轮无检索型样本）", ""]

    # 指代题 vs 明确题分组对比：这批漏召回里有多少是「题目本身没说清是哪一篇」
    if ambiguity.get("vague_total") and ambiguity.get("clear_total"):
        lines += [
            "### 2.1 指代题 vs 明确题（找短板题型）",
            "",
            "| 题型 | 样本 | 召回率 |",
            "|---|---|---|",
            f"| 明确题（点出唯一关键词，如「EXPLAIN 输出字段」） | {ambiguity['clear_total']} | "
            f"{ambiguity['clear_recall_rate']:.1%}（{ambiguity['clear_recalled']}/{ambiguity['clear_total']}） |",
            f"| 指代题（「我记的那篇」，语料中同主题有多篇） | {ambiguity['vague_total']} | "
            f"{ambiguity['vague_recall_rate']:.1%}（{ambiguity['vague_recalled']}/{ambiguity['vague_total']}） |",
        ]
        # 可信召回率：排除金标本身有歧义的样本。这是**最接近真实能力**的数字。
        if ambiguity.get("gold_ambiguous_total"):
            lines += [
                f"| **可信召回率**（排除金标歧义 {ambiguity['gold_ambiguous_total']} 条） "
                f"| {ambiguity['trusted_total']} | "
                f"**{ambiguity['trusted_recall_rate']:.1%}**"
                f"（{ambiguity['trusted_recalled']}/{ambiguity['trusted_total']}） |",
            ]
        lines += [
            "",
            f"> 差距 **{ambiguity['clear_minus_vague']:+.1%}**。⚠️ 指代题的漏召回**不能一律算检索的锅** ——"
            " 2026-10-20 用裁判逐条核过 19 条漏召回，金标判定为 correct/ambiguous/wrong = 8/8/3，"
            "即 **58% 是金标指代歧义**（同主题多篇，判谁都不公平）。",
            "> 「可信召回率」= 排除金标歧义样本后的召回率，**最接近模型真实能力**；"
            "上方的 Recall@5 混了金标问题，偏保守。分母从"
            f" {ambiguity['retrieval_total']} 缩到 {ambiguity['trusted_total']}，口径变化已明示。",
            "> 本表按词面分组，**只用于看题型短板，不能逐条判金标对错**：逐条判定对裁判结论的"
            "准确率仅 15/19（初版规则过判 6 条，已改为「指代词 + 无具体技术名词」后收敛）。",
            "",
        ]

    lines += [
        "## 三、Layer 3 引用准确性",
        "",
        "### 3.1 可自动判定",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 带引用的回答数 | {auto['records_with_citation']} / {auto['total']} |",
        f"| 幻觉引用（编号越界） | {auto['hallucination_count']} 条 |",
        "",
        "### 3.2 LLM 裁判（引用支持率）",
        "",
        "> 判定范围：回答中实际出现且编号落在来源范围内的引用。",
        "> 「编造编号」属确定性判定，已归入 3.1 的幻觉引用，不重复计入本节。",
        f"> 裁判为**异源模型**（`{meta.get('judge_model') or '-'}`，区别于被测的 "
        f"`{meta.get('agent_model') or '-'}`），已消除「既当运动员又当裁判」的宽容偏差。",
        ">",
        "> ⚠️ **两版口径并报**：`一级片段` 是模型当时看到的前 200 字"
        "（`snippet`，历史上就是它）；`全文` 是按 `source_id` 取回的原文全文。",
        "> 笔记正文可达 2000+ 字，只看前 200 字会让裁判对后段引用无从判断"
        "（2026-09-29 自检发现的口径缺陷）。**两版一起看**——全文更容易「找到」支持，",
        "> 支持率上升不全是好事；只报一版会掩盖差异。",
        "",
        "| 指标 | 一级片段版 | 全文版 |",
        "|---|---|---|",
        f"| 判定样本数 | {judge['judged_records']}（未判定 {judge['unjudged_records']}） "
        f"| {judge_full.get('judged_records', '-')}（未判定 {judge_full.get('unjudged_records', '-')}） |",
        f"| 引用总数 | {judge['total_citations']} | {judge_full.get('total_citations', '-')} |",
        f"| 被支撑 | {judge['supported_citations']} | {judge_full.get('supported_citations', '-')} |",
        f"| 不被支撑 | {judge['unsupported_citations']} | {judge_full.get('unsupported_citations', '-')} |",
        f"| **引用支持率** | **{judge['citation_support_rate']:.1%}** "
        f"| **{judge_full.get('citation_support_rate', 0.0):.1%}** |",
        "",
    ]

    # ---- Layer 4 答案正确性（要点覆盖率）----
    layer4 = report.get("layer4") or {}
    if layer4.get("scored_records"):
        scope_counts = layer4.get("scope_counts") or {}
        focus_n = scope_counts.get("focus", 0)
        full_n = scope_counts.get("full", 0)
        lines += [
            "## 四、Layer 4 答案正确性（要点覆盖率）",
            "",
            "> 判的是「答没答到点子上」，**不是**「答得对不对」——准确性归 Layer 3。",
            "> 裁判按**宽松口径**：同义改写、换个说法、更具体/更概括的表述都算命中。",
            ">",
            "> **分母五条规则**（都是口径踩过的坑）：",
            "> ① 只算 medium / hard / multi_source —— `simple` 是定位型"
            "（「我那篇笔记在哪」），正确答案是**位置**而非内容，拿要点卡必然 0 分；",
            "> ② 排除裁判未判定的样本（算成通过会虚高，算成失败会冤枉）；",
            "> ③ 排除带 `gold_ambiguity` 标记的样本 —— 指代题的金标本身有歧义；",
            "> ④ 排除**枚举/清单型**问题（「有哪几篇」「都找出来」）—— "
            "正确答案是一份清单而非某条要点，理由同 ①；",
            "> ⑤ **分母只算本次提问真正关心的要点**（粒度对齐）—— "
            "要点按整篇提炼，而提问通常只问其中一个侧面；"
            "用整篇要点数当分母，答对了侧面也会因其余要点没提而得低分。",
            "",
            "| 指标 | 数值 |",
            "|---|---|",
            f"| 计入样本 | {layer4['scored_records']} 条"
            f"（已排除 simple {layer4.get('excluded_simple', 0)} 条、"
            f"歧义金标 {layer4.get('excluded_ambiguous', 0)} 条、"
            f"枚举型 {layer4.get('excluded_enumeration', 0)} 条） |",
            f"| 裁判未判定 | {layer4.get('unjudged_records', 0)} 条 |",
        ]
        if layer4.get("focus_miss_records"):
            reasons = layer4.get("focus_miss_reasons") or {}
            detail_bits = "、".join(
                f"{name} {count} 条"
                for name, count in sorted(reasons.items(), key=lambda kv: -kv[1])
            )
            lines.append(
                f"| 提问与要点集无交集 | {layer4['focus_miss_records']} 条"
                f"（focus_miss，不计入分母）<br>{detail_bits} |"
            )
        lines += [
            f"| 要点总数 | {layer4['total_points']} |",
            f"| 被覆盖要点 | {layer4['covered_points']} |",
            f"| **要点覆盖率** | **{layer4['key_point_coverage']:.1%}** |",
        ]
        # 🔴 判定分歧率：单次 LLM 判定的方差很大（实测两次连跑差 8.33pt），
        # 现在用自一致性投票（判 3 次取要点级多数）把它压到 ±0pt。
        # 分歧率 = 「处于判定边界、票数没压过半数」的要点占比 ——
        # 它是「这个数字有多可信」的直接度量，必须显式呈现而不是藏起来。
        _dis = layer4.get("judge_disagreement_rate")
        if _dis is not None:
            lines.append(
                f"| 判定分歧率 | {_dis:.1%}"
                f"（自一致性投票 {layer4.get('judge_votes_used', 1)} 次；"
                f"该比例的要点处于判定边界，投票未压过半数）|"
            )
        if focus_n:
            if layer4.get("focus_scoped_coverage") is not None:
                lines.append(
                    f"| 其中粒度对齐口径 | {focus_n} 条样本，"
                    f"覆盖率 {layer4['focus_scoped_coverage']:.1%} |"
                )
            else:
                lines.append(f"| 其中粒度对齐口径 | {focus_n} 条样本 |")
        if full_n:
            lines.append(
                f"| 分母口径 |提问子集 {focus_n} 条／整篇 {full_n} 条"
                + ("　← **混用，见下方告警**" if focus_n else "")
                + " |"
            )
        lines += [
            f"| 全覆盖样本 | {layer4.get('full_coverage_records', 0)} 条"
            f"／零覆盖 {layer4.get('zero_coverage_records', 0)} 条 |",
            "",
        ]
        if not layer4.get("interpretable", True):
            lines += [
                f"> 🔴 **该覆盖率当前不可解读为「答案质量」**：{layer4.get('granularity_note')}",
                f"> 机制与口径已跑通（裁判判定 {layer4['judged_records']} 条，"
                f"分母排除了 simple {layer4.get('excluded_simple', 0)} 条、"
                f"歧义金标 {layer4.get('excluded_ambiguous', 0)} 条）。",
            ]
            if full_n:
                lines += [
                    f"> 补救：跑 `python -m eval.build_focus_map` 为剩余 {full_n} 条"
                    "补粒度对齐，再 `--rejudge`。",
                ]
            if layer4.get("focus_miss_records"):
                lines += [
                    f"> 另有 {layer4['focus_miss_records']} 条 focus_miss"
                    "（提问与要点集无交集）需要回去补要点或改金标问法。",
                ]
            lines += [
                ">",
                "> 典型例子：`q_010` 整篇分母下覆盖 0/5，但回答完整讲了"
                "「卡壳→重读→换讲法→隔天再讲→归档」，"
                "正是《费曼学习法实践指南》§4.3~4.6 的内容 —— "
                "只是该篇要点覆盖定义/误区/质量检查，与「怎么补救」这个提问无关。",
                "",
            ]
        lines += [
            "### 4.1 逐条明细（覆盖率升序，最差的在前）",
            "",
            "| 样本 | 难度 | 标准来源 | 覆盖 | 覆盖率 | 分母口径 |",
            "|---|---|---|---|---|---|",
        ]
        for item in layer4.get("detail") or []:
            scope_label = (
                f"提问子集 {item['total']}/{item['focus_total']}"
                if item.get("scope") == "focus"
                else f"整篇 {item['total']}"
            )
            lines.append(
                f"| {item['id']} | {item['difficulty']} | 《{item['title']}》 "
                f"| {item['covered']}/{item['total']} | {item['coverage_rate']:.0%} "
                f"| {scope_label} |"
            )
        lines.append("")

    lines += [
        "## 五、失败案例明细",
        "",
    ]

    fails = [r for r in report["records"] if not _is_ok(r)]
    if not fails:
        lines.append("无失败案例。")
    else:
        for r in fails:
            lines.append(f"### {r['id']}　{r['query']}")
            lines.append("")
            chain = "（需按序）" if r.get("tool_chain_ordered") else ""
            budget = f"　调用上限：{r['max_tool_calls']}" if r.get("max_tool_calls") is not None else ""
            lines.append(f"- 类别：`{r['difficulty']}`　期望工具：`{r.get('expected_tools')}`{chain}{budget}")
            lines.append(f"- 实际工具：`{r.get('tools_called')}`")
            lines.append(f"- 来源数：{r.get('source_count')}　耗时：{r.get('latency')}s")
            if r.get("_retrieval_miss"):
                lines.append("- ⚠️ 检索未命中标准来源（Layer 2 计入未召回）")
            if r.get("error"):
                lines.append(f"- 错误：`{r['error']}`")
            answer = (r.get("answer") or "").replace("\n", " ")[:200]
            lines.append(f"- 回答摘要：{answer}")
            lines.append("")

    return "\n".join(lines)


def _is_ok(record: dict) -> bool:
    """单条样本是否通过（供失败案例清单使用）

    判定三层：工具选对 → 该拒答的拒了 → 检索型样本召回到了标准来源。
    检索未命中**必须**出现在失败案例里——否则报告只列工具错，把检索问题藏起来，
    而 Layer 2 的数字又指着它，两边对不上。
    """
    from eval.metrics import (
        expected_titles,
        is_recall_hit,
        is_refusal_correct,
        is_tool_selection_correct,
    )

    if record.get("error"):
        return False
    if not is_tool_selection_correct(record):
        return False
    if record.get("should_refuse") and not is_refusal_correct(record):
        return False
    # 只对「有标准来源的检索型样本」要求召回，工具型/干扰型/拒答型不适用
    if expected_titles(record) and not _is_retrieval_ok(record, is_recall_hit):
        return False
    return True


def _is_retrieval_ok(record: dict, is_recall_hit) -> bool:
    """检索型样本是否召回到了标准来源（顺带给记录打标，供报告说明原因）"""
    ok = is_recall_hit(record)
    if not ok:
        record["_retrieval_miss"] = True
    return ok


def print_summary(report: dict) -> None:
    """终端摘要"""
    layer1 = report["layer1"]
    retrieval = report.get("layer2_retrieval") or {}
    ambiguity = report.get("reference_ambiguity") or {}
    judge = report["layer2_judge"]
    judge_full = report.get("layer2_judge_full") or {}
    print("\n" + "=" * 56)
    print("评测完成")
    print("=" * 56)
    print(f"样本数            : {layer1['total']}（失败 {layer1['error_count']}）")
    print(f"工具选择准确率    : {layer1['tool_selection_accuracy']:.1%}")
    print(f"正确拒答率        : {layer1['refusal_accuracy']:.1%}（{layer1['refusal_correct']}/{layer1['refusal_total']}）")
    print(f"二次检索成功率    : {layer1['second_retrieval_rate']:.1%}（{layer1['second_retrieval_success']}/{layer1['second_retrieval_total']}）")
    print(f"过度调用次数      : {layer1['over_call_count']}")
    # 🔴 可比性提示放在**最显眼处** —— A/B 归因的前提，
    # 埋在 JSON 里就等于没有（2026-10-21 踩坑：全量对比看着全线回归，
    # 实际是 45.5% 的样本首次 query 变了）。
    comparability = (report.get("meta") or {}).get("comparability") or {}
    if comparability.get("comparable") is False:
        print(f"🔴 与上轮可比性    : {comparability.get('same_query')}/{comparability.get('total')} "
              f"样本首次 query 一致 ⇒ 全量指标差异**不可**归因于被测变量")
    elif comparability.get("comparable") is True:
        print(f"✅ 与上轮可比性    : {comparability.get('same_query')}/{comparability.get('total')} 首次 query 一致 ⇒ 可归因")
    if retrieval.get("retrieval_total"):
        print(f"Recall@{retrieval['recall_at_k']}          : {retrieval['recall']:.1%}（{retrieval['recall_hits']}/{retrieval['retrieval_total']}）")
        if "recall_any" in retrieval:
            print(f"召回率(不限位置)   : {retrieval['recall_any']:.1%}（{retrieval['recall_any_hits']}/{retrieval['retrieval_total']}）")
        print(f"MRR               : {retrieval['mrr']:.3f}")
        if ambiguity.get("vague_total") and ambiguity.get("clear_total"):
            print(f"  └ 明确题召回     : {ambiguity['clear_recall_rate']:.1%}"
                  f"（{ambiguity['clear_recalled']}/{ambiguity['clear_total']}）")
            print(f"  └ 指代题召回     : {ambiguity['vague_recall_rate']:.1%}"
                  f"（{ambiguity['vague_recalled']}/{ambiguity['vague_total']}）"
                  f"　差 {ambiguity['clear_minus_vague']:+.1%}")
            if ambiguity.get("gold_ambiguous_total"):
                print(f"  └ 可信召回率    : {ambiguity['trusted_recall_rate']:.1%}"
                      f"（{ambiguity['trusted_recalled']}/{ambiguity['trusted_total']}）"
                      f"　已排除金标歧义 {ambiguity['gold_ambiguous_total']} 条 ← 最接近真实能力")
        print(f"抗干扰率          : {retrieval['distractor_resistance']:.1%}（{retrieval['distractor_resistant_hits']}/{retrieval['distractor_total']}）")
    print(f"幻觉引用条数      : {report['layer2_auto']['hallucination_count']}")
    print(f"引用支持率(片段)  : {judge['citation_support_rate']:.1%}（判定 {judge['judged_records']} 条）")
    if judge_full:
        print(f"引用支持率(全文)  : {judge_full.get('citation_support_rate', 0.0):.1%}"
              f"（判定 {judge_full.get('judged_records', 0)} 条）")
    layer4 = report.get("layer4") or {}
    if layer4.get("scored_records"):
        print(f"要点覆盖率(L4)    : {layer4['key_point_coverage']:.1%}"
              f"（{layer4['covered_points']}/{layer4['total_points']} 要点，"
              f"{layer4['scored_records']} 条样本）")
        # 🔴 分歧率：判定稳定性。数值越高，说明越多要点处于边界、这个数字越不该当精确值读。
        _dis = layer4.get("judge_disagreement_rate")
        if _dis is not None:
            print(f"  └ 判定分歧率    : {_dis:.1%}"
                  f"（自一致性投票 {layer4.get('judge_votes_used', 1)} 次）")
        scope_counts = layer4.get("scope_counts") or {}
        if scope_counts.get("focus"):
            fsc = layer4.get("focus_scoped_coverage")
            print(f"  └ 粒度对齐口径: {scope_counts['focus']}/{layer4['scored_records']} 条"
                  f"已把分母裁到提问子集"
                  + (f"，该口径覆盖率 {fsc:.1%}" if fsc is not None else ""))
        if not layer4.get("interpretable", True):
            print(f"  └ ⚠️ 不可解读   :{layer4.get('granularity_note')}")
            if scope_counts.get("focus") and scope_counts.get("full"):
                print("      补救：python -m eval.build_focus_map 然后 --rejudge")
            elif scope_counts.get("full"):
                print("      补救：python -m eval.build_focus_map 补齐粒度对齐")
        if layer4.get("focus_miss_records"):
            reasons = layer4.get("focus_miss_reasons") or {}
            gap = reasons.get("key_point_gap", 0)
            print(f"  └ 无交集样本    : {layer4['focus_miss_records']} 条"
                  f"（不计入分母；真正要补要点的是 {gap} 条）")
        if layer4.get("excluded_enumeration"):
            print(f"  └ 枚举型排除    : {layer4['excluded_enumeration']} 条"
                  f"（正确答案是一份清单，不是要点）")
        worst = [d for d in (layer4.get("detail") or []) if d["coverage_rate"] <= 0.0]
        if worst:
            print(f"  └ 零覆盖样本    : {len(worst)} 条 ← 召回对了却没答到点，重点看这些")
            for item in worst[:3]:
                print(f"      {item['id']} 《{item['title']}》")
    purged = (report.get("meta") or {}).get("purged_note_ids") or []
    print(f"已清理新建笔记    : {len(purged)} 篇")
    print(f"\n报告: {REPORT_MD}")


if __name__ == "__main__":
    if sys.platform == "win32":
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    parser = argparse.ArgumentParser(description="运行知识库 Agent 评测")
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 条（冒烟用）")
    parser.add_argument(
        "--rejudge",
        action="store_true",
        help="只重算 Layer 2（复用已有 report.json 轨迹），不重跑 Agent",
    )
    parser.add_argument(
        "--no-purge",
        action="store_true",
        help="跳过后置清理（默认会删掉 create_note 样本真实创建的笔记）",
    )
    args = parser.parse_args()

    if args.rejudge:
        asyncio.run(rejudge())
    else:
        asyncio.run(main(args.limit, purge=not args.no_purge))
