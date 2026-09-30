"""
扩样本：把 golden set 从 30 条扩到覆盖全语料

为什么需要这个脚本
------------------
原 golden_set.py 只抽样 6 篇笔记出题（SAMPLED_NOTE_COUNT = 6），
而语料有 35 篇笔记 + 6 篇知识库文档 → **85% 的语料从未被测**。
后果是：语料里精心造的跨域干扰（10 篇含「复盘」、4 篇含「索引」）
根本没有 query 指向它们，它们不会被召回，干扰也就不发生——
检索实际是在一个「只有 6 篇」的小库里跑，Recall@5 和抗干扰率都是虚的。

本脚本做四件事：
- A 组：给「未被覆盖且长度够」的笔记各补一条中等难度 query
- B 组：给 6 篇知识库文档各补一条（原脚本完全没有知识库出题路径，
        双源检索这个核心特性一行样本都没有）
- C 组：补四个从未被测的工具（create_note / get_document_detail /
        get_related_notes / mark_reviewed）
- D 组：补多来源样本（原 18 条检索样本全是单来源，
        真实场景常需跨多篇综合）

质量闸门（生成后自动跑，不过就丢弃）
------------------------------------
1. 词汇重合度 ≥ MIN_OVERLAP：query 与标准原文的字符 bigram 重合比。
   低于阈值说明 query 里的细节是模型编的、原文根本没有，
   这种样本测的不是检索能力是运气（原 q_014 是 0.0%，
   实测中它就是唯一漏检的那条）。
2. ground_truth_title 必须真实存在于语料。
3. 干扰项标题必须真实存在于语料（不存在会让抗干扰率静默失效）。

用法
----
    python -m eval.expand_golden_set --plan       # 只列考点清单，不调模型
    python -m eval.expand_golden_set --generate   # 生成候选，落盘待审（不入库）
    python -m eval.expand_golden_set --write      # 通过闸门的候选写回 golden_set.json
"""

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv

from app.core.logger_handler import logger
from eval.corpus_utils import parse_query_triplet

# 质量闸门已抽到公共模块（两个出题脚本共用一套口径）。
# 本文件保留同名转发，避免调用点全部改写、也避免两处阈值各改各的。
from eval.golden_quality import (
    CROSS_DOMAIN_KEYWORDS,
    MIN_NOTE_LENGTH_FOR_QUERY,
    MIN_OVERLAP,
    MIN_OVERLAP_MULTI,
    category_of,
    cjk_bigrams,
    find_distractors,
    overlap_ratio,
    source_text,
    validate,
)

load_dotenv()

CORPUS_PATH = Path(__file__).parent / "corpus.json"
INDEX_PATH = Path(__file__).parent / "corpus_index.json"
GOLDEN_PATH = Path(__file__).parent / "golden_set.json"
CANDIDATES_PATH = Path(__file__).parent / "golden_set.candidates.json"

__all__ = [
    "CROSS_DOMAIN_KEYWORDS",
    "MIN_NOTE_LENGTH_FOR_QUERY",
    "MIN_OVERLAP",
    "MIN_OVERLAP_MULTI",
    "category_of",
    "cjk_bigrams",
    "find_distractors",
    "overlap_ratio",
    "source_text",
    "validate",
]


# ---------------------------------------------------------------- 语料读取


def load_corpus() -> dict:
    return json.loads(CORPUS_PATH.read_text(encoding="utf-8"))


def load_index() -> dict:
    return json.loads(INDEX_PATH.read_text(encoding="utf-8"))


def existing_ground_truths(golden: list[dict]) -> set[str]:
    return {r.get("ground_truth_title") for r in golden if r.get("ground_truth_title")}


def uncovered_notes(corpus: dict, golden: list[dict]) -> list[dict]:
    """未被现有样本覆盖、且长度够出题的笔记"""
    covered = existing_ground_truths(golden)
    return [
        n for n in corpus["notes"]
        if n["title"] not in covered and len(n.get("content", "")) >= MIN_NOTE_LENGTH_FOR_QUERY
    ]


# ---------------------------------------------------------------- 出题


