"""
评测语料生成

按 docs/guides/eval-corpus-generation.md 的方法论执行：
先定骨架 → 分主题域生成 → 注入噪声 → 自检（不合格直接报错拒绝入库）。

关键点：**不要让模型一次性写全部笔记**，那会生成一堆互不相干的规整文章。
分域生成才能保证概念跨域重叠，而重叠正是制造检索难度的来源。

用法：
    python -m eval.generate_corpus            # 生成并自检，写入 eval/corpus.json
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from app.core.logger_handler import logger
from eval.corpus_spec import (
    BLANK_ZONE_TOPICS,
    CROSS_DOMAIN_TRAPS,
    DOMAINS,
    KNOWLEDGE_BASE_DOCS,
)
from eval.corpus_utils import check_blank_zone, format_self_check, parse_generated_docs, summarize_lengths

load_dotenv()

CORPUS_PATH = Path(__file__).parent / "corpus.json"

# 每个主题域生成几篇（5 域 × 7 = 35，加 6 篇噪声 = 41，落在 38-46 区间内）
NOTES_PER_DOMAIN = 7
NOISE_COUNT = 6

# 自检发现长文缺失时补生成几篇（方法论要求 30% 为 1500-3000 字长文 → 41 × 30% ≈ 12）
LONG_FORM_COUNT = 8

# 元泄漏禁令 —— 实测（2026-09-28）生成模型会把「我在造测试语料」这件事写进正文：
# 读书域 7/7 篇出现自造产品名 NoteGraph，3 篇直接写「给 NoteGraph 做测试语料」。
# 语料一旦自我暴露，就不再是「真实用户笔记」，检索难度与反向出题都会被污染。
# 所以每个 prompt 都必须显式禁止，不能只靠模型自觉。
NO_META_LEAK_RULE = """
【绝对禁止 —— 违反则整批作废】
你在扮演一个真实用户写自己的笔记，**不是在完成一个生成任务**。因此：
· 文档中绝对不能出现「语料」「测试语料」「评测」「模拟」「构造」「骨架」「数据集」这类词
· 不要给任何知识管理产品起名字（不许出现 NoteGraph 之类的产品名、项目代号）
· 任务描述里的话（例如「造测试语料库」）只是给你的背景说明，**一个字都不能写进正文**
· 标题要像作者自然会起的名字：**不要**以「碎片」「长文」「补充」这类字数分档标签开头
"""


# 通用生成约束——对齐方法论文档的六条要求
COMMON_RULES = """
【生成要求 - 必须严格遵守】

1. 概念重叠：同一个概念要出现在多篇不同笔记里，且两次的措辞必须不同
   （例：一篇写「查询没走索引」，另一篇写「执行计划选了顺序扫描」）

2. 用词不规范，必须混入真实笔记的痕迹：
   - 口语化：「那个」「咋」「感觉」「好像是」
   - 不完整句：省略主语、半句话、断句
   - 中英混杂：「这个 bottleneck 主要在 IO」
   - 上下文依赖：「上次和老王聊的那个」「跟昨天记的对一下」

3. 长度刻意不均（非常重要，不要写成长度接近的文章）：
   - 20% 是碎片（50-150 字，只有标题和几句要点）
   - 50% 是中等（300-800 字）
   - 30% 是长文（1500-3000 字，结构完整、有小标题）

4. 日期、人名、项目名要具体且前后一致（营造真实感）。人名固定用：老王、小陈、张工。

5. 绝对不要写这些主题，连提都不能提：
{blank_zone}
""" + NO_META_LEAK_RULE + """
【输出格式】
每个文档块严格按下面格式，块之间不要有任何多余文字，不要写「好的」「以下是」之类的话：

