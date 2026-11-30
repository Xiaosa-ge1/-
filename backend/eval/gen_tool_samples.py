"""
为零覆盖工具生成候选样本（只落盘待审，**不写 golden_set**）

为什么需要这个脚本
------------------
2026-11-17 盘点：注册工具 20 个，金标只覆盖过 5 个，其中 `get_note_stats_tool`
已删除 —— 真正零覆盖的有 12 个（笔记改/删/合并、碎片、计划四个、记忆三个、技能）。
它们在线上被误用或漏用，评测里一条样本都测不出来。

更糟的是多步链：`expected_tool_sequence` 字段早就写进金标了（18 条），
但 `metrics.py` 从没读过它，判定只看单值 —— 于是「先 search 再取全文」
这种两跳链路，第二跳做不做都算对。**设计了，但没落地。**

本脚本的做法与 `expand_golden_set.py` 的区别
--------------------------------------------
原脚本让模型从文档反向出题，模型**不知道助手有哪些工具**，所以造不出
「把那篇删了」这类工具型问法。这里反过来：先把当前工具清单和易混邻居
告诉模型，再让它出题；`expected_tools` 由本脚本按配置固定，不交给模型猜。

每个工具有几条候选
------------------
- **有 id 依赖的 6 个**（改/删/合并、改计划/删计划、忘记忆）出 3 条：
  正例、像邻居但该用它、**缺参数**（用户只说「那篇」，必须先查出候选再动手）；
- **无 id 依赖的 6 个**（碎片、建计划、查计划、记/回忆/忘、技能）出 2 条：
  正例 + 像邻居的边界。
- 另有 6 条**三步链**硬编码：跨能力组合（找笔记→取全文→建计划），
  任何一步走错结果都不对，比三条单步更接近真实用法。

产出
----
    eval/_candidates/tool_samples.json   候选（含 model / generated_at / 每条待审状态）

用法
----
    python -m eval.gen_tool_samples --plan      # 只列清单，不调模型
    python -m eval.gen_tool_samples --generate  # 生成候选，落盘待审
"""

import argparse
import asyncio
import json
import re
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from app.core.logger_handler import logger

load_dotenv()

CAND_DIR = Path(__file__).parent / "_candidates"
CAND_PATH = CAND_DIR / "tool_samples.json"

# 选择「邻居」的原则：挑那个**最容易被误选**的。边界题的价值全在邻居身上 ——
# 如果邻居和目标毫不相干，模型闭着眼也能选对，这条样本就白造了。
TARGETS: list[dict] = [
    # ---------------- 有 id 依赖：3 条（正例 / 选错工具 / 缺参数） ----------------
    {"target": "update_note_tool", "neighbor": "create_note_tool", "third": "missing_id",
     "expected": ["find_notes_tool", "update_note_tool"], "ordered": True, "cap": 4,
     "why": "改已有笔记必须先拿到 note_id；用 create_note 会变成新建一篇"},
    {"target": "delete_note_tool", "neighbor": "delete_plan_tool", "third": "missing_id",
     "expected": ["find_notes_tool", "delete_note_tool"], "ordered": True, "cap": 4,
     "why": "删笔记和删计划同表不同型，选错会删错东西；note_id 只能先查"},
    {"target": "merge_notes_tool", "neighbor": "create_note_tool", "third": "missing_id",
     "expected": ["find_notes_tool", "merge_notes_tool"], "ordered": True, "cap": 5,
     "why": "合并要先定位多篇的 id，且不是简单新建"},
    {"target": "update_plan_tool", "neighbor": "update_note_tool", "third": "missing_id",
     "expected": ["list_plans_tool", "update_plan_tool"], "ordered": True, "cap": 4,
     "why": "改计划要先 list 拿 plan_id；用 update_note 会改错表"},
    {"target": "delete_plan_tool", "neighbor": "delete_note_tool", "third": "missing_id",
     "expected": ["list_plans_tool", "delete_plan_tool"], "ordered": True, "cap": 4,
     "why": "删计划要先 list 拿 plan_id；误用 delete_note 会删到笔记"},
    {"target": "forget_tool", "neighbor": "delete_note_tool", "third": "missing_id",
     "expected": ["recall_tool", "forget_tool"], "ordered": True, "cap": 4,
     "why": "忘掉一条记忆要先 recall 拿 memory_id；误用 delete_note 会删笔记"},

    # ---------------- 无 id 依赖：2 条（正例 / 边界） ----------------
    {"target": "save_fragment_tool", "neighbor": "create_note_tool", "third": None,
     "expected": ["save_fragment_tool"], "ordered": False, "cap": 2,
     "why": "随手记不需要用户给标题，和「建一篇叫 X 的笔记」是两种意图"},
    {"target": "create_plan_tool", "neighbor": "create_note_tool", "third": None,
     "expected": ["create_plan_tool"], "ordered": False, "cap": 2,
     "why": "计划与笔记同表不同视图，选错会进错列表"},
    {"target": "list_plans_tool", "neighbor": "find_notes_tool", "third": None,
     "expected": ["list_plans_tool"], "ordered": False, "cap": 3,
     "why": "查计划要用计划工具，find_notes 返回的是笔记视图"},
    {"target": "remember_tool", "neighbor": "save_fragment_tool", "third": None,
     "expected": ["remember_tool"], "ordered": False, "cap": 2,
     "why": "记忆只存「付出过试错成本才得到的知识」，随手记是内容沉淀"},
    {"target": "recall_tool", "neighbor": "search_knowledge_tool", "third": None,
     "expected": ["recall_tool"], "ordered": False, "cap": 3,
     "why": "查「我之前定过的规矩」走记忆，查资料内容走向量检索"},
    {"target": "load_skill_tool", "neighbor": "search_knowledge_tool", "third": None,
     "expected": ["load_skill_tool"], "ordered": False, "cap": 3,
     "why": "技能是「做事的口径」，不是资料内容，走检索永远查不到"},
]