def build_medium_prompt(doc: dict, is_kb: bool) -> str:
    """只出中等难度：同义改写，不出现原文关键词。

    一条 query 对应一次模型调用——扩 22 篇只要 22 次，
    比每篇出三档（66 次）便宜得多，而覆盖率是同一个目标。
    """
    kind = "知识库文档" if is_kb else "笔记"
    content = doc["content"][:1200]
    return f"""下面是某篇{kind}的内容。假设你是它的作者，
现在你想找回这段内容，但你记不清原文怎么写的了。

请生成 1 条你会问知识库助手的话：

要求：
- 同义改写，**不要出现原文里的术语关键词**（例：原文讲「索引失效」，
  你可以问「数据库查询很慢要怎么优化来着」）
- 但要保留原文里真实存在的具体对象/场景，不要编造原文没有的细节
- 像真人对助手说话，口语化，不超过 30 字
- 只输出问题本身，不要写解释、不要加引号

严格按下面格式输出，不要写任何其他内容：
中等: <问题>

标题：{doc['title']}
正文：
{content}
"""


async def generate_queries(docs: list[tuple[dict, bool]]) -> list[dict]:
    """批量生成中等难度 query"""
    from app.agent.agent import agent_factory

    model = agent_factory._create_chat_model(None)
    out = []
    for doc, is_kb in docs:
        response = await model.ainvoke(build_medium_prompt(doc, is_kb))
        text = response.content if hasattr(response, "content") else str(response)
        triplet = parse_query_triplet(text)
        query = (triplet or {}).get("中等") or (triplet or {}).get("medium")

        if not query:
            # 备选解析：模型可能只写了一行「中等: xxx」之外的形式
            m = re.search(r"中等\s*[:：]\s*(.+)", text)
            query = m.group(1).strip() if m else None
        if not query:
            logger.warning(f"【出题】解析失败，跳过: {doc['title']}")
            continue
        out.append({"title": doc["title"], "query": query.strip(), "is_kb": is_kb})
    return out


# ---------------------------------------------------------------- C 组：工具型固定样本

# 注意 get_related_notes / mark_reviewed / get_document_detail 都要先拿到
# note_id 或 source_id，所以它们的正确行为是「先检索再调」，
# expected_tool 单值装不下，用 expected_tool_sequence 表示调用链。
TOOL_SAMPLES = [
    # --- create_note：沉淀闭环，产品方案的核心卖点，原先零样本 ---
    ("帮我把今天跟老王对齐的积分体系排期记下来", "create_note", ["create_note_tool"]),
    ("这条值得存一下：CDN 缓存命中率低的时候先查 Cache-Control", "create_note", ["create_note_tool"]),
    ("记个笔记，标题就叫「消息队列选型待办」", "create_note", ["create_note_tool"]),
    # --- get_document_detail：两级检索的第二跳 ---
    ("把《CDN 缓存策略梳理》那篇完整内容给我看看", "retrieval_detail",
     ["search_knowledge_tool", "get_document_detail_tool"]),
    ("《从故障复盘到认知复盘》我只看到摘要，全文给我", "retrieval_detail",
     ["search_knowledge_tool", "get_document_detail_tool"]),
    ("PostgreSQL 索引那篇别只给我片段，全文发我", "retrieval_detail",
     ["search_knowledge_tool", "get_document_detail_tool"]),
    # --- get_related_notes：关联推荐 ---
    ("《CDN 缓存策略梳理》相关的笔记还有哪些", "related",
     ["search_knowledge_tool", "get_related_notes_tool"]),
    ("跟记账系统那篇思路接近的笔记，帮我找几篇", "related",
     ["search_knowledge_tool", "get_related_notes_tool"]),
    # --- mark_reviewed：复习闭环 ---
    ("《CDN 缓存策略梳理》这篇我复习完了", "mark_reviewed",
     ["search_knowledge_tool", "mark_reviewed_tool"]),
    ("断舍离那篇今天回顾过了，帮我标记一下", "mark_reviewed",
     ["search_knowledge_tool", "mark_reviewed_tool"]),
]

