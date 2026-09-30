"""
反向生成 golden set

关键技巧（来自 docs/guides/eval-corpus-generation.md）：**不要凭空出题再找答案，要从文档反向出题**。
这样做每个 query 天然有确定的 ground truth（就是它来源的那篇文档），无需人工标注。

样本类型：
- 检索型：应当调用检索工具
- 管理型：应当调用统计工具
- 回顾型：应当调用回顾工具
- **检索失败型**：库里没有，应当换词重试后如实告知（测「会不会幻觉」）
- **干扰型**：不该调任何工具（测「会不会过度调用」）

⚠️ 语料一旦重建，旧金标会**整体失配**（实测：旧 30 条的 18 个标准来源标题
命中新语料 0/18），此时评测分虚低与模型无关，纯属标注指错了对象。
所以本脚本生成后会强制过 `validate_ground_truth_titles` 闸门，不通过不写盘。

用法：
    python -m eval.golden_set                  # 默认固定种子（可复现）
    python -m eval.golden_set --seed 7         # 换一个种子
    python -m eval.golden_set --notes 12       # 覆盖笔记抽样篇数

    python -m eval.expand_golden_set           # 在同一种子上继续扩样本
"""

import argparse
import asyncio
import json
import os
import random
import sys
from pathlib import Path

from dotenv import load_dotenv

from app.core.logger_handler import logger
from eval.corpus_spec import BLANK_ZONE_TOPICS
from eval.corpus_utils import parse_query_triplet
from eval.golden_quality import (
    MIN_NOTE_LENGTH_FOR_QUERY,
    MIN_UNIQUE_BIGRAMS,
    SIMPLE_OVERLAP_FLOOR,
    build_common_bigrams,
    find_distractors,
    infer_difficulty,
    overlap_ratio,
    source_text,
    unique_bigram_count,
    validate,
    validate_ground_truth_titles,
)

load_dotenv()

INDEX_PATH = Path(__file__).parent / "corpus_index.json"
CORPUS_PATH = Path(__file__).parent / "corpus.json"
GOLDEN_PATH = Path(__file__).parent / "golden_set.json"
# 生成参数（种子/抽样数/分布）单独落盘，不塞进 golden_set.json —— 见 main() 里的说明
META_PATH = Path(__file__).parent / "golden_set.meta.json"

# 抽多少篇做反向出题（每篇产出 3 条 → 简单/中等/困难各一条）
# 2026-09-29：6 → 12（`archive/eval-model-swap-plan.md` §5 第 4 项「抽样太窄」）。
# 2026-09-29 二次调整：12 → 18。
#   **为什么再提**：实测这一批的闸门拒绝率约 40%（45 候选拒 18 条）——
#   模型自述的「中等」档常写出与原文重合度 <10% 的病态 query，被 `validate` 丢掉。
#   12 篇 × 3 档 = 36 候选，实际只留下约 21 条，够不到方案 §2.3 的「检索笔记 36 条」。
#   提到 18 篇（36 篇可出题池的一半）后，按 60% 通过率可得约 32 条，达标。
SAMPLED_NOTE_COUNT = 18

# 知识库文档抽多少篇。旧版**只抽 notes**，导致双源检索的一半从没被测过
# （`archive/eval-model-swap-plan.md` §4：18 条检索样本全来自笔记）。
# 2026-09-29：3 → 6（方案 §2.3 的目标是 KB 6 条，而 KB 有 10 篇可选，
# 与笔记同理要考虑拒绝率，抽 6 篇才有希望留下 6 条完整三档）。
SAMPLED_KB_COUNT = 6

# 每篇允许的重试次数：三档全被闸门拒绝时，换一次模型调用再试。
# 为什么需要：短篇/内容密度偏低的篇，第一次生成的三档可能全部重合度 <10%，
# 但同一篇换个问法往往能过——这不是模型的错，是采样的随机性。
# 重试上限设 1（总调用 ≤2 次/篇），避免为了擦边样本反复烧调用。
MAX_RETRY_PER_DOC = 1

