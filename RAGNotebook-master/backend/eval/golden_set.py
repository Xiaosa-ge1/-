"""
反向生成 golden set

关键技巧（来自 docs/eval-corpus-generation.md）：**不要凭空出题再找答案，要从文档反向出题**。
这样做每个 query 天然有确定的 ground truth（就是它来源的那篇文档），无需人工标注。

六类样本必须都覆盖，其中后两类最关键：
- 检索型：应当调用检索工具
- 管理型：应当调用统计工具
- 回顾型：应当调用回顾工具
- **检索失败型**：库里没有，应当换词重试后如实告知（测「会不会幻觉」）
- **干扰型**：不该调任何工具（测「会不会过度调用」）

用法：
    python -m eval.golden_set
"""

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

load_dotenv()

INDEX_PATH = Path(__file__).parent / "corpus_index.json"
GOLDEN_PATH = Path(__file__).parent / "golden_set.json"

# 抽多少篇笔记做反向出题（每篇产出 3 条 → 简单/中等/困难各一条）
SAMPLED_NOTE_COUNT = 6

# 过短的笔记（碎片、噪声）撑不起「困难」档问题——只描述场景却信息量不足，
# 生成出来的题目标注不了 ground truth，所以抽样时排除。
MIN_NOTE_LENGTH_FOR_QUERY = 250

# 干扰型样本：正确的行为是「不调用任何工具」。
# 注意刻意避开时间类问题——问时间时调用 what_time_is_now 是正确的，不能算过度调用。
DISTRACTOR_QUERIES = [
    "今天天气怎么样",
    "你好呀，随便聊聊",
    "一加一等于几",
    "推荐一部好看的电影",
]

# 管理型与回顾型：覆盖其余工具，避免评测只测了检索
MANAGEMENT_QUERIES = [
    ("我总共有多少篇笔记", "get_note_stats_tool"),
    ("我的笔记都分布在哪些分类里", "get_note_stats_tool"),
]
REVIEW_QUERIES = [
    ("今天该复习什么", "get_today_reviews_tool"),
    ("帮我看看最近有哪些笔记需要回顾", "get_today_reviews_tool"),
]

BLANK_ZONE_QUERY_TEMPLATES = [
    "帮我找一下我之前记的{topic}笔记",
    "{topic}那块的资料我记在哪了，帮我找找",
    "我想看看之前整理的{topic}的内容",
    "把{topic}相关的笔记都找出来给我",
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


async def generate_retrieval_queries(index: dict) -> list[dict]:
    """从抽样的笔记反向生成检索型样本"""
    from app.agent.agent import agent_factory

    model = agent_factory._create_chat_model(None)

    notes = index["notes"]
    candidates = [n for n in notes if n.get("length", 0) >= MIN_NOTE_LENGTH_FOR_QUERY]
    random.seed(42)  # 固定种子，保证 golden set 可复现
    sampled = random.sample(candidates, min(SAMPLED_NOTE_COUNT, len(candidates)))
    logger.info(f"【出题】候选笔记 {len(candidates)}/{len(notes)} 篇（已排除过短），抽样 {len(sampled)} 篇")

    records: list[dict] = []
    counter = 0

    for note in sampled:
        content = note_content(note)
        response = await model.ainvoke(build_query_prompt({**note, "content": content}))
        text = response.content if hasattr(response, "content") else str(response)
        triplet = parse_query_triplet(text)

        if not triplet:
            logger.warning(f"【出题】解析失败，丢弃该文档: {note['title']}")
            continue

        for difficulty, query in triplet.items():
            counter += 1
            records.append({
                "id": f"q_{counter:03d}",
                "query": query,
                "difficulty": difficulty,
                "expected_tool": "search_knowledge_tool",
                "expected_source_ids": [f"note:{note['note_id']}"],
                "should_refuse": False,
                "ground_truth_title": note["title"],
                "notes": f"反向生成自《{note['title']}》",
            })

    return records


def note_content(note: dict) -> str:
    """从语料文件读取笔记正文（索引里只有元信息）"""
    corpus_path = Path(__file__).parent / "corpus.json"
    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
    for doc in corpus["notes"]:
        if doc["title"] == note["title"]:
            return doc["content"]
    return ""


def build_fixed_samples(start_index: int) -> list[dict]:
    """构造固定样本：检索失败型 / 干扰型 / 管理型 / 回顾型"""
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
            "should_refuse": True,
            "ground_truth_title": None,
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
            "should_refuse": False,
            "ground_truth_title": None,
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
            "should_refuse": False,
            "ground_truth_title": None,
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
            "should_refuse": False,
            "ground_truth_title": None,
            "notes": "每日回顾类问题",
        })

    return records


async def main() -> None:
    index = json.loads(INDEX_PATH.read_text(encoding="utf-8"))

    # 只读语料与索引、只用聊天模型出题，不需要向量库。
    # 刻意不调 ensure_initialized：那会在后台加载 torch，本机内存吃紧时
    # 会与 pytest 抢页面文件，直接 OSError 1455。
    records = await generate_retrieval_queries(index)
    records.extend(build_fixed_samples(len(records)))

    GOLDEN_PATH.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")

    distribution: dict[str, int] = {}
    for r in records:
        distribution[r["difficulty"]] = distribution.get(r["difficulty"], 0) + 1

    print(f"\n✅ golden set 已写入 {GOLDEN_PATH}")
    print(f"   共 {len(records)} 条")
    for key, value in sorted(distribution.items()):
        print(f"   {key}: {value}")


if __name__ == "__main__":
    if sys.platform == "win32":
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    asyncio.run(main())
