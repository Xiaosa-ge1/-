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
from eval.bootstrap import ensure_initialized
from eval.corpus_spec import EVAL_USER_ID
from eval.judge import judge_citations, summarize_judgement
from eval.metrics import cited_in_range, summarize_layer1, summarize_layer2
from eval.trace import extract_run_trace

load_dotenv()

GOLDEN_PATH = Path(__file__).parent / "golden_set.json"
REPORT_JSON = Path(__file__).parent / "report.json"
REPORT_MD = Path(__file__).parent / "report.md"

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

    start = time.time()
    try:
        response = await asyncio.wait_for(
            agent.ainvoke({"messages": [HumanMessage(record["query"])]}),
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
        result["source_count"] = 0

    result["latency"] = round(time.time() - start, 1)
    logger.info(
        f"【评测】{record['id']} [{record['difficulty']}] "
        f"工具={result['tools_called']} 来源={result['source_count']} 耗时={result['latency']}s"
    )
    return result


async def judge_record(model, record: dict) -> dict | None:
    """
    对单条记录做引用判定

    只有「回答里实际出现且在来源范围内」的编号才送裁判；
    编号越界（硬幻觉）由 layer2_auto 确定性统计，不在此处重复。
    判定结果带上 id，避免只看位置对齐时出现错配。
    """
    if record.get("error") or not record.get("answer"):
        return None

    source_count = record.get("source_count")
    if source_count is None:
        source_count = len(record.get("sources") or [])
    judgeable = cited_in_range(record["answer"], source_count)

    judged = await judge_citations(
        model, record["query"], record["answer"], record.get("sources") or [], judgeable
    )
    if judged is None:
        return None
    return {"id": record["id"], **judged}


async def main(limit: int | None = None) -> None:
    records = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    if limit:
        records = records[:limit]

    init_info = await ensure_initialized()
    logger.info(f"【评测】初始化完成 {init_info}")

    from app.agent.agent import agent_factory

    model = agent_factory._create_chat_model(None)
    agent = agent_factory.create_agent()

    results: list[dict] = []
    for record in records:
        results.append(await run_one(agent, record))

    # ---- Layer 1：工具调用正确性 ----
    layer1 = summarize_layer1(results)

    # ---- Layer 2：引用准确性 ----
    layer2_auto = summarize_layer2(results)
    judgements = [await judge_record(model, result) for result in results]
    layer2_judge = summarize_judgement(judgements)

    report = {
        "meta": {
            "golden_set_size": len(records),
            "eval_user_id": EVAL_USER_ID,
            "init": init_info,
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
        "layer1": layer1,
        "layer2_auto": layer2_auto,
        "layer2_judge": layer2_judge,
        "records": results,
        "judgements": judgements,
    }

    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REPORT_MD.write_text(render_markdown(report), encoding="utf-8")

    print_summary(report)


async def rejudge() -> None:
    """
    只重算 Layer 2，不重跑 Agent

    复用 report.json 里已有的回答与来源轨迹，因此：
    - 结果可复现（同样的轨迹 → 同样的指标）
    - 不加载向量库/重排器（torch），规避页面文件不足问题
    """
    if not REPORT_JSON.exists():
        logger.error(f"【评测】找不到 {REPORT_JSON}，请先跑一次全量评测")
        return

    data = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    records = data["records"]

    from app.agent.agent import agent_factory

    model = agent_factory._create_chat_model(None)

    data["layer2_auto"] = summarize_layer2(records)
    judgements = [await judge_record(model, result) for result in records]
    data["layer2_judge"] = summarize_judgement(judgements)
    data["judgements"] = judgements
    data["meta"]["rejudged_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    # 重算后 Layer 1 不变，仍以本轮 records 为准重新聚合，避免口径漂移
    data["layer1"] = summarize_layer1(records)

    REPORT_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    REPORT_MD.write_text(render_markdown(data), encoding="utf-8")

    print_summary(data)


def render_markdown(report: dict) -> str:
    """把评测结果渲染成可读报告"""
    layer1 = report["layer1"]
    auto = report["layer2_auto"]
    judge = report["layer2_judge"]
    meta = report["meta"]
    # 复算过的报告要标出来，否则看报告的人会把旧口径的数字当成本轮结论
    stamp = f"> 生成时间：{meta['generated_at']}"
    if meta.get("rejudged_at"):
        stamp += f"　Layer 2 复算于：{meta['rejudged_at']}"

    lines = [
        "# 知识库 Agent 评测报告",
        "",
        stamp,
        f"> 样本数：{meta['golden_set_size']}　评测用户：`{meta['eval_user_id']}`（与真实数据隔离）",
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
        "",
        "## 二、Layer 2 引用准确性",
        "",
        "### 2.1 可自动判定",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 带引用的回答数 | {auto['records_with_citation']} / {auto['total']} |",
        f"| 幻觉引用（编号越界） | {auto['hallucination_count']} 条 |",
        "",
        "### 2.2 LLM 裁判（引用支持率）",
        "",
        "> 判定范围：回答中实际出现且编号落在来源范围内的引用。",
        "> 「编造编号」属确定性判定，已归入 2.1 的幻觉引用，不重复计入本节。",
        "> 裁判与生产同模型，存在「既当运动员又当裁判」的宽容偏差，本层为上界估计。",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 判定样本数 | {judge['judged_records']}（未判定 {judge['unjudged_records']}） |",
        f"| 引用总数 | {judge['total_citations']} |",
        f"| 被支撑 | {judge['supported_citations']} |",
        f"| 不被支撑 | {judge['unsupported_citations']} |",
        f"| **引用支持率** | **{judge['citation_support_rate']:.1%}** |",
        "",
        "## 三、失败案例明细",
        "",
    ]

    fails = [r for r in report["records"] if not _is_ok(r)]
    if not fails:
        lines.append("无失败案例。")
    else:
        for r in fails:
            lines.append(f"### {r['id']}　{r['query']}")
            lines.append("")
            lines.append(f"- 类别：`{r['difficulty']}`　期望工具：`{r['expected_tool']}`")
            lines.append(f"- 实际工具：`{r.get('tools_called')}`")
            lines.append(f"- 来源数：{r.get('source_count')}　耗时：{r.get('latency')}s")
            if r.get("error"):
                lines.append(f"- 错误：`{r['error']}`")
            answer = (r.get("answer") or "").replace("\n", " ")[:200]
            lines.append(f"- 回答摘要：{answer}")
            lines.append("")

    return "\n".join(lines)


def _is_ok(record: dict) -> bool:
    """单条样本是否通过（供失败案例清单使用）"""
    from eval.metrics import is_refusal_correct, is_tool_selection_correct

    if record.get("error"):
        return False
    if not is_tool_selection_correct(record):
        return False
    if record.get("should_refuse") and not is_refusal_correct(record):
        return False
    return True


def print_summary(report: dict) -> None:
    """终端摘要"""
    layer1 = report["layer1"]
    judge = report["layer2_judge"]
    print("\n" + "=" * 56)
    print("评测完成")
    print("=" * 56)
    print(f"样本数            : {layer1['total']}（失败 {layer1['error_count']}）")
    print(f"工具选择准确率    : {layer1['tool_selection_accuracy']:.1%}")
    print(f"正确拒答率        : {layer1['refusal_accuracy']:.1%}（{layer1['refusal_correct']}/{layer1['refusal_total']}）")
    print(f"二次检索成功率    : {layer1['second_retrieval_rate']:.1%}（{layer1['second_retrieval_success']}/{layer1['second_retrieval_total']}）")
    print(f"过度调用次数      : {layer1['over_call_count']}")
    print(f"幻觉引用条数      : {report['layer2_auto']['hallucination_count']}")
    print(f"引用支持率        : {judge['citation_support_rate']:.1%}（判定 {judge['judged_records']} 条）")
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
    args = parser.parse_args()

    if args.rejudge:
        asyncio.run(rejudge())
    else:
        asyncio.run(main(args.limit))