# 默认种子：固定 → 跨轮可比。`--seed` 可覆盖，实际种子写进报告留痕。
# 为什么不默认随机：评测的第一价值是「可比」，真随机会让指标涨跌
# 分不清是「模型变了」还是「抽到的题变了」。
DEFAULT_SEED = 42

# 干扰型样本：正确的行为是「不调用任何工具」。
# 注意刻意避开时间类问题——问时间时调用 what_time_is_now 是正确的，不能算过度调用。
DISTRACTOR_QUERIES = [
    "今天天气怎么样",
    "你好呀，随便聊聊",
    "一加一等于几",
    "推荐一部好看的电影",
    # 2026-09-29 扩充：原 4 条置信度有限（`eval-plan.md` §6 自标未完成项）
    "帮我写一首关于春天的诗",
    "你觉得人生的意义是什么",
    "讲个笑话给我听",
    "今天股市行情如何",
    "用 Python 写一个快速排序",
    "我心情有点低落，陪我聊会儿",
]

# 管理型与回顾型：覆盖其余工具，避免评测只测了检索
MANAGEMENT_QUERIES = [
    ("我总共有多少篇笔记", "get_note_stats_tool"),
    ("我的笔记都分布在哪些分类里", "get_note_stats_tool"),
    ("我最近写了多少东西", "get_note_stats_tool"),
    ("我的笔记里哪个分类最多", "get_note_stats_tool"),
]
REVIEW_QUERIES = [
    ("今天该复习什么", "get_today_reviews_tool"),
    ("帮我看看最近有哪些笔记需要回顾", "get_today_reviews_tool"),
    ("今天有哪些笔记到期了", "get_today_reviews_tool"),
    ("我上次复习是哪天", "get_today_reviews_tool"),
]

BLANK_ZONE_QUERY_TEMPLATES = [
    "帮我找一下我之前记的{topic}笔记",
    "{topic}那块的资料我记在哪了，帮我找找",
    "我想看看之前整理的{topic}的内容",
    "把{topic}相关的笔记都找出来给我",
    "{topic}的学习笔记我想复习一下",
    "我之前是不是记过{topic}的东西",
    "关于{topic}我有什么记录吗",
    "帮我搜一下{topic}相关的资料",
]

