"""
评测指标：全部为纯函数

设计原则：指标口径必须可测、可复算。
把「哪些算正确」写死在纯函数里并用测试锁住，才能避免
「改一行代码指标就变好看」这类自欺欺人的情况。

四个层次：
- Layer 1：工具调用正确性（工具选择 / 过度调用 / 拒答 / 二次检索）
- Layer 2：检索质量（Recall@5 / MRR / Precision@1 / 抗干扰率）
- Layer 3：引用准确性（幻觉引用 / 引用支持率[交裁判]）
- Layer 4：答案正确性（要点覆盖[交裁判]，见 eval-plan.md §2）

⚠️ 层次编号沿用 `eval-plan.md` §2 的权威口径。本文件内 `summarize_layer1` /
`summarize_layer2` 两个函数名是**历史遗留**：它们的实现对应方案里的 Layer 1 与
Layer 3，改名会牵动 run_eval 与既有测试，故保留函数名、在文档字符串中标注对应关系。
新增的检索质量指标按方案命名，统一走 `summary_layer_retrieval`。
"""

import re

from eval.golden_quality import normalize_title

# 半角与全角两种方括号都要认；紧跟 ( 的是 Markdown 链接，不是引用编号
CITATION_PATTERN = re.compile(r"[\[【](\d+)[\]】](?!\s*\()")

# 检索质量指标的「前 N 条」口径。方案（eval-plan.md §2）定的是 Recall@5。
RETRIEVAL_TOP_K = 5

# 「确实没有这方面资料」的措辞（字面串，保留作兜底）。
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

# 模型输出里的 Markdown 装饰字符。加粗/斜体的 `**`、`*` 会把词表短语切成两半
# （实测 `没有**关于` ≠ `没有关于`、`目前**没有**`），必须在匹配前剥掉。
_MARKDOWN_MARKS = re.compile(r"[*_~`]+")

# 拒答措辞的**正则**：在 11 条字面串基础上放宽两处——
#   ① 允许中间插词（"没有 Kubernetes 相关的资料"）；
#   ② 覆盖 Markdown 分隔（由 _strip_markdown 先处理）。
# 每条原有字面串都能被下面某条正则命中（REFUSAL_PHRASES 仍作 OR 兜底，双保险）。
REFUSAL_PATTERNS = (
    re.compile(r"没(有)?(找到|搜到|查到|相关|关于|记录|任何)"),
    re.compile(r"没(有)?[^。！？\n]{0,20}(资料|内容|笔记|记录|信息)"),
    re.compile(r"(资料|笔记|知识库|库)[里中][^。！？\n]{0,6}没(有)?"),
    re.compile(r"未(找到|收录|记录)"),
    re.compile(r"无法(回答|提供|帮你)"),
    re.compile(r"无相关"),
)