# --- D 组：多来源样本（原 18 条检索样本全是单来源）---
#
# 多来源样本的期望组必须满足两条，否则指标两头错：
#   1. query 要**收窄**到能穷尽——"索引相关的笔记"这种泛问法，
#      语料里有 19 篇提及索引，根本列不完。
#   2. 期望组要**完备**——漏一篇就低估召回，多一篇就放水。
#
# 每条都带一条 rule，写清楚"期望组是怎么划出来的"，
# 便于人工复核，而不是把标注当成不可验证的事实。
MULTI_SOURCE_SAMPLES = [
    ("我那套复盘模板和双轨复盘那篇，都找出来",
     ["技术复盘模板 & 实例",
      "从故障复盘到认知复盘：我的双轨学习法实践"],
     "期望组 = 语料中唯二讲复盘「方法论」的。其余含「复盘」的 4 篇"
     "（Q3 线上故障复盘 / Q3订单超时故障复盘草稿 / 骑行事故复盘 / Q3 OKR 复盘）"
     "都是单次事件实例，不回答「方法」，不算。"),

    ("以索引为主题的笔记有哪些，都列出来",
     ["数据库索引 vs 书籍索引：两种“检索结构”的思考",
      "PostgreSQL 索引策略实战：何时建、建什么、怎么避坑",
      "主题阅读实践：如何高效利用书籍索引"],
     "期望组 = 标题含「索引」且正文 ≥250 字的 3 篇。"
     "两处排除均已确认：①《碎片：索引问题速记》仅 128 字，短文本向量化天然吃亏，"
     "当多来源答案对检索系统不公平；②《PostgreSQL 查询计划深度解析》正文「索引」"
     "出现 13 次但主题是 EXPLAIN，不算以索引为主题。"),

    ("《思考，快与慢》我记过哪几篇",
     ["《思考，快与慢》读书碎片",
      "《思考，快与慢》精读笔记：系统一与系统二的日常博弈"],
     "期望组 = 标题含书名的 2 篇。正文提及该书但非专记的不算"
     "（如《深度整合》《费曼学习法实操记录》）。"),

    ("记账相关的笔记都找出来",
     ["记账App选型对比（随手记 vs MoneyWiz）",
      "读书笔记：《认知天性》与记账系统的交叉启发",
      "5月记账复盘 & 骑行装备清点"],
     "期望组 = 标题含「记账」的全部 3 篇。"),
]


def build_tool_samples(start_index: int) -> list[dict]:
    records = []
    counter = start_index
    for query, difficulty, tools in TOOL_SAMPLES:
        counter += 1
        records.append({
            "id": f"q_{counter:03d}",
            "query": query,
            "difficulty": difficulty,
            "expected_tool": tools[0],
            "expected_tool_sequence": tools,
            "expected_source_ids": [],
            "should_refuse": False,
            "ground_truth_title": None,
            "notes": f"工具型样本，期望调用链 {' → '.join(tools)}",
        })
    return records


def build_multi_source_samples(start_index: int) -> list[dict]:
    records = []
    counter = start_index
    for query, titles, rule in MULTI_SOURCE_SAMPLES:
        counter += 1
        records.append({
            "id": f"q_{counter:03d}",
            "query": query,
            "difficulty": "multi_source",
            "expected_tool": "search_knowledge_tool",
            "expected_tool_sequence": ["search_knowledge_tool"],
            "expected_source_ids": [],
            "expected_source_titles": titles,
            "should_refuse": False,
            "ground_truth_title": titles[0],
            "notes": f"多来源样本，期望命中 {len(titles)} 篇。{rule}",
        })
    return records


# ---------------------------------------------------------------- 主流程


def plan(corpus: dict, index: dict, golden: list[dict]) -> None:
    """只列考点清单，不调模型"""
    notes = uncovered_notes(corpus, golden)
    covered = existing_ground_truths(golden)
    kb = [d for d in corpus.get("kb_docs", []) if d["title"] not in covered]

    print("\n=== 扩样本考点清单 ===\n")
    print(f"现有样本：{len(golden)} 条")
    print(f"已覆盖标准来源：{len(covered)} 篇\n")

    print(f"A 组 · 笔记覆盖（{len(notes)} 条，各出 1 条中等难度）")
    for i, n in enumerate(notes, 1):
        cat = category_of(index, n["title"])
        print(f"  {i:2d}. [{cat:8s}] {n['title']}")

    print(f"\nB 组 · 知识库文档（{len(kb)} 条，双源检索）")
    for i, d in enumerate(kb, 1):
        print(f"  {i:2d}. [knowledge] {d['title']}")

    print(f"\nC 组 · 工具型（{len(TOOL_SAMPLES)} 条，补四个从未被测的工具）")
    for query, difficulty, tools in TOOL_SAMPLES:
        print(f"  [{difficulty:16s}] {query}")
        print(f"        期望调用链: {' → '.join(tools)}")

    print(f"\nD 组 · 多来源（{len(MULTI_SOURCE_SAMPLES)} 条）")
    for query, titles, rule in MULTI_SOURCE_SAMPLES:
        print(f"  Q: {query}")
        for t in titles:
            print(f"        - {t}")
        print(f"        判定规则: {rule}")

    total = len(golden) + len(notes) + len(kb) + len(TOOL_SAMPLES) + len(MULTI_SOURCE_SAMPLES)
    print(f"\n合计：{len(golden)} + {len(notes) + len(kb) + len(TOOL_SAMPLES) + len(MULTI_SOURCE_SAMPLES)} = {total} 条")
    print(f"模型调用：{len(notes) + len(kb)} 次（A+B 组，C/D 组为固定样本）")