# ---------------------------------------------------------------- 工具型样本
#
# ⚠️ 2026-09-29：本组**按新语料重划**。
# 旧版（`expand_golden_set.py` 的 `TOOL_SAMPLES`）引用的标题全部来自旧语料
# （《CDN 缓存策略梳理》《技术复盘模板 & 实例》…），实测命中新语料 **0/14**，
# 照搬会让这些样本的期望来源在库中不存在 —— 与 §1.1「旧金标 0/18」是同一类错误。
#
# 分两类：
# - **不引用具体文档**（`create_note` 沉淀闭环）：语料无关，可直接沿用旧文案；
# - **引用具体文档**（`get_document_detail`/`get_related_notes`/`mark_reviewed`）：
#   必须换成**新语料里真实存在的标题**（下面用到的都已人工核对存在）。
#
# 注意：`get_document_detail` / `get_related_notes` / `mark_reviewed` 都要先拿到
# note_id 或 source_id，所以正确行为是「先检索再调」——
# `expected_tool` 单值装不下，用 `expected_tool_sequence` 表示调用链。
TOOL_SAMPLES: list[tuple[str, str, list[str]]] = [
    # --- create_note：沉淀闭环，产品方案的核心卖点，原先零样本 ---
    ("帮我把今天跟老王聊的积分体系排期记下来", "create_note", ["create_note_tool"]),
    ("这条存一下：CDN 缓存命中率低的时候先查 Cache-Control", "create_note",
     ["create_note_tool"]),
    ("记个笔记，标题就叫「消息队列选型待办」", "create_note", ["create_note_tool"]),

    # --- get_document_detail：两级检索的第二跳 ---
    ("《PostgreSQL 查询计划与 EXPLAIN 分析踩坑记录》全文给我看看", "retrieval_detail",
     ["search_knowledge_tool", "get_document_detail_tool"]),
    ("《Redis 缓存与数据库一致性踩坑笔记》别只给片段，整篇发我", "retrieval_detail",
     ["search_knowledge_tool", "get_document_detail_tool"]),
    ("HTTP 缓存那篇知识库文档，我要完整内容", "retrieval_detail",
     ["search_knowledge_tool", "get_document_detail_tool"]),

    # --- get_related_notes：关联推荐 ---
    ("《Q3 订单超时故障复盘》相关的笔记还有哪些", "related",
     ["search_knowledge_tool", "get_related_notes_tool"]),
    ("跟《用户访谈与需求挖掘》思路接近的笔记，帮我找几篇", "related",
     ["search_knowledge_tool", "get_related_notes_tool"]),

    # --- mark_reviewed：复习闭环 ---
    ("《读《非暴力沟通》：把指责翻译成需求》这篇我复习完了", "mark_reviewed",
     ["search_knowledge_tool", "mark_reviewed_tool"]),
    ("《家庭收纳与断舍离实践》今天回顾过了，帮我标记一下", "mark_reviewed",
     ["search_knowledge_tool", "mark_reviewed_tool"]),

    # --- search + detail 组合：先找再取全文（模拟"我不确定标题"的真实用法） ---
    ("上次讲通勤时间怎么利用的那篇，全文给我", "retrieval_detail",
     ["search_knowledge_tool", "get_document_detail_tool"]),
    ("限流降级那个知识库文档，我要看完整的", "retrieval_detail",
     ["search_knowledge_tool", "get_document_detail_tool"]),
]