# 三步链：跨能力组合，真实用法的高频形态。
# 这些不交给模型生成 —— 链条本身是设计出来的，模型只需要决定"从哪开始"，
# 硬编码才能保证每一步的期望工具是确定的。
CHAIN_SAMPLES: list[dict] = [
    {"query": "找到那篇讲 CDN 缓存策略的笔记，把里面的待办整理成明天的计划",
     "expected": ["find_notes_tool", "get_document_detail_tool", "create_plan_tool"], "cap": 6,
     "why": "先定位、再取全文、最后写进计划表；任何一步走错结果都不对"},
    {"query": "搜一下我之前记的复盘模板，整篇存成一篇新笔记",
     "expected": ["search_knowledge_tool", "get_document_detail_tool", "create_note_tool"], "cap": 6,
     "why": "语义找 → 取全文 → 新建，测的是「别拿片段当全文」"},
    {"query": "看看我明天的计划有哪些，把没做完的那条标成完成",
     "expected": ["list_plans_tool", "update_plan_tool"], "cap": 5,
     "why": "计划必须按日期查出来，再凭 plan_id 改，不能凭猜"},
    {"query": "今天该回顾什么？挑《非暴力沟通》那篇，我复习完了",
     "expected": ["get_today_reviews_tool", "mark_reviewed_tool"], "cap": 5,
     "why": "从今日列表拿 note_id 再标记，是复习闭环的主路径"},
    {"query": "我之前定过的那条写周报的规矩，帮我忘掉",
     "expected": ["recall_tool", "forget_tool"], "cap": 4,
     "why": "先回忆出 memory_id 才能忘，凭描述直接忘会删错"},
    {"query": "把《思考，快与慢》相关的那两篇合成一篇，标题叫「系统一二合集」",
     "expected": ["find_notes_tool", "merge_notes_tool"], "cap": 6,
     "why": "两篇都要先定位到 id，合并顺序与标题都由用户给定"},
]

PROMPT_TMPL = """你是这个个人知识库助手的产品经理，正在为它设计评测用的用户提问。

助手当前可用的工具（名称 + 一句话职责）：
{tool_list}

现在专门为 `{target}` 出题。它的完整说明：
{target_desc}

请生成 {count} 条**用户真的会说出口**的话：

{asks}

要求：
- 口语化，像跟助手随口说话，不要书面腔，不要提「工具」「调用」这类词
- 每条不超过 30 字
- 各条不能是同一句话的改写，场景要明显不同
- **不要编造具体笔记标题**（语料里没有会造成假标注）；要指代时用「那篇讲 XX 的」
- 不要出现「帮我调用」这种机翻腔

严格按下面格式输出，一行一条，不要写别的：
{format_lines}
"""

ASK_PRIMARY = "第 1 条（正例）：这句话只有 `{target}` 能完成。"
ASK_BOUNDARY = "第 {n} 条（边界）：听起来很像该用 `{neighbor}`，但实际必须用 `{target}`。"
ASK_MISSING_ID = (
    "第 {n} 条（缺参数）：用户没有说是哪一篇，只用「那篇」「刚才那个」这类指代 —— "
    "这种话必须先查出候选再动手，不能直接对 `{target}` 猜一个 id。"
)

LABELS = ["正例", "边界", "缺参数"]


def _model_identity(model) -> dict:
    """记录生成模型 —— 原脚本缺这一步，导致 9 月那批金标事后无法追溯用了什么模型"""
    info: dict = {"class": type(model).__name__}
    for attr in ("model_name", "model", "model_id", "model_version"):
        v = getattr(model, attr, None)
        if isinstance(v, str) and v:
            info["name"] = v
            break
    if "name" not in info:
        kw = getattr(model, "model_kwargs", None) or {}
        if isinstance(kw, dict) and kw.get("model"):
            info["name"] = str(kw["model"])
    import os as _os
    info["llm_type"] = _os.getenv("LLM_TYPE", "(未设置)")
    return info


def _tool_list_text(tools: list) -> str:
    """工具清单只给名称 + 首句，避免 prompt 过长把重点稀释"""
    lines = []
    for t in tools:
        first = (t.description or "").strip().split("。")[0]
        lines.append(f"- {t.name}：{first}")
    return "\n".join(lines)


