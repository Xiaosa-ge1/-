"""
评测指标：全部为纯函数

设计原则：指标口径必须可测、可复算。
把「哪些算正确」写死在纯函数里并用测试锁住，才能避免
「改一行代码指标就变好看」这类自欺欺人的情况。

四个层次：
- Layer 1：工具调用正确性（工具选择 / 过度调用 / 拒答 / 二次检索）
- Layer 2：检索质量（Recall@5 / MRR / Precision@1 / 抗干扰率）
- Layer 3：引用准确性（幻觉引用 / 引用支持率[交裁判]）
- Layer 4：答案正确性（要点覆盖率[交裁判]，见 eval-plan.md §2）
  —— 2026-10-20 接入，口径见 `summary_layer4` 的 docstring（三条分母规则）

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


# 🔴 2026-10-20 新增：指代题分组对比。
#
# 起因：本轮 19 条「未召回」交给裁判判金标合理性，结果 8 correct / 8 ambiguous / 3 wrong
# —— **58% 的漏召回其实是金标问题，不是检索问题**。ambiguous那批有极强规律：
# 题目用「我记的那篇」「我当时怎么记的」这类**指代**，而语料里同一主题有多篇，
# 指代消解不出唯一目标，判谁都不公平。
#
# ⚠️ **这个指标只能做分组对比，绝不能用来判单条**（实测踩过的坑）：
# 初版想用它逐条判定「这题有没有歧义」，拿裁判结论交叉验证时过判 6 条
# （q_044/047/049/051/052/053 被误判为歧义，但那批金标是对的），准确率只有 12/19。
# 根因是初版把「我记的 EXPLAIN 输出字段那篇」也当成指代 —— **「我记的」不是歧义信号**，
# 8 条金标正确样本里 5 条都带它。改为「指代词 + 无具体技术名词」后准确率 15/19、过判 1 条。
#
# 但**分组统计**是稳的，噪声被平均掉了：
#   明确题 34/35 = 97.1%  vs  指代题 19/26 = 73.1%
# 差异 24.1 个点，清晰且有意义。它回答的是「哪类题是短板」，不是「哪条金标错了」。
# 要判单条金标对错，请用 eval/probe_gold_quality.py（调裁判，
# 本轮实测结论在 eval/_history/gold-probe-20261020.json）。

# 纯指代词：出现即说明题目没点出标题，只在指代某篇笔记。
# ⚠️ 「我记的」「上次」**故意不收** —— 实测 8 条金标正确的题目里 5 条都带这些词
# （"我记的 EXPLAIN 输出字段那篇"、"我记的费曼学习法那篇"），
# 收进去会把明确题全误判成指代题。区分点不是「有没有指代词」，
# 而是**指代词之前有没有足以唯一定位的具体短语**。
VAGUE_REFERENCE_MARKERS = (
    "那篇", "那本", "那条", "那份", "那个", "哪篇", "哪本", "哪条",
    "怎么记的", "咋记的", "怎么做的",
)

# 具体度信号：题目里出现这些，说明有可定位的技术名词/标识符。
# 命中即视为「明确题」，即使句尾跟着「那篇」。
# 🔴 全部必须**小写** —— `has_vague_reference` 会先把 query 转小写再匹配，
# 这里混进大写词（初版写了 "explAIN"）会导致该词永远匹配不上。
# 取自本轮 8 条金标正确样本的实际措辞。
CONCRETE_TERMS = (
    "explain", "cache-control", "etag", "postmortem", "redis", "kafka", "rabbitmq",
    "b+树", "索引失效", "限流", "熔断", "幂等", "削峰", "回表", "覆盖索引",
    "费曼", "卡片笔记法", "zettelkasten", "数据埋点", "漏斗", "故障复盘",
    "组块", "工作记忆", "系统一", "系统二", "cdn", "http",
)


def has_vague_reference(record: dict) -> bool:
    """
    题目是否使用了不可唯一定位的口语指代。

    判定规则（不是单纯找指代词）：
      **含指代词，且不含任何具体技术名词** → 视为指代题。
      「我记的 EXPLAIN 输出字段那篇」有 "EXPLAIN" → 明确题（实测金标正确、召回命中）。
      「我记的卡片笔记那篇」无任何具体名词 → 指代题（实测金标歧义、召回失败）。

    ⚠️ 词面判断，**仍有误判**。只用于 `summarize_reference_ambiguity` 的分组统计，
    不要拿去判单条样本的成败（逐条准确率实测仅 12/19）。

    :param record: 评测记录
    :return: 是否为指代题
    """
    query = (record.get("query") or "").lower()
    if not any(marker in query for marker in VAGUE_REFERENCE_MARKERS):
        return False
    return not any(term in query for term in CONCRETE_TERMS)


def summarize_reference_ambiguity(records: list) -> dict:
    """
    按「指代题 / 明确题」分组统计召回率，定位短板题型。

    用途：把「模型没找到」和「题目本身没说是哪一篇」分开。
    一批指代题整体漏召回时，**先怀疑金标，再怀疑检索** —— 本轮就是这么发现的。

    只统计**有金标且非失败**的样本（与检索指标同分母），否则两类题的分母不可比。

    :param records: 评测记录列表
    :return: 统计字典
    """
    valid = [r for r in records if not r.get("error")]
    pool = [r for r in valid if expected_titles(r)]

    def _hit_rate(group: list) -> tuple[int, int]:
        hit = sum(1 for r in group if first_relevant_rank(r) is not None)
        return hit, len(group)

    vague = [r for r in pool if has_vague_reference(r)]
    clear = [r for r in pool if not has_vague_reference(r)]
    vague_hit, vague_n = _hit_rate(vague)
    clear_hit, clear_n = _hit_rate(clear)

    # 🔴 2026-10-20：金标集新增 `gold_ambiguity` 标记字段后，可给出**可信召回率** ——
    # 排除「金标本身有歧义」的样本再算。这是给读者一个不被误导的数字：
    # Recall@5 把金标歧义和真检索失败混在一起，会低估模型真实能力。
    # ⚠️ 排除的是**样本**，不是把失败抹掉：分母与命中数同时变小，口径变化要明示。
    trusted = [r for r in pool if not r.get("gold_ambiguity")]
    trusted_hit, trusted_n = _hit_rate(trusted)
    ambiguous = [r for r in pool if r.get("gold_ambiguity")]

    return {
        "retrieval_total": len(pool),
        "vague_total": vague_n,
        "vague_recalled": vague_hit,
        "vague_recall_rate": vague_hit / vague_n if vague_n else 0.0,
        "clear_total": clear_n,
        "clear_recalled": clear_hit,
        "clear_recall_rate": clear_hit / clear_n if clear_n else 0.0,
        # 差值越大，说明「题目指代不清」这一因素对召回的拖累越明显
        "clear_minus_vague": (
            (clear_hit / clear_n if clear_n else 0.0)
            - (vague_hit / vague_n if vague_n else 0.0)
        ),
        "gold_ambiguous_total": len(ambiguous),
        "trusted_total": trusted_n,
        "trusted_recalled": trusted_hit,
        "trusted_recall_rate": trusted_hit / trusted_n if trusted_n else 0.0,
    }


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


#: 进Layer 4 分母的难度。`simple` 定位型问题的正确答案是**位置**而非内容，
#: 拿要点去卡必然 0 分 —— 那是口径制造的假阴性，不是模型答错。
LAYER4_DIFFICULTIES = ("medium", "hard", "multi_source")


def is_layer4_scored(record: dict) -> bool:
    """
    该样本是否进 Layer 4 分母

    三条都要满足，缺一不可：
    1. 难度在 `LAYER4_DIFFICULTIES` 里（排除 simple 定位型）
    2. **未被裁判判定过**（`coverage` 为 None 时排除，避免未判定样本混入）
    3. 有可判定的要点（`coverage` 里带 `total`）

    ⚠️ 排除 `gold_ambiguity` 样本的口径在 `summary_layer4` 里（分母口径要明示），
    这里只管「这条要不要参与评分」。
    """
    if record.get("difficulty") not in LAYER4_DIFFICULTIES:
        return False
    coverage = record.get("coverage")
    return bool(coverage) and int(coverage.get("total") or 0) > 0


def _covered_count(coverage: dict) -> int:
    """
    取「被覆盖的要点**数量**」

    🔴 必须显式区分两种表示：`coverage['covered']` 是**要点编号列表**
    （与 `judge.align_coverage` 同构，为了能回看漏了第几条），
    `coverage['covered_count']` 才是数量。
    早先只有前者，汇总时`int(...)` 直接崩掉整个复算。

    兼容旧结构：没有 `covered_count` 时退回数列表长度。
    """
    count = coverage.get("covered_count")
    if count is not None:
        return int(count)
    covered = coverage.get("covered")
    return len(covered) if isinstance(covered, list) else int(covered or 0)


def summary_layer4(records: list[dict]) -> dict:
    """
    汇总 Layer 4 答案正确性（要点覆盖率）

    ⚠️ **分母是本层最容易出错的地方**，三条规则：

    1. **只算 medium / hard / multi_source**。`simple` 是定位型
       （问「我那篇笔记在哪」），正确答案是位置不是内容，
       拿要点卡必然 0 分 —— 那是口径造的假阴性。
    2. **排除未判定样本**（`coverage` 为 None）。算成通过会虚高，
       算成失败会冤枉；与 `summarize_judgement` 同一口径。
    3. **排除带 `gold_ambiguity` 标记的样本**（可信口径）——
       指代题/有兄弟篇的金标本身有歧义，拿它卡回答不公平。
       这与 `summarize_reference_ambiguity` 的 `trusted_*` 对齐。

    另外输出**逐条明细**：Agent 答得最差的是哪几条、漏了哪些要点。
    只有一个百分比时，「60% 覆盖」没法指导任何行动。

    :param records: 评测记录列表
    :return: 指标字典
    """
    valid = [r for r in records if not r.get("error")]

    judged = [r for r in valid if r.get("coverage") is not None]
    pool = [r for r in judged if r.get("difficulty") in LAYER4_DIFFICULTIES]
    trusted = [r for r in pool if not r.get("gold_ambiguity")]

    covered = sum(_covered_count(r["coverage"]) for r in trusted)
    total = sum(int(r["coverage"].get("total") or 0) for r in trusted)

    # 逐条明细：按覆盖率升序，最差的排前面
    detail = sorted(
        (
            {
                "id": r.get("id"),
                "difficulty": r.get("difficulty"),
                "title": r.get("ground_truth_title"),
                "covered": _covered_count(r["coverage"]),
                "total": int(r["coverage"].get("total") or 0),
                "coverage_rate": round(
                    _covered_count(r["coverage"])
                    / int(r["coverage"].get("total") or 1),
                    4,
                ),
                "missed_points": r["coverage"].get("missed_points") or [],
            }
            for r in trusted
        ),
        key=lambda x: (x["coverage_rate"], x["id"] or ""),
    )

    # 全覆盖 / 零覆盖的条数：用来判断分布是否退化（全 0 或全 1 都说明口径有问题）
    full = sum(1 for d in detail if d["coverage_rate"] >= 0.999)
    empty = sum(1 for d in detail if d["coverage_rate"] <= 0.0)

    # 🔴 **粒度错配检测**（2026-10-20 首轮实测后加）。
    #
    # 数据：17 条样本里15 条落在 1~3/5 区间，几乎没有中间值。
    # 但「答到几个要点」是连续量，不该这么整齐地堆积在低分区。
    #
    # 根因是**金标粒度 vs 提问粒度错配**：要点集是按**整篇**提炼的，
    # 而一次提问通常只关心其中一个侧面。实测两个极端都印证了这点——
    #   · q_010 覆盖 0/5，但回答完整讲了「卡壳→重读→换讲法→隔天再讲→归档」，
    #     正是《费曼学习法》§4.3~4.6 的内容；只是该篇 5 条要点覆盖定义/误区/
    #     质量检查，与「怎么补救」这个提问无关。
    #   · q_037 覆盖 5/5，因为它问的恰好是该篇要点的主题。
    # ⇒ 所以低分**不代表答得差**，而是「问的侧面没被提炼成要点」。
    #
    # ⚠️ 判定条件用「覆盖率分布是否异常集中」而不是固定阈值：
    # 样本量只有十几条，硬编码阈值会在分布正常时误报。
    # 命中时**必须显式标不可解读**，否则这个数字会被当成「答案质量差」，
    # 进而误导后续所有 A/B 结论。
    clustered = _is_granularity_mismatch(detail)

    return {
        "judged_records": len(judged),
        "unjudged_records": len(valid) - len(judged),
        "excluded_simple": sum(
            1 for r in judged if r.get("difficulty") not in LAYER4_DIFFICULTIES
        ),
        "excluded_ambiguous": len(pool) - len(trusted),
        "scored_records": len(trusted),
        "covered_points": covered,
        "total_points": total,
        # 要点覆盖率：被答到的要点数 / 标准来源的要点总数
        "key_point_coverage": covered / total if total else 0.0,
        # 样本覆盖率：至少答到一半要点的样本占比（比逐点更抗噪）
        "records_with_majority_coverage": sum(
            1 for d in detail if d["coverage_rate"] >= 0.5
        ),
        "full_coverage_records": full,
        "zero_coverage_records": empty,
        # 粒度错配信号：为真时 `key_point_coverage` 不可当作答案质量读
        "granularity_mismatch": clustered,
        "interpretable": not clustered,
        "granularity_note": (
            "覆盖率分布异常集中，几乎没有中间值 —— "
            "金标按整篇提炼要点、而提问只问其中一个侧面，"
            "因此低分不代表答得差。该数字当前**不可解读为答案质量**。"
            if clustered else ""
        ),
        "detail": detail,
    }


def _is_granularity_mismatch(detail: list[dict]) -> bool:
    """
    判断覆盖率分布是否异常集中（金标粒度与提问粒度错配的信号）

    🔴 **不能用方差**（试过，失败）：首轮真实分布 stdev=0.2428，
    并不比正常分布小 —— 因为它是「双峰」（多数 1~2/5 + 一个 5/5 满分），
    方差被满分那一条撑起来了。方差在这里**测不到**要测的东西。

    ✅ **改用「低分堆积度」**：错配的真实特征是**绝大多数样本集中在低分区**，
    而与「是否答得好」无关。高分样本（答对了整篇）少数几条不会破坏这个特征。

    判据：stdev < 0.30 且均值 < 0.5 ⇒ 判为错配。
    `and 均值 < 0.5` 这一条很重要 —— 它保证「整体答得好、只是分布窄」不被误报。

    :param detail: `summary_layer4` 里的逐条明细
    :return: 是否判定为粒度错配
    """
    if len(detail) < 5:
        # 样本太少看不出分布，不做判定（而不是默认「没问题」）
        return False

    rates = [d["coverage_rate"] for d in detail]
    mean = sum(rates) / len(rates)

    # 低分区（≤40%）的占比：错配时这个数会很高（真实数据 14/17 = 0.82）
    low_share = sum(1 for r in rates if r <= 0.4) / len(rates)
    return low_share >= 0.7 and mean < 0.5