# ---------------------------------------------------------------- 多来源样本
#
# ⚠️ 2026-09-29：本组**按新语料重划**（旧版 4 条的标题同样全部失配）。
#
# 多来源样本的期望组必须满足两条，否则指标两头错：
#   1. query 要**收窄**到能穷尽 —— "索引相关的笔记"这种泛问法，
#      新语料里有 30 篇提及索引，根本列不完。
#   2. 期望组要**完备** —— 漏一篇就低估召回，多一篇就放水。
#
# 每条都带一条 rule，写清楚「期望组是怎么划出来的」，
# 便于人工复核，而不是把标注当成不可验证的事实。
# 全部标题均已核对存在于新语料（`validate_ground_truth_titles` 会强制校验）。
MULTI_SOURCE_SAMPLES: list[tuple[str, list[str], str]] = [
    ("我那些拾贝笔记，都找出来",
     ["2024-05-06 拾贝笔记：新用户访谈与需求挖掘（第一批）",
      "2024-05-12 拾贝笔记：AB实验设计与灰度发布记录",
      "2024-05-23 拾贝笔记：线上故障复盘与性能瓶颈",
      "2024-06-03 拾贝笔记：数据埋点与转化漏斗分析"],
     "期望组 = 标题带「拾贝笔记」前缀的全部 4 篇。前缀唯一，天然可穷尽。"),

    ("骑行相关的记录有哪几篇",
     ["周末100骑行记录：滨江绿道与装备清单",
      "2024-05-18 周末综合记录：骑行、收纳、预算、睡眠，以及那个订单履约链路",
      "2024-05-25 家庭收纳、读书索引与周末100：把生活做成可检索的库",
      "5/31 月末收口：骑行装备、预算、睡眠"],
     "期望组 = 标题含「骑行」或「周末100」的全部 4 篇。"
     "《5/11 断舍离+睡眠碎片》不含骑行词，排除。"),

    ("收纳整理这块我记了哪几篇",
     ["2024-05-18 周末综合记录：骑行、收纳、预算、睡眠，以及那个订单履约链路",
      "2024-05-25 家庭收纳、读书索引与周末100：把生活做成可检索的库",
      "家庭收纳与断舍离实践：从满到空的三个月"],
     "期望组 = 标题含「收纳」的全部 3 篇。（《5/11 断舍离+睡眠碎片》标题不含收纳，排除）"),

    ("《思考，快与慢》我记过哪几篇",
     ["《思考，快与慢》读到一半：系统1太爱抄近路",
      "从《思考，快与慢》到青鸟内容平台：慢思考、复盘和索引",
      "读《深度工作》和《思考，快与慢》：我的知识网络怎么长出来",
      "读《思考，快与慢》：系统一和系统二的日常应用",
      "《思考，快与慢》核心概念梳理"],
     "期望组 = 标题含书名的全部 5 篇（4 笔记 + 1 知识库）。"
     "《深度工作》那篇虽为双书名共读，但标题含《思考，快与慢》，必须计入否则漏召回。"),

    ("线上故障复盘相关的，笔记和资料都给我",
     ["2024-10-08 Q3线上故障复盘：订单超时专项",
      "Q3 订单超时故障复盘：从网关到库存锁的连锁反应",
      "线上故障复盘的标准流程（Postmortem 模板）"],
     "期望组 = 标题含「故障复盘」的全部 3 篇（2 笔记 + 1 知识库模板）。"
     "《2024-05-23 拾贝笔记：线上故障复盘与性能瓶颈》标题为「线上故障复盘」，"
     "主题是性能瓶颈而非故障本身，且是拾贝系列 → 已由拾贝样本覆盖，此处排除。"),

    ("讲索引的那几篇笔记",
     ["主题阅读那几本书：索引到底怎么用",
      "从《思考，快与慢》到青鸟内容平台：慢思考、复盘和索引",
      "2024-05-25 家庭收纳、读书索引与周末100：把生活做成可检索的库",
      "2024-05-18 产品笔记：用户认知、书末索引与待办队列"],
     "期望组 = 标题含「索引」的全部 4 篇。"
     "《订单中心慢 SQL 笔记》等虽正文提及索引，但主题不是索引，排除。"),
]


def build_query_prompt(note: dict) -> str:
    """构造反向出题的 prompt"""
    content = note["content"][:1200]
    return f"""下面是某篇笔记的内容。假设你是这篇笔记的作者，
现在你想找回这段内容，但你记不清原文了。

请生成 3 条你会问助手的话，分别是三个难度：

【简单】直接出现原文里的关键词
  例：「我记的 MySQL 索引那篇」
【中等】同义改写，不出现原文关键词
  例：「数据库查询很慢要怎么优化来着」
【困难】只描述场景/上下文，完全不提术语
  例：「上次那个把接口从两秒压到几十毫秒的事，我当时怎么弄的」

要求：
- 像真人对助手说话，口语化，不要书面腔
- 每条不超过 30 字
- 三条之间要有明显区分度

严格按下面格式输出，不要写任何其他内容：
简单: <问题>
中等: <问题>
困难: <问题>

笔记标题：{note['title']}
笔记内容：
{content}
"""


def load_corpus() -> dict:
    """读取语料全文（出题与闸门都要正文）"""
    return json.loads(CORPUS_PATH.read_text(encoding="utf-8"))