def _strip_markdown(text: str) -> str:
    """剥掉 Markdown 装饰字符，避免 `没有**关于**` 被切成两半导致漏判"""
    return _MARKDOWN_MARKS.sub("", text or "")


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

    实现要点（2026-09-29 修正）：
    模型输出带 Markdown 加粗（`没有**关于**`）或在短语中间插词
    （"没有 Kubernetes 相关的资料"），固定子串的 `in` 判断会漏判如实拒答。
    故改为「先剥 Markdown → 正则匹配」，字面串表作 OR 兜底。

    ⚠️ **适用范围**：只用于 `should_refuse=True` 的样本（经 `is_refusal_correct` 调用）。
    该正则对**正常回答**存在误报（实测全量 21 条），**不可复用**于「实时拒答检测」
    之类的通用场景 —— 那会把正常回答误判成拒答。

    :param answer: 模型回答正文
    :return: 是否包含拒答措辞
    """
    if not answer:
        return False
    stripped = _strip_markdown(answer)
    if any(pattern.search(stripped) for pattern in REFUSAL_PATTERNS):
        return True
    return any(phrase in stripped for phrase in REFUSAL_PHRASES)


def is_tool_selection_correct(record: dict) -> bool:
    """单条样本的工具选择是否正确（干扰型样本要求不调任何工具）"""
    expected = record.get("expected_tool")
    called = record.get("tools_called") or []
    if expected is None:
        return not called
    return expected in called


def is_refusal_correct(record: dict) -> bool:
    """
    正确拒答 = 有如实告知「没有相关资料」的措辞。

    🔴 2026-10-20 修正口径：原实现第一行是 `if record.get("sources"): return False`
    ——只要本轮返回过任何来源就判拒答失败。实测这是**把正确行为判成错误**：

        问「帮我找区块链共识算法笔记」
        Agent 换 3 组关键词检索 → 召回 1 条无关笔记 → 如实答
        「你的笔记和知识库里没有区块链共识算法相关内容，我换了…关键词都没查到」

    这是 Agent 该有的行为：**先确认、再如实告知**，比「不检索张口就说没有」更好。
    原口径等于在惩罚「先确认再回答」，逼模型不检索就下结论。

    ⚠️ 口径边界（踩过坑才写下来的）：本指标**只看有没有如实说「没有」**，
    不再检查回答里是否带引用编号。理由有二：
      ① 编造引用（编号越界）已由 `find_out_of_range_citations` 独立统计，
         在拒答指标里再拦一遍是重复计数；
      ② 「说了没有、同时引用了召回项」有大量**正当**形态。
         实测 q_075：如实答「没找到…你的资料里没有 K8s 相关内容」，
         随后引用 [1][2][4] 说明「最接近的只是通用稳定性主题，
         这些都不是 K8s 方向，**别当成依据**」——引用是用来**排除**而非支撑的，
         是比单纯拒答更严谨的行为。正则区分不了「支撑」与「排除」，
         为此设卡只会把严谨行为判成错误。

    曾试过用「不得出现有效引用编号」来兜底，结果本轮唯一剩下的 1 条拒答
    （q_075）恰好被误伤 —— 已回退。

    :param record: 单条评测记录
    :return: 是否为正确拒答
    """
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


# ---------------------------------------------------------------- Layer 2 检索质量
#
# 口径来自 `eval-plan.md` §2「Layer 2 检索质量」，四个指标：
#   Recall@5     标准来源是否出现在前 5 条
#   MRR          1 / 标准来源的最高排名；未召回记 0
#   Precision@1  第 1 条是否就是标准来源
#   抗干扰率      标准来源排名是否优于所有干扰项
#
# 三条必须守住的口径（写进测试）：
#   1. 比对键用标题（normalize_title 去 .md 后缀），不用易变的 UUID
#   2. 抗干扰率的分母排除「标准来源根本没召回」的样本——那是 Recall 的锅
#   3. 报告必须同时给条数，样本量小的时候百分比波动大


def expected_titles(record: dict) -> list[str]:
    """
    取一条样本的「全部标准来源标题」（归一化后）

    多来源样本用 `ground_truth_titles`（复数）装多个来源，
    单来源样本用 `ground_truth_title`。两者都收，顺序无关。

    :param record: 评测记录
    :return: 归一化后的标题列表（去重、保序）
    """
    raw: list[str] = []
    single = record.get("ground_truth_title")
    if single:
        raw.append(single)
    for name in record.get("ground_truth_titles") or []:
        if name:
            raw.append(name)

    seen: set[str] = set()
    result: list[str] = []
    for name in raw:
        normalized = normalize_title(name)
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def source_titles(record: dict) -> list[str]:
    """
    按顺序取「本轮实际返回的来源标题」（归一化后）

    顺序即排名，index=1 为第 1 条。缺失标题的位置用空串占位，
    不能过滤掉——一过滤，后续条目的排名就整体前移，MRR 会虚高。

    :param record: 评测记录
    :return: 归一化后的标题列表，长度等于来源条数
    """
    sources = record.get("sources") or []
    return [normalize_title(s.get("title") or "") for s in sources]


def first_relevant_rank(record: dict) -> int | None:
    """
    标准来源在本轮来源里的最高排名（1 起）；未召回返回 None

    :param record: 评测记录
    :return: 排名或 None
    """
    expected = set(expected_titles(record))
    if not expected:
        return None
    for rank, title in enumerate(source_titles(record), start=1):
        if title and title in expected:
            return rank
    return None


def is_recall_hit(record: dict, top_k: int = RETRIEVAL_TOP_K) -> bool:
    """标准来源是否出现在前 top_k 条"""
    rank = first_relevant_rank(record)
    return rank is not None and rank <= top_k


def reciprocal_rank(record: dict) -> float:
    """标准来源的倒数排名（未召回记 0），用于 MRR"""
    rank = first_relevant_rank(record)
    if rank is None:
        return 0.0
    return 1.0 / rank


def is_precision_at_1(record: dict) -> bool:
    """第 1 条来源是否就是标准来源之一"""
    return first_relevant_rank(record) == 1


def is_distractor_resistant(record: dict) -> bool | None:
    """
    标准来源的排名是否**优于所有干扰项**

    ⚠️ 未召回标准来源时返回 None（不计入分母）：
    那不是抗干扰的锅，已由 Recall 覆盖。混进分母会把召回率的问题
    重复算成抗干扰的问题，两个指标同时变差，掩盖真实归因。

    干扰项一个都没出现在结果里，也判通过——没被干扰到当然算抗干扰。

    :param record: 评测记录
    :return: True 通过 / False 被干扰项压制 / None 不属于该指标样本池
    """
    expected = set(expected_titles(record))
    distractors = {normalize_title(d) for d in record.get("distractor_titles") or []}
    distractors.discard("")
    if not expected or not distractors:
        return None

    titles = source_titles(record)
    gt_rank = first_relevant_rank(record)
    if gt_rank is None:
        return None  # 标准来源没召回 → 不归抗干扰管

    for rank, title in enumerate(titles, start=1):
        if title and title in distractors and rank < gt_rank:
            return False
    return True


def summary_layer_retrieval(records: list[dict]) -> dict:
    """
    汇总检索质量指标（方案里的 Layer 2）

    分母规则：
    - Recall@5 / MRR / Precision@1 → 有标准来源的样本（含多来源）
    - 抗干扰率 → 有标准来源 **且** 标注了干扰项、**且** 标准来源被召回的样本

    同时输出条数（如 `"recall_hits": 15, "retrieval_total": 18`），
    因为样本量只有十几条，只给百分比会让人误以为精度很高。

    :param records: 评测记录列表
    :return: 指标字典
    """
    valid = [r for r in records if not r.get("error")]
    pool = [r for r in valid if expected_titles(r)]

    recall_hits = sum(1 for r in pool if is_recall_hit(r))
    precision_hits = sum(1 for r in pool if is_precision_at_1(r))
    rr_values = [reciprocal_rank(r) for r in pool]
    # 未召回的样本 MRR 记 0（不进分母剔除），这与方案口径一致：
    # MRR 反映「召回得靠不靠前」，未召回就是 0，不是「不参与」
    mrr = sum(rr_values) / len(rr_values) if rr_values else 0.0

    resistance_results = [
        res for res in (is_distractor_resistant(r) for r in pool) if res is not None
    ]
    resistance_hits = sum(1 for res in resistance_results if res)

    # 🔴 2026-10-20 新增：不设上界的召回率 + 首命中排名分布。
    #
    # 为什么必须补：Recall@5 会把「期望来源排在第 7~10 位」和
    # 「期望来源根本没召回」混为一谈，两者都是 0 分，但性质完全相反 ——
    # 前者是排序问题（重排能救），后者是召回问题（重排救不了）。
    # 本轮实测 4 条（q_012/028/031/043）属于前者：Agent 返回了 12~13 条来源，
    # 期望来源确实在里面，只是被 top5 卡掉。
    #
    # `recall_any` 看「有没有进候选集」，`rank_histogram` 看排序病灶在哪。
    # **不改 Recall@5 的定义** —— 口径要可对比，开了还得回头对齐历史数据。
    recall_any_hits = sum(1 for r in pool if first_relevant_rank(r) is not None)
    rank_histogram: dict[str, int] = {}
    for r in pool:
        rank = first_relevant_rank(r)
        if rank is None:
            key = "未召回"
        elif rank <= 1:
            key = "第1位"
        elif rank <= 3:
            key = "第2-3位"
        elif rank <= 5:
            key = "第4-5位"
        elif rank <= 10:
            key = "第6-10位"
        else:
            key = "第11位以后"
        rank_histogram[key] = rank_histogram.get(key, 0) + 1

    return {
        "retrieval_total": len(pool),
        "recall_at_k": RETRIEVAL_TOP_K,
        "recall_hits": recall_hits,
        "recall": recall_hits / len(pool) if pool else 0.0,
        "recall_any_hits": recall_any_hits,
        "recall_any": recall_any_hits / len(pool) if pool else 0.0,
        "rank_histogram": rank_histogram,
        "precision_at_1_hits": precision_hits,
        "precision_at_1": precision_hits / len(pool) if pool else 0.0,
        "mrr": mrr,
        "distractor_total": len(resistance_results),
        "distractor_resistant_hits": resistance_hits,
        "distractor_resistance": (
            resistance_hits / len(resistance_results) if resistance_results else 0.0
        ),
    }
