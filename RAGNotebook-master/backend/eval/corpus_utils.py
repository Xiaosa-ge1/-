"""
评测语料工具：解析与自检

LLM 的输出格式不可控，所以这里全部是纯函数，并有测试锁死：
- parse_generated_docs：把生成文本切成结构化文档
- check_blank_zone：检查留白区是否被误写（不合格语料直接作废）
- summarize_lengths：检查长度分布（太均匀说明生成失败）
"""

import re
import statistics

from eval.corpus_spec import BLANK_ZONE_TOPICS

DOC_DELIMITER = "==DOC=="

# 反向出题的三档难度标记；模型常加粗或用全角冒号，都要兼容
QUERY_LINE_PATTERN = re.compile(
    r"^\s*\*{0,2}(简单|中等|困难)\*{0,2}\s*[:：]\s*(.+?)\s*$",
    re.MULTILINE,
)

DIFFICULTY_KEYS = {"简单": "simple", "中等": "medium", "困难": "hard"}

# 真人对助手说话通常很短，过长说明生成跑偏成了书面语
QUERY_MAX_LENGTH = 30

# 长度分档（对齐 docs/guides/eval-corpus-generation.md 的配比要求）
FRAGMENT_MAX = 200
LONG_MIN = 1500


def parse_generated_docs(raw: str) -> list[dict]:
    """
    解析 LLM 生成的语料文本

    约定格式（每个文档块）::

        ==DOC==
        title: 标题
        category: study
        content:
        多行正文……

    没有 title 的块视为无效并丢弃——宁可少几篇，也不要空标题的脏数据
    （空标题会让 golden set 的 ground truth 无法标注）。

    :param raw: 模型原始输出
    :return: [{"title", "category", "content"}, ...]
    """
    docs: list[dict] = []
    for block in (raw or "").split(DOC_DELIMITER):
        block = block.strip()
        if not block:
            continue

        title = ""
        category = ""
        content_lines: list[str] = []
        in_content = False

        for line in block.splitlines():
            stripped = line.strip()
            if not in_content and stripped.lower().startswith("title:"):
                title = stripped.split(":", 1)[1].strip()
            elif not in_content and stripped.lower().startswith("category:"):
                category = stripped.split(":", 1)[1].strip()
            elif not in_content and stripped.lower().startswith("content:"):
                in_content = True
                remainder = stripped.split(":", 1)[1].strip()
                if remainder:
                    content_lines.append(remainder)
            elif in_content:
                content_lines.append(line)

        if not title:
            continue

        docs.append({
            "title": title,
            "category": category,
            "content": "\n".join(content_lines).strip(),
        })

    return docs


def check_blank_zone(docs: list[dict]) -> list[str]:
    """
    检查语料是否误写了留白区主题

    留白区一旦被写入，对应的「应当拒答」样本就会变成「应当命中」，
    整套拒答指标全部作废。所以这一步是硬门禁，不合格语料必须重新生成。

    :param docs: 解析后的文档列表
    :return: 命中的留白区主题名列表（空列表表示通过）
    """
    hit: list[str] = []
    for item in BLANK_ZONE_TOPICS:
        keywords = [k.lower() for k in item["keywords"]]
        for doc in docs:
            haystack = f"{doc.get('title', '')}\n{doc.get('content', '')}".lower()
            if any(k in haystack for k in keywords):
                hit.append(item["topic"])
                break
    return hit


def summarize_lengths(docs: list[dict]) -> dict:
    """
    统计语料长度分布

    真实笔记长度极不均（碎片 ~ 长文）。若生成结果长度均匀，
    说明模型写成了教科书，检索难度不足，指标会整体偏乐观。

    :param docs: 解析后的文档列表
    :return: 分布统计字典
    """
    lengths = [len(doc.get("content") or "") for doc in docs]
    if not lengths:
        return {
            "count": 0, "min": 0, "max": 0, "mean": 0.0, "median": 0.0,
            "fragment": 0, "medium": 0, "long": 0,
        }

    return {
        "count": len(lengths),
        "min": min(lengths),
        "max": max(lengths),
        "mean": round(statistics.mean(lengths), 1),
        "median": round(statistics.median(lengths), 1),
        "fragment": sum(1 for n in lengths if n < FRAGMENT_MAX),
        "medium": sum(1 for n in lengths if FRAGMENT_MAX <= n < LONG_MIN),
        "long": sum(1 for n in lengths if n >= LONG_MIN),
    }


def parse_query_triplet(raw: str) -> dict | None:
    """
    解析「从文档反向生成的三个难度问题」

    缺任一难度、或任一问题超过长度上限，都返回 None——
    宁可少几条样本，也不要半成品混进 golden set（那会让指标口径含糊）。

    :param raw: 模型输出
    :return: {"simple", "medium", "hard"}；不合格返回 None
    """
    found: dict[str, str] = {}
    for label, text in QUERY_LINE_PATTERN.findall(raw or ""):
        key = DIFFICULTY_KEYS[label]
        if key not in found:
            found[key] = text.strip()

    if set(found) != {"simple", "medium", "hard"}:
        return None

    if any(len(q) > QUERY_MAX_LENGTH for q in found.values()):
        return None

    return found


def format_self_check(doc_stats: dict, blank_hits: list[str]) -> str:
    """把自检结果渲染成可读文本，供生成脚本打印与报告引用"""
    lines = [
        "【语料自检】",
        f"文档数: {doc_stats['count']}",
        f"长度: 最短 {doc_stats['min']} / 最长 {doc_stats['max']} / 中位 {doc_stats['median']} / 均值 {doc_stats['mean']}",
        f"分档: 碎片(<{FRAGMENT_MAX}) {doc_stats['fragment']} / 中等 {doc_stats['medium']} / 长文(>={LONG_MIN}) {doc_stats['long']}",
        f"留白区违规: {blank_hits if blank_hits else '无'}",
    ]
    return "\n".join(lines)