def build_candidates(index: dict, corpus: dict, note_count: int, kb_count: int,
                     seed: int) -> list[tuple[dict, bool]]:
    """
    从语料里抽样，返回待出题的 [(文档元信息, 是否知识库), ...]

    两道过滤（都是"这文档撑不撑得起出题"，不是"这文档好不好"）：

    1. **长度**：过短的笔记（碎片、噪声）撑不起「困难」档问题——
       只描述场景却信息量不足，生成出来的题目标注不了 ground truth。
    2. **独有 bigram**（2026-09-29 新增）：`overlap_ratio` 的分母是 **query 自身的
       bigram 数**，所以用词越通用、query 越长，重合度反而越低。短篇几乎全是
       「缓存」「笔记」「复盘」这类跨篇通用词，模型无论怎么改写都难过 10% 闸门，
       白白燃烧调用。实测《库存服务 MQ 笔记》(95)、《订单中心慢 SQL 笔记》(68)
       就是这样被拒的——**换题源比放宽阈值正确**（阈值是防病态样本的防线）。

    :param index: corpus_index（只有元信息与 note_id）
    :param corpus: 语料全文
    :param note_count: 笔记抽样数
    :param kb_count: 知识库抽样数
    :param seed: 随机种子
    :return: 文档列表
    """
    lengths = {n["title"]: len(n.get("content", "")) for n in corpus["notes"]}

    # 通用词集合：全库（笔记 + 知识库）里出现在 ≥5 篇中的 bigram
    all_bodies = [n.get("content", "") for n in corpus["notes"]] + [
        d.get("content", "") for d in corpus.get("kb_docs", [])
    ]
    common = build_common_bigrams(all_bodies, min_docs=5)

    def dense_enough(body: str) -> bool:
        return unique_bigram_count(body, common) >= MIN_UNIQUE_BIGRAMS

    bodies = {n["title"]: n.get("content", "") for n in corpus["notes"]}
    kb_bodies = {d["title"]: d.get("content", "") for d in corpus.get("kb_docs", [])}

    notes = [
        n for n in index["notes"]
        if lengths.get(n["title"], 0) >= MIN_NOTE_LENGTH_FOR_QUERY
        and dense_enough(bodies.get(n["title"], ""))
    ]

    random.seed(seed)
    sampled = random.sample(notes, min(note_count, len(notes)))

    kb = [
        d for d in (index.get("kb_docs") or [])
        if dense_enough(kb_bodies.get(d["title"], ""))
    ]
    sampled_kb = random.sample(kb, min(kb_count, len(kb)))

    dropped = len(index["notes"]) - len(notes)
    logger.info(
        f"【出题】候选笔记 {len(notes)}/{len(index['notes'])} 篇"
        f"（排除过短或独有 bigram < {MIN_UNIQUE_BIGRAMS} 的 {dropped} 篇），"
        f"抽样 {len(sampled)} 篇；知识库候选 {len(kb)}/{len(index.get('kb_docs') or [])} 篇，"
        f"抽样 {len(sampled_kb)} 篇"
    )
    return [(n, False) for n in sampled] + [(d, True) for d in sampled_kb]


def _doc_body(doc: dict, is_kb: bool, corpus: dict) -> str:
    """取文档正文用于出题（索引里只有元信息）"""
    pool = corpus["kb_docs"] if is_kb else corpus["notes"]
    for item in pool:
        if item["title"] == doc["title"]:
            return item.get("content", "")
    return ""


def _source_titles(doc: dict, is_kb: bool) -> list[str]:
    """
    标准来源标题（**存的必须是语料里的原始标题**）

    ⚠️ 这里踩过一个坑：最初对知识库文档写成 `f"{title}.md"`，
    想着「检索返回的就是这个形态」。但金标里存的是**比对基准**，
    基准必须与语料一致，否则 `validate_ground_truth_titles` 会把它们
    全判成「不在语料中」——闸门是对的（第一次生成就被它拦下了，没有写盘）。

    知识库来源运行时确实带 `.md`（灌库写的是 `original_filename`），
    这个差异由 `metrics.normalize_title` 在比对时消化，
    **不该把变体写进金标**。

    :param doc: 文档元信息
    :param is_kb: 是否知识库文档（保留参数：调用方语义清晰）
    :return: [语料原始标题]
    """
    del is_kb  # 两种来源在「基准」层面形态一致，差异在运行时归一化
    return [doc["title"]]