==DOC==
title: 文档标题
category: {category}
content:
正文第一行
正文第二行（可以多行）
"""


def _blank_zone_text() -> str:
    return "\n".join(f"   - {item['topic']}" for item in BLANK_ZONE_TOPICS)


def _cross_domain_text() -> str:
    lines = ["【必须体现的跨域交叉（同一个词出现在两个不同域的笔记里，含义完全不同）】"]
    for trap in CROSS_DOMAIN_TRAPS:
        lines.append(
            f"· 「{trap['term']}」：一处指 {trap['meaning_a']}；另一处指 {trap['meaning_b']}"
        )
    return "\n".join(lines)


def build_domain_prompt(domain: dict) -> str:
    """构造单个主题域的生成 prompt"""
    concepts = "\n".join(f"   - {c}" for c in domain["concepts"])
    return f"""我要为一个个人知识管理产品（RAG 检索）造测试语料库。
请生成 {NOTES_PER_DOMAIN} 篇模拟「真实用户笔记」的文档，全部属于「{domain['name']}」这个主题域。

【本域概念（每个概念至少覆盖到，且要跨篇重复出现）】
{concepts}

{_cross_domain_text()}

{COMMON_RULES.format(blank_zone=_blank_zone_text(), category=domain['category'])}"""


def build_noise_prompt() -> str:
    """构造噪声笔记的生成 prompt——噪声是检验「会不会过度检索」的关键"""
    return f"""我要为一个个人知识管理产品（RAG 检索）造测试语料库。
请生成 {NOISE_COUNT} 篇「噪声笔记」：与任何专业主题都无关的日常记录。

要求：
- 内容是购物清单、随手吐槽、日程流水、临时记的一句话、天气感慨等
- 每篇都很短（30-200 字），不要写成结构完整的文章
- 语气随意，有错别字和口语，像手机上随手敲的
- 绝对不要写这些主题：
{_blank_zone_text()}
{NO_META_LEAK_RULE}
【输出格式】
每个文档块严格按下面格式，块之间不要有任何多余文字：

==DOC==
title: 文档标题
category: life
content:
正文（可以多行）
"""


def build_kb_prompt() -> str:
    """构造知识库文档的生成 prompt——知识库是规范文档，与笔记形成对照"""
    docs = "\n".join(f"   - {d}" for d in KNOWLEDGE_BASE_DOCS)
    return f"""我要为一个知识管理产品造知识库文档（与「用户随手写的笔记」不同，这些是**规范的参考资料**）。

请为下面每个标题各生成一篇文档：
{docs}

要求：
1. 结构完整规范：有小标题、条目清晰、术语准确（这是知识库，不是笔记）
2. 每篇 800-2000 字
3. 内容要与「个人笔记」有主题重叠但表述更规范——这是为了检验检索器能否把
   口语化的提问和规范化的文档对应起来
4. 绝对不要写这些主题：
{_blank_zone_text()}
{NO_META_LEAK_RULE}
【输出格式】
每个文档块严格按下面格式：

==DOC==
title: 文档标题
category: knowledge
content:
正文（可以多行）
"""


def build_long_form_prompt() -> str:
    """
    构造长文笔记的补充生成 prompt

    首次生成最常见的失败是**长度不够长**：模型倾向写成 300-800 字的中等篇，
    30% 长文（1500-3000 字）的要求落空。长文缺失会让长上下文检索场景无法覆盖，
    所以自检发现后必须补生成，而不是放宽标准。
    """
    domains = "\n".join(f"   - {d['name']}（category={d['category']}）：{d['concepts'][0]}" for d in DOMAINS)
    return f"""我要为一个个人知识管理产品（RAG 检索）造测试语料库。
请生成 {LONG_FORM_COUNT} 篇**长文笔记**（每篇必须 1500-3000 字），分别属于以下主题域：

{domains}