async def generate(corpus: dict, index: dict, golden: list[dict]) -> list[dict]:
    """生成 A/B 组候选，跑质量闸门，落盘待审（不入库）"""
    notes = uncovered_notes(corpus, golden)
    covered = existing_ground_truths(golden)
    kb = [d for d in corpus.get("kb_docs", []) if d["title"] not in covered]

    docs = [(n, False) for n in notes] + [(d, True) for d in kb]
    logger.info(f"【扩样本】待出题 {len(docs)} 篇（笔记 {len(notes)} + 知识库 {len(kb)}）")

    generated = await generate_queries(docs)

    start = len(golden)
    candidates, rejected = [], []
    candidates_for_review: dict[str, list[str]] = {}
    for i, item in enumerate(generated):
        record = {
            "id": f"q_{start + i + 1:03d}",
            "query": item["query"],
            "difficulty": "medium",
            "expected_tool": "search_knowledge_tool",
            "expected_tool_sequence": ["search_knowledge_tool"],
            "expected_source_ids": [],
            "expected_source_titles": [item["title"]],
            "should_refuse": False,
            "ground_truth_title": item["title"],
            "notes": f"反向生成自《{item['title']}》"
                     + ("（知识库文档，测双源检索）" if item["is_kb"] else ""),
        }
        # 干扰项**不自动入库**：自动规则按 category 判跨域，实测与手工标注
        # 对不上（如「家庭收纳」两篇同为 life 类被误排除），静默写入会让
        # 抗干扰率失真。改为只产出候选清单，人工确认后再补。
        candidates_for_review[item["title"]] = find_distractors(item["title"], corpus, index)
        ok, reason = validate(record, corpus, index)
        if ok:
            candidates.append(record)
        else:
            record["_reject_reason"] = reason
            rejected.append(record)

    # C/D 组是固定样本，也要过一遍闸门（多来源有标准来源，要查重合度）
    counter = start + len(candidates)
    fixed = build_tool_samples(counter)
    fixed += build_multi_source_samples(counter + len(fixed))
    for r in fixed:
        ok, reason = validate(r, corpus, index)
        if ok:
            candidates.append(r)
        else:
            r["_reject_reason"] = reason
            rejected.append(r)

    CANDIDATES_PATH.write_text(
        json.dumps({
            "candidates": candidates,
            "rejected": rejected,
            "distractor_candidates_for_review": candidates_for_review,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"\n干扰项候选（{len(candidates_for_review)} 篇，待人工确认后补入）：")
    for title, ds in candidates_for_review.items():
        print(f"  《{title[:26]}》→ {len(ds)} 条")

    print("\n=== 生成结果 ===")
    print(f"  通过闸门：{len(candidates)} 条")
    print(f"  被拒     ：{len(rejected)} 条")
    for r in rejected:
        print(f"    ✗ {r['id']} {r['query'][:30]} —— {r['_reject_reason']}")
    print(f"\n候选已写入 {CANDIDATES_PATH}（**未入库**，待你过目）")
    return candidates


def write_back(golden: list[dict]) -> None:
    """把通过闸门的候选写回 golden_set.json"""
    if not CANDIDATES_PATH.exists():
        print("没有候选文件，请先跑 --generate")
        return
    data = json.loads(CANDIDATES_PATH.read_text(encoding="utf-8"))
    merged = golden + [r for r in data["candidates"] if not r.get("_reject_reason")]
    GOLDEN_PATH.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"✅ 已入库，golden set 现有 {len(merged)} 条")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", action="store_true", help="只列考点清单，不调模型")
    parser.add_argument("--generate", action="store_true", help="生成候选，落盘待审")
    parser.add_argument("--write", action="store_true", help="候选写回 golden_set.json")
    args = parser.parse_args()

    corpus = load_corpus()
    index = load_index()
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))

    if args.plan:
        plan(corpus, index, golden)
    elif args.generate:
        await generate(corpus, index, golden)
    elif args.write:
        write_back(golden)
    else:
        parser.print_help()


if __name__ == "__main__":
    if sys.platform == "win32":
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    asyncio.run(main())