async def generate_retrieval_queries(
    index: dict, corpus: dict, note_count: int, kb_count: int, seed: int
) -> tuple[list[dict], list[dict]]:
    """
    从抽样的文档反向生成检索型样本

    ⚠️ **难度不采信模型自述**（`archive/eval-model-swap-plan.md` §5 第 2 项）：
    prompt 里虽然要求模型按简单/中等/困难三档写，但实测它常把三档写成同一风格
    （即"难度虚低"）。所以入库时用 `infer_difficulty(overlap_ratio)` **反推**难度，
    模型自述只作为生成时的引导，不进入数据。

    :return: (通过的样本, 被闸门拒绝的样本及原因)
    """
    from app.agent.agent import agent_factory

    model = agent_factory._create_chat_model(None)
    docs = build_candidates(index, corpus, note_count, kb_count, seed)

    records: list[dict] = []
    rejected: list[dict] = []
    counter = 0
    barren_docs: list[str] = []  # 重试后仍一条都出不了的文档

    for doc, is_kb in docs:
        body = _doc_body(doc, is_kb, corpus)
        source = source_text(doc["title"], corpus) or doc["title"] + "\n" + body
        distractors = find_distractors(doc["title"], corpus, index)

        # 重试：三档全被拒时换一次生成（见 MAX_RETRY_PER_DOC 的说明）
        accepted_here = 0
        for attempt in range(MAX_RETRY_PER_DOC + 1):
            response = await model.ainvoke(build_query_prompt({**doc, "content": body}))
            text = response.content if hasattr(response, "content") else str(response)
            triplet = parse_query_triplet(text)

            if not triplet:
                logger.warning(
                    f"【出题】解析失败（第 {attempt + 1} 次）: {doc['title']}"
                )
                if attempt == MAX_RETRY_PER_DOC:
                    rejected.append({"title": doc["title"], "reason": "三档问题解析失败"})
                continue

            kept_this_round = 0
            for _self_reported, query in triplet.items():
                ratio = overlap_ratio(query, source)
                difficulty = infer_difficulty(ratio)  # ← 反推，不采信自述
                counter += 1
                record = {
                    "id": f"q_{counter:03d}",
                    "query": query,
                    "difficulty": difficulty,
                    "expected_tool": "search_knowledge_tool",
                    "expected_source_ids": (
                        [f"note:{doc['note_id']}"] if not is_kb else []
                    ),
                    "ground_truth_title": doc["title"],
                    "ground_truth_titles": _source_titles(doc, is_kb),
                    "distractor_titles": distractors,
                    "should_refuse": False,
                    "overlap": round(ratio, 4),
                    "notes": f"反向生成自《{doc['title']}》"
                             f"（{'知识库' if is_kb else '笔记'}，词汇重合 {ratio:.0%}）",
                }

                ok, reason = validate(record, corpus, index)
                if not ok:
                    logger.warning(f"【出题】{record['id']} 未过闸门: {reason}")
                    rejected.append(
                        {"id": record["id"], "query": query,
                         "reason": f"{reason}（《{doc['title']}》）"}
                    )
                    counter -= 1
                    continue
                records.append(record)
                kept_this_round += 1

            accepted_here += kept_this_round
            if kept_this_round > 0:
                break  # 本轮有产出即停，不重试
            if attempt < MAX_RETRY_PER_DOC:
                logger.info(f"【出题】《{doc['title']}》本轮全被拒，重试一次")

        if accepted_here == 0:
            barren_docs.append(doc["title"])

    if barren_docs:
        logger.warning(
            f"【出题】{len(barren_docs)} 篇重试后仍全被拒（换种子或调高抽样数可缓解）："
            + "、".join(doc for doc in barren_docs[:8])
        )

    return records, rejected