【硬性要求】
1. 每篇必须 1500 字以上，结构完整，带 3-5 个小标题（## 开头）
2. 像真实的长篇学习总结：有个人思考、有取舍权衡、有踩坑记录
3. 术语可以规范，但必须穿插口语化的个人评论（「这块我一开始也搞错了」这类）
4. 每篇内部要有可被提问的具体事实（数字、对比、结论），便于反向出题
5. 绝对不要写这些主题：
{_blank_zone_text()}
{NO_META_LEAK_RULE}
【输出格式】
==DOC==
title: 文档标题
category: study
content:
## 小标题
正文……
"""


async def _generate(model, prompt: str, label: str) -> list[dict]:
    """调用模型生成一批文档并解析"""
    logger.info(f"【语料生成】开始生成: {label}")
    response = await model.ainvoke(prompt)
    text = response.content if hasattr(response, "content") else str(response)
    docs = parse_generated_docs(text)
    logger.info(f"【语料生成】{label} 解析出 {len(docs)} 篇")
    return docs


async def generate_corpus() -> dict:
    """生成完整语料（笔记 + 噪声 + 知识库文档）"""
    from app.agent.agent import agent_factory

    model = agent_factory._create_chat_model(None)

    notes: list[dict] = []
    for domain in DOMAINS:
        notes.extend(await _generate(model, build_domain_prompt(domain), f"主题域「{domain['name']}」"))

    notes.extend(await _generate(model, build_noise_prompt(), "噪声笔记"))
    kb_docs = await _generate(model, build_kb_prompt(), "知识库文档")

    return {"notes": notes, "kb_docs": kb_docs}


def self_check(corpus: dict) -> None:
    """硬自检：不合格就抛错，绝不把废语料写进库"""
    all_docs = corpus["notes"] + corpus["kb_docs"]
    blank_hits = check_blank_zone(all_docs)
    stats = summarize_lengths(corpus["notes"])
    print(format_self_check(stats, blank_hits))

    if blank_hits:
        raise RuntimeError(f"语料含留白区主题，必须重新生成: {blank_hits}")

    if stats["count"] < 20:
        raise RuntimeError(f"笔记数过少（{stats['count']}），无法支撑评测，需重新生成")

    if stats["fragment"] == 0:
        print("⚠️ 警告：没有碎片笔记，长度分布不够真实（不阻断，但指标会偏乐观）")
    if stats["long"] == 0:
        print("⚠️ 警告：没有长文笔记，长上下文检索场景未被覆盖")


async def add_long_form_notes(corpus: dict) -> dict:
    """
    补生成长文笔记并合并进现有语料

    用于自检发现「没有长文」后的补救——这是方法论里「自检不合格怎么修」的落地：
    明确给字数分布要求后重新生成，而不是放宽合格线。
    """
    from app.agent.agent import agent_factory

    model = agent_factory._create_chat_model(None)
    long_notes = await _generate(model, build_long_form_prompt(), "长文笔记（补生成）")

    existing_titles = {n["title"] for n in corpus["notes"]}
    added = [n for n in long_notes if n["title"] not in existing_titles]
    corpus["notes"].extend(added)
    return corpus


async def main(fix_long: bool = False) -> None:
    # 本脚本只用聊天模型，不需要向量库。
    # **刻意不调 ensure_initialized**：那会在后台加载 torch（重排序模型），
    # 本机页面文件偏小，torch 与 pytest 同时加载会直接 OSError 1455（内存不足）。
    if fix_long:
        corpus = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
        corpus = await add_long_form_notes(corpus)
    else:
        corpus = await generate_corpus()

    self_check(corpus)

    CORPUS_PATH.write_text(json.dumps(corpus, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n✅ 语料已写入 {CORPUS_PATH}")
    print(f"   笔记 {len(corpus['notes'])} 篇 / 知识库 {len(corpus['kb_docs'])} 篇")


if __name__ == "__main__":
    if sys.platform == "win32":
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    parser = argparse.ArgumentParser(description="生成评测语料")
    parser.add_argument("--fix-long", action="store_true", help="只补生成长文笔记并合并进现有语料")
    args = parser.parse_args()
    asyncio.run(main(args.fix_long))
