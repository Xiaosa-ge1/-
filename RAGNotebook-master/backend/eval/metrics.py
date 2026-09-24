"""
评测指标：全部为纯函数

设计原则：指标口径必须可测、可复算。
把「哪些算正确」写死在纯函数里并用测试锁住，才能避免
「改一行代码指标就变好看」这类自欺欺人的情况。

两个层次：
- Layer 1：工具调用正确性（工具选择 / 过度调用 / 拒答 / 二次检索）
- Layer 2：引用准确性（幻觉引用 / 引用覆盖）
"""

import re

# 半角与全角两种方括号都要认；紧跟 ( 的是 Markdown 链接，不是引用编号
CITATION_PATTERN = re.compile(r"[\[【](\d+)[\]】](?!\s*\()")

# 「确实没有这方面资料」的措辞。
# 只收「明确表示没有」的表达，不收「抱歉」这类泛化词，否则正常回答会被误判成拒答。
REFUSAL_PHRASES = (
    "没有找到",
    "没找到",
    "未找到",
    "没有相关",
    "没有记录",
    "没有关于",
    "无法回答",
    "资料里没有",
    "笔记里没有",
    "知识库中没有",
    "无相关内容",
)


def cited_indices(answer: str) -> list[int]:
    """
    提取回答里实际用到的引用编号

    :param answer: 模型回答正文
    :return: 去重并升序排列的引用编号；无引用返回空列表
    """
    if not answer:
        return []
    return sorted({int(m) for m in CITATION_PATTERN.findall(answer)})


def find_out_of_range_citations(answer: str, source_count: int) -> list[int]:
    """
    找出越界引用（幻觉引用）

    模型有时会写出资料里根本不存在的编号，例如只给了 2 条资料却引用 [5]。
    这类引用会指向不存在的来源，是知识库产品最不能容忍的失败。

    :param answer: 模型回答正文
    :param source_count: 本轮实际提供给模型的来源条数
    :return: 越界的引用编号（升序）
    """
    return [i for i in cited_indices(answer) if i < 1 or i > source_count]


def cited_in_range(answer: str, source_count: int) -> list[int]:
    """
    提取「既被回答引用、又落在来源范围内」的编号

    这些才是**可交给裁判逐条核对**的候选引用。两类问题不在此列，
    因为它们可以确定性判定，交给 LLM 只会引入噪声（实测裁判会把
    「资料里没被引用的编号」误报成「编造编号」）：
    - 编号越界（幻觉）→ 由 find_out_of_range_citations 判定
    - 回答里压根没出现的编号 → 不存在引用，无需判定

    :param answer: 模型回答正文
    :param source_count: 本轮实际提供给模型的来源条数
    :return: 范围内且被引用的编号（升序）
    """
    return [i for i in cited_indices(answer) if 1 <= i <= source_count]


def has_refusal_language(answer: str) -> bool:
    """
    判断回答是否包含「如实告知没有资料」的措辞

    用于验收「该拒答时是否拒答」。注意这只是必要条件：
    真正的正确拒答还要求没有编造来源（由调用方一并检查）。
    """
    if not answer:
        return False
    return any(phrase in answer for phrase in REFUSAL_PHRASES)


def is_tool_selection_correct(record: dict) -> bool:
    """单条样本的工具选择是否正确（干扰型样本要求不调任何工具）"""
    expected = record.get("expected_tool")
    called = record.get("tools_called") or []
    if expected is None:
        return not called
    return expected in called


def is_refusal_correct(record: dict) -> bool:
    """正确拒答 = 没有编造来源 + 有如实告知的措辞"""
    if record.get("sources"):
        return False
    return has_refusal_language(record.get("answer") or "")


def _second_retrieval_result(record: dict) -> bool | None:
    """
    判断单条样本的二次检索结果

    :return: True 成功 / False 失败 / None 不属于该指标样本池
    """
    attempts = record.get("search_attempts") or []
    if len(attempts) < 2 or attempts[0].get("hit_count", 0) > 0:
        return None
    return any(a.get("hit_count", 0) > 0 for a in attempts[1:])


def summarize_layer1(records: list[dict]) -> dict:
    """
    汇总 Layer 1（工具调用正确性）指标

    执行失败的样本被排除在分母之外——失败样本既不算对也不算错，
    混进分母会让指标失去意义。

    :param records: 评测记录列表
    :return: 指标字典
    """
    valid = [r for r in records if not r.get("error")]
    error_count = len(records) - len(valid)
    total = len(valid)

    selection_correct = sum(1 for r in valid if is_tool_selection_correct(r))
    over_call = sum(
        1 for r in valid if r.get("expected_tool") is None and (r.get("tools_called") or [])
    )

    refusal_records = [r for r in valid if r.get("should_refuse")]
    refusal_correct = sum(1 for r in refusal_records if is_refusal_correct(r))

    second_results = [res for res in (_second_retrieval_result(r) for r in valid) if res is not None]
    second_success = sum(1 for res in second_results if res)

    return {
        "total": total,
        "error_count": error_count,
        "tool_selection_correct": selection_correct,
        "tool_selection_accuracy": selection_correct / total if total else 0.0,
        "over_call_count": over_call,
        "refusal_total": len(refusal_records),
        "refusal_correct": refusal_correct,
        "refusal_accuracy": refusal_correct / len(refusal_records) if refusal_records else 0.0,
        "second_retrieval_total": len(second_results),
        "second_retrieval_success": second_success,
        "second_retrieval_rate": second_success / len(second_results) if second_results else 0.0,
    }


def summarize_layer2(records: list[dict]) -> dict:
    """
    汇总 Layer 2（引用准确性）中可自动判定的部分

    引用支持率需要 LLM 裁判逐条核对，不在此函数内；这里只算能客观判定的：
    幻觉引用（编号越界）与引用覆盖情况。

    :param records: 评测记录列表
    :return: 指标字典
    """
    valid = [r for r in records if not r.get("error")]

    with_citation = [r for r in valid if cited_indices(r.get("answer") or "")]
    hallucination_records = []
    for r in valid:
        source_count = r.get("source_count")
        if source_count is None:
            source_count = len(r.get("sources") or [])
        if find_out_of_range_citations(r.get("answer") or "", source_count):
            hallucination_records.append(r["id"])

    return {
        "total": len(valid),
        "records_with_citation": len(with_citation),
        "hallucination_count": len(hallucination_records),
        "hallucination_rate": (
            len(hallucination_records) / len(with_citation) if with_citation else 0.0
        ),
        "hallucination_ids": hallucination_records,
    }