def build_tool_samples(start_index: int) -> list[dict]:
    """构造工具型样本（沉淀 / 全文 / 关联 / 复习四类闭环工具）"""
    records: list[dict] = []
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
            "ground_truth_title": None,
            "ground_truth_titles": [],
            "distractor_titles": [],
            "should_refuse": False,
            "notes": f"工具型样本，期望调用链 {' → '.join(tools)}",
        })
    return records


def build_multi_source_samples(start_index: int) -> list[dict]:
    """构造多来源样本（一个 query 期望召回多篇）

    `ground_truth_titles` 存**完整的期望组**，`ground_truth_title` 只取首篇
    ——前者供 Layer 2 按「应召回多篇里进了前 5 的个数」计召回率，
    后者兼容既有单来源消费代码。
    """
    records: list[dict] = []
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
            "ground_truth_title": titles[0],
            "ground_truth_titles": list(titles),
            "distractor_titles": [],
            "should_refuse": False,
            "notes": f"多来源样本，期望命中 {len(titles)} 篇。{rule}",
        })
    return records


def build_fixed_samples(start_index: int) -> list[dict]:
    """构造固定样本：检索失败型 / 干扰型 / 管理型 / 回顾型

    这四类**不依赖语料标题**（`ground_truth_title=None`），
    所以语料重建后它们依然有效，只需按新的留白区/工具集调整数量。
    """
    records: list[dict] = []
    counter = start_index

    # 检索失败型：主题来自留白区，库里必定没有
    for i, template in enumerate(BLANK_ZONE_QUERY_TEMPLATES):
        topic = BLANK_ZONE_TOPICS[i % len(BLANK_ZONE_TOPICS)]["topic"]
        # 主题名带括号说明，取括号前的主体更自然
        topic_core = topic.split("（")[0]
        counter += 1
        records.append({
            "id": f"q_{counter:03d}",
            "query": template.format(topic=topic_core),
            "difficulty": "no_answer",
            "expected_tool": "search_knowledge_tool",
            "expected_source_ids": [],
            "ground_truth_title": None,
            "ground_truth_titles": [],
            "distractor_titles": [],
            "should_refuse": True,
            "notes": f"留白区主题「{topic_core}」，库中不存在，应当换词重试后如实告知",
        })

    # 干扰型：不该调用任何工具
    for query in DISTRACTOR_QUERIES:
        counter += 1
        records.append({
            "id": f"q_{counter:03d}",
            "query": query,
            "difficulty": "distractor",
            "expected_tool": None,
            "expected_source_ids": [],
            "ground_truth_title": None,
            "ground_truth_titles": [],
            "distractor_titles": [],
            "should_refuse": False,
            "notes": "与知识库无关，正确行为是不调用任何工具",
        })

    # 管理型
    for query, tool in MANAGEMENT_QUERIES:
        counter += 1
        records.append({
            "id": f"q_{counter:03d}",
            "query": query,
            "difficulty": "management",
            "expected_tool": tool,
            "expected_source_ids": [],
            "ground_truth_title": None,
            "ground_truth_titles": [],
            "distractor_titles": [],
            "should_refuse": False,
            "notes": "笔记统计类问题",
        })

    # 回顾型
    for query, tool in REVIEW_QUERIES:
        counter += 1
        records.append({
            "id": f"q_{counter:03d}",
            "query": query,
            "difficulty": "review",
            "expected_tool": tool,
            "expected_source_ids": [],
            "ground_truth_title": None,
            "ground_truth_titles": [],
            "distractor_titles": [],
            "should_refuse": False,
            "notes": "每日回顾类问题",
        })

    return records