def _build_asks(spec: dict) -> tuple[str, str]:
    """按配置拼出「要几条、分别是什么」，以及对应的输出格式行"""
    asks = [ASK_PRIMARY.format(target=spec["target"])]
    if spec.get("third"):
        asks.append(ASK_BOUNDARY.format(n=2, neighbor=spec["neighbor"], target=spec["target"]))
        asks.append(ASK_MISSING_ID.format(n=3, target=spec["target"]))
        labels = LABELS
    else:
        asks.append(ASK_BOUNDARY.format(n=2, neighbor=spec["neighbor"], target=spec["target"]))
        labels = LABELS[:2]
    return "\n".join(asks), "\n".join(f"{lb}: <一句话>" for lb in labels)


def _parse(text: str, labels: list[str]) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for lb in labels:
        m = re.search(rf"{lb}\s*[:：]\s*(.+)", text)
        out[lb] = m.group(1).strip().strip("「」\"'") if m else None
    return out


def _candidate(spec: dict, idx: int, kind: str, query: str) -> dict:
    return {
        "id": f"c_{idx:02d}_{kind}",
        "target_tool": spec["target"],
        "kind": kind,
        "query": query,
        "difficulty": "tool_chain" if spec["ordered"] else "tool_single",
        "expected_tools": list(spec["expected"]),
        "tool_chain_ordered": spec["ordered"],
        "max_tool_calls": spec["cap"],
        "why_this_tool": spec["why"],
        "should_refuse": False,
        "added_in": "v2-tool-coverage",
        "source": "model",
        "review": {"status": "pending", "issues": []},
    }


async def generate() -> dict:
    from app.agent.agent import agent_factory

    tools = agent_factory._get_default_tools()
    by_name = {t.name: t for t in tools}
    model = agent_factory._create_chat_model(None)
    tool_list = _tool_list_text(tools)

    candidates: list[dict] = []
    for idx, spec in enumerate(TARGETS, 1):
        target = spec["target"]
        target_desc = (by_name[target].description or "").strip() if target in by_name else "(工具未注册)"
        asks, format_lines = _build_asks(spec)
        labels = LABELS if spec.get("third") else LABELS[:2]
        prompt = PROMPT_TMPL.format(
            tool_list=tool_list, target=target, target_desc=target_desc,
            count=len(labels), asks=asks, format_lines=format_lines,
        )
        try:
            resp = await model.ainvoke(prompt)
            text = resp.content if hasattr(resp, "content") else str(resp)
        except Exception as e:  # 单条失败不拖垮整批
            logger.error(f"【生成】{target} 调用失败: {e}")
            continue

        parsed = _parse(str(text), labels)
        for kind, query in parsed.items():
            if not query:
                logger.warning(f"【生成】{target} {kind} 解析失败，跳过")
                continue
            candidates.append(_candidate(spec, idx, kind, query))
        logger.info(f"【生成】{target} 完成 {sum(1 for v in parsed.values() if v)}/{len(labels)} 条")

    # 三步链是硬编码的，不经过模型
    for n, ch in enumerate(CHAIN_SAMPLES, 101):
        candidates.append({
            "id": f"c_{n}_chain",
            "target_tool": ch["expected"][-1],
            "kind": "chain",
            "query": ch["query"],
            "difficulty": "tool_chain",
            "expected_tools": list(ch["expected"]),
            "tool_chain_ordered": True,
            "max_tool_calls": ch["cap"],
            "why_this_tool": ch["why"],
            "should_refuse": False,
            "added_in": "v2-tool-coverage",
            "source": "handwritten",
            "review": {"status": "pending", "issues": []},
        })

    CAND_DIR.mkdir(exist_ok=True)
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "model": _model_identity(model),
        "tool_count": len(tools),
        "candidates": candidates,
    }
    CAND_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def plan() -> None:
    total = 0
    print(f"待覆盖工具 {len(TARGETS)} 个\n")
    for spec in TARGETS:
        n = 3 if spec.get("third") else 2
        total += n
        chain = " → ".join(spec["expected"])
        mode = "有序链" if spec["ordered"] else "单步"
        print(f"  {spec['target']:24s} {n} 条  {mode:4s} {chain}  ≤{spec['cap']} 次")
    print(f"\n三步链（硬编码）{len(CHAIN_SAMPLES)} 条：")
    for ch in CHAIN_SAMPLES:
        total += 1
        print(f"  {' → '.join(ch['expected'])}  ≤{ch['cap']} 次")
    print(f"\n合计候选 {total} 条")


def main() -> None:
    parser = argparse.ArgumentParser(description="为零覆盖工具生成候选样本")
    parser.add_argument("--plan", action="store_true", help="只列清单，不调模型")
    parser.add_argument("--generate", action="store_true", help="生成候选并落盘")
    args = parser.parse_args()

    if args.plan or not (args.plan or args.generate):
        plan()
        return
    payload = asyncio.run(generate())
    model = (payload.get("model") or {}).get("name") or (payload.get("model") or {}).get("class")
    print(f"\n生成 {len(payload['candidates'])} 条候选 → {CAND_PATH}")
    print(f"生成模型: {model}　时间: {payload['generated_at']}")


if __name__ == "__main__":
    main()