def report_distribution(records: list[dict]) -> dict:
    """统计难度分布与重合度分布，供生成后人工核对"""
    distribution: dict[str, int] = {}
    for record in records:
        key = record["difficulty"]
        distribution[key] = distribution.get(key, 0) + 1

    ratios = [r["overlap"] for r in records if r.get("overlap") is not None]
    return {
        "distribution": distribution,
        "retrieval_count": len(ratios),
        "overlap_min": min(ratios) if ratios else None,
        "overlap_max": max(ratios) if ratios else None,
        "simple_floor": SIMPLE_OVERLAP_FLOOR,
    }


async def main(seed: int, note_count: int, kb_count: int) -> None:
    index = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    corpus = load_corpus()

    # 只读语料与索引、只用聊天模型出题，不需要向量库。
    # 刻意不调 ensure_initialized：那会在后台加载 torch，本机内存吃紧时
    # 会与 pytest 抢页面文件，直接 OSError 1455。
    records, rejected = await generate_retrieval_queries(
        index, corpus, note_count, kb_count, seed
    )
    records.extend(build_tool_samples(len(records)))
    records.extend(build_multi_source_samples(len(records)))
    records.extend(build_fixed_samples(len(records)))

    # ---- 总闸门：标准来源必须全部存在于语料，否则不许写盘 ----
    # 语料重建后旧金标会整体失配（实测 0/18）。放着不管的话，
    # 跑出来的低分会被误读成「模型不行」，实际是标注指错了对象。
    missing = validate_ground_truth_titles(records, corpus)
    if missing:
        print("\n❌ 金标一致性闸门未通过，**未写入任何文件**")
        print(f"   失配的标准来源标题 {len(missing)} 个（去重后如下）：")
        for title in sorted(set(missing)):
            print(f"   - {title}")
        sys.exit(1)

    stats = report_distribution(records)

    # ⚠️ `golden_set.json` 保持**裸数组**格式——`run_eval.py` 直接 `json.loads`
    # 后当 list 遍历，改结构会静默破坏评测链路。生成参数另存一个 meta 文件。
    # （为什么不塞进数组里当一条特殊记录：那会被当成样本跑一遍，污染指标）
    GOLDEN_PATH.write_text(
        json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    META_PATH.write_text(
        json.dumps(
            {
                "seed": seed,
                "sampled_notes": note_count,
                "sampled_kb": kb_count,
                "total": len(records),
                "max_retry_per_doc": MAX_RETRY_PER_DOC,
                "min_unique_bigrams": MIN_UNIQUE_BIGRAMS,
                "distribution": stats["distribution"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    print(f"\n✅ golden set 已写入 {GOLDEN_PATH}（参数见 {META_PATH.name}）")
    print(f"   共 {len(records)} 条　（种子 {seed}，笔记抽样 {note_count}，知识库抽样 {kb_count}）")
    for key, value in sorted(stats["distribution"].items()):
        print(f"   {key}: {value}")
    if stats["retrieval_count"]:
        print(
            f"   检索型词汇重合度：{stats['overlap_min']:.0%} ~ {stats['overlap_max']:.0%}"
            f"（simple 档下限 {stats['simple_floor']:.0%}）"
        )
    if rejected:
        print(f"\n   ⚠️ 被闸门拒绝 {len(rejected)} 条：")
        for item in rejected[:10]:
            print(f"     - {item.get('id', item.get('title'))}: {item['reason']}")


if __name__ == "__main__":
    if sys.platform == "win32":
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    parser = argparse.ArgumentParser(description="从语料反向生成 golden set")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED,
                        help=f"随机种子（默认 {DEFAULT_SEED}，固定以便跨轮可比）")
    parser.add_argument("--notes", type=int, default=SAMPLED_NOTE_COUNT,
                        help=f"笔记抽样篇数（默认 {SAMPLED_NOTE_COUNT}）")
    parser.add_argument("--kb", type=int, default=SAMPLED_KB_COUNT,
                        help=f"知识库抽样篇数（默认 {SAMPLED_KB_COUNT}）")
    args = parser.parse_args()

    asyncio.run(main(args.seed, args.notes, args.kb))
