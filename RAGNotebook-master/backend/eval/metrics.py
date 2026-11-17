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


def _expected_tools(record: dict) -> list[str]:
    """取期望工具列表；兼容旧的单值 expected_tool 字段"""
    tools = record.get("expected_tools")
    if tools is not None:
        return list(tools)
    single = record.get("expected_tool")
    return [single] if single else []


def is_over_budget(record: dict) -> bool:
    """调用次数是否超出该样本的预算上限（未设上限的样本恒为 False）"""
    cap = record.get("max_tool_calls")
    if cap is None:
        return False
    return len(record.get("tools_called") or []) > cap


def is_tool_selection_correct(record: dict) -> bool:
    """单条样本的工具选择是否正确。

    2026-11-17 扩展口径，为的是能测「多步」这件事 —— 在此之前只有单值
    `expected_tool`，无论调几次都只看「有没有包含那个工具」，导致
    库内无答案的样本连调 6 次依然判对（实测 q_075 单条 86.6 秒）。

    三类样本的判法：
      ① 干扰型（期望列表为空）：一次都不许调；
      ② 多步链（`tool_chain_ordered=True`）：链上工具必须**按给定顺序**都出现，
         少一步或顺序颠倒都算错 —— 有数据依赖的链（先拿 note_id 再改）顺序错了
         本身就调不通，不能算「换了条合理路径」；
      ③ 普通单步：只要包含期望工具即可，允许合理多调。

    `max_tool_calls` 先于工具匹配判定：调太多次本身就是错误形态，
    哪怕最后调对了工具也算错。
    """
    called = record.get("tools_called") or []

    if is_over_budget(record):
        return False

    expected = _expected_tools(record)
    if not expected:
        return not called

    if record.get("tool_chain_ordered"):
        # 有序子序列匹配：`in` 在迭代器上会向前消费，等价于「按顺序找到」
        remaining = iter(called)
        return all(tool in remaining for tool in expected)
    return all(tool in called for tool in expected)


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
    # 过度调用：期望一次都不调，却调了。拒答样本不算 —— 它允许先检索确认、再如实告知
    over_call = sum(
        1 for r in valid
        if not r.get("should_refuse")
        and not _expected_tools(r)
        and (r.get("tools_called") or [])
    )
    # 超出调用预算：与「选对没选对」独立统计 —— 调对了但调太多次也是体验问题
    over_budget = sum(1 for r in valid if is_over_budget(r))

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
        "over_budget_count": over_budget,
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

#: 🔴 2026-10-21：枚举/清单型问题的措辞信号。
#:
#: 粒度对齐跑完后出现 10 条 `focus_miss`（提问与要点集无交集），
#: 逐条核对发现其中 5 条**不是缺陷，而是问题类型使然**：
#:
#:   · q_069「骑行相关的记录有哪几篇」   · q_071「《思考，快与慢》我记过哪几篇」
#:   · q_068「我那些拾贝笔记，都找出来」 · q_072「线上故障复盘相关的，都给我」
#:   · q_042「上次把直觉和理性判断一起整理的那篇」
#:
#: 这类问题的**正确答案是一份清单**（哪几篇 + 每篇讲什么），
#: 而不是某篇的某条要点。用单篇要点去卡，必然0 分 —— 与`simple`
#: 被排除的理由**完全一致**，只是它们被标成了 medium/multi_source。
#:
#: ⚠️ 判据是「答案形态」而非「难度标签」：实测这 5 条的回答全部正确完整，
#: 排除它们不是给模型放水，而是把口径错误造成的假阴性剔除。
#: 剩下的 5 条 focus_miss（q_005/035/039/046/052）是**真缺陷** ——
#: 问的是内容但要点集没覆盖那个侧面，需要回去补要点。
ENUMERATION_MARKERS = (
    "哪几篇", "几篇", "都找出来", "都给我", "有哪些", "列一下", "列出来",
    "都找", "找出来", "整理出来", "有哪些相关",
)


def is_enumeration_question(record: dict) -> bool:
    """
    该样本是否是**枚举/清单型**问题（正确答案是一份清单而非内容要点）

    ⚠️ 词面判断，**只用于 Layer 4 的分母口径**，不要拿去判单条成败：
    「找出来」「有哪些」在正常内容型提问里也偶尔出现。

    :param record: 评测记录
    :return: 是否为枚举型
    """
    query = record.get("query") or ""
    return any(marker in query for marker in ENUMERATION_MARKERS)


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

    ⚠️ **分母是本层最容易出错的地方**，四条规则：

    1. **只算 medium / hard / multi_source**。`simple` 是定位型
       （问「我那篇笔记在哪」），正确答案是位置不是内容，
       拿要点卡必然 0 分 —— 那是口径造的假阴性。
    2. **排除未判定样本**（`coverage` 为 None）。算成通过会虚高，
       算成失败会冤枉；与 `summarize_judgement` 同一口径。
    3. **排除带 `gold_ambiguity` 标记的样本**（可信口径）——
       指代题/有兄弟篇的金标本身有歧义，拿它卡回答不公平。
       这与 `summarize_reference_ambiguity` 的 `trusted_*` 对齐。
    4. 🔴 **排除枚举/清单型问题**（2026-10-21 新增）——
       「有哪几篇」「都找出来」的正确答案是一份清单，不是某条要点，
       用要点卡必然 0 分。理由与排除 `simple` 同源，见 `ENUMERATION_MARKERS`。
    5. 🔴 **区分两种分母**（2026-10-21 粒度对齐后新增）：
       - `scope=focus`：分母是**本次提问真正关心的要点子集**（可信口径）
       - `scope=full`：没有粒度对齐结果，分母是**整篇要点数**

       第 5 条是首轮 34.1% 那个数字不可解读的根因：要点按整篇提炼，
       而提问只问一个侧面，答对了侧面却因其余要点没提而得 1/5。
       详见 `eval/focus_points` 模块文档。

    ⚠️ **`focus_miss` 不混进 `unjudged_records`**：前者是「提问与要点集无交集」
    （该回去补要点或改金标），后者是「裁判没判出来」（该查 API 额度）。
    两者的处置完全不同，混在一起会让分母缺口看起来像裁判故障。

    另外输出**逐条明细**：Agent 答得最差的是哪几条、漏了哪些要点。
    只有一个百分比时，「60% 覆盖」没法指导任何行动。

    :param records: 评测记录列表
    :return: 指标字典
    """
    valid = [r for r in records if not r.get("error")]

    focus_miss = [
        r for r in valid
        if r.get("focus_miss") and not r.get("enumeration_excluded")
    ]
    judged = [r for r in valid if r.get("coverage") is not None]
    pool = [r for r in judged if r.get("difficulty") in LAYER4_DIFFICULTIES]
    # 🔴 枚举/清单型问题的正确答案是「一份清单」，不是某篇的某条要点 ——
    # 与被排除的 `simple` 是同一类假阴性，必须在汇总层一并排除。
    #
    # ⚠️ 这里同时统计两种来源（2026-10-21）：
    #   · `enumeration_excluded` —— 在 `judge_coverage_record` 里就跳过的
    #   · 仍在 `pool` 里被识别出来的（历史报告 / 判定阶段未跳过的）
    # 两类都要计入并显式输出条数，否则「枚举型排除」这个数字会随
    # 接线方式变化，读报告的人无法判断排除了多少。
    enumeration_early = [
        r for r in valid
        if r.get("enumeration_excluded") and r.get("coverage") is None
    ]
    enumeration = [r for r in pool if is_enumeration_question(r)]
    enumeration_all = enumeration + [
        r for r in enumeration_early if r not in enumeration
    ]
    trusted = [
        r for r in pool if not r.get("gold_ambiguity") and not is_enumeration_question(r)
    ]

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
                # 粒度对齐留痕：分母是整篇要点数还是裁剪后的提问子集
                "scope": r["coverage"].get("scope") or "full",
                "focus_ids": r["coverage"].get("focus_ids") or [],
                "focus_total": int(r["coverage"].get("focus_total") or 0),
                # 🔴 投票留痕：判定分歧率是「这个指标有多可信」的直接度量
                "judge_votes": r["coverage"].get("judge_votes") or {},
                "judge_runs": r["coverage"].get("judge_runs") or 1,
                "judge_disputed": r["coverage"].get("judge_disputed") or [],
                "judge_disagreement_rate": r["coverage"].get("judge_disagreement_rate"),
            }
            for r in trusted
        ),
        key=lambda x: (x["coverage_rate"], x["id"] or ""),
    )

    # 🔴 focus_miss 要**按成因分类**计数：三种成因要修的地方完全不同，
    # 混成一个数字就看不出该补要点、该查金标，还是该表扬 Agent。
    focus_miss_reasons: dict[str, int] = {}
    for r in focus_miss:
        reason = r.get("focus_miss_reason") or "unknown"
        focus_miss_reasons[reason] = focus_miss_reasons.get(reason, 0) + 1

    # 全覆盖 / 零覆盖的条数：用来判断分布是否退化（全 0 或全 1 都说明口径有问题）
    full = sum(1 for d in detail if d["coverage_rate"] >= 0.999)
    empty = sum(1 for d in detail if d["coverage_rate"] <= 0.0)

    # 🔴 **口径分布必须显式记账**：混着算等于没口径。
    #   · focus —— 分母已裁到本次提问关心的子集（可信口径）
    #   · full—— 没有粒度对齐结果，分母是整篇要点数（不可解读为答案质量）
    # 只要 `full` 还有残留，主指标就不能对外当作答案质量，
    # 必须像下面那样显式降级。
    scope_counts = {
        "focus": sum(1 for d in detail if d["scope"] == "focus"),
        "full": sum(1 for d in detail if d["scope"] != "focus"),
    }
    focus_scoped_coverage = None
    if scope_counts["focus"]:
        f_covered = sum(d["covered"] for d in detail if d["scope"] == "focus")
        f_total = sum(d["total"] for d in detail if d["scope"] == "focus")
        focus_scoped_coverage = round(f_covered / f_total, 4) if f_total else None

    # 🔴 **粒度错配检测**（2026-10-20 首轮实测后加，2026-10-21 修正作用域）。
    #
    # 数据：17 条样本里 15 条落在 1~3/5 区间，几乎没有中间值。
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
    # ⚠️ **作用域必须是 `scope == "full"` 的样本**（2026-10-21 修正）：
    # 分母已经裁到提问子集的样本，分数天然会高（分母小、命中多），
    # 混进来会让分布整体上移，把真实的错配信号稀释掉。
    # 只有「分母仍是整篇要点数」的样本才受粒度错配影响。
    full_scope_detail = [d for d in detail if d["scope"] != "focus"]
    clustered = _is_granularity_mismatch(full_scope_detail)

    # 主指标能不能当答案质量读，两个条件都要满足：
    #   ① 没有粒度错配信号；
    #   ② **至少有一条样本真的做了粒度裁剪**。
    #
    # 🔴 ② 最初写的是「口径不能混用」（2026-10-21 修正过一次，仍是错的）：
    # 那版把「全部整篇口径」判为可解读，理由是「它自洽、只是更严」。
    # 实测这个宽松判定**直接掩盖了一次全量接线失效**——
    # `load_focus_map` 没解包 `samples` 键，裁剪一条都没生效，
    # `scope_counts` 全是 `full`，而报告里「不可解读」告警反而消失了。
    #
    # 教训：整篇分母**不是**「更严但仍可解读」，它就是**有偏**的 ——
    # 要点按整篇提炼而提问只问一个侧面，低分里混着「答得差」和
    # 「问的侧面没被提炼成要点」两种完全不同的原因，无法区分。
    # 所以一条都没裁剪时，必须判不可解读。
    cropped = scope_counts["focus"] > 0
    mixed_scope = 0 < scope_counts["focus"] < len(detail)
    interpretable = not clustered and not mixed_scope and cropped

    return {
        "judged_records": len(judged),
        "unjudged_records": (
            len(valid) - len(judged) - len(focus_miss) - len(enumeration_early)
        ),
        "focus_miss_records": len(focus_miss),
        "focus_miss_ids": [r.get("id") for r in focus_miss],
        "focus_miss_reasons": focus_miss_reasons,
        "excluded_simple": sum(
            1 for r in judged if r.get("difficulty") not in LAYER4_DIFFICULTIES
        ),
        "excluded_ambiguous": len(pool) - len(trusted) - len(enumeration),
        "excluded_enumeration": len(enumeration_all),
        "excluded_enumeration_ids": [r.get("id") for r in enumeration_all],
        "scored_records": len(trusted),
        "covered_points": covered,
        "total_points": total,
        # 要点覆盖率：被答到的要点数 / 分母要点数。
        # ⚠️ 当 `scope_counts['full'] > 0` 时这是**混合口径**，看
        # `focus_scoped_coverage` 与 `interpretable`。
        "key_point_coverage": covered / total if total else 0.0,
        # 粒度对齐后的可信覆盖率（只用 scope=focus 的样本）
        "focus_scoped_coverage": focus_scoped_coverage,
        "scope_counts": scope_counts,
        # 样本覆盖率：至少答到一半要点的样本占比（比逐点更抗噪）
        "records_with_majority_coverage": sum(
            1 for d in detail if d["coverage_rate"] >= 0.5
        ),
        "full_coverage_records": full,
        "zero_coverage_records": empty,
        # 粒度错配信号：为真时 `key_point_coverage` 不可当作答案质量读
        "granularity_mismatch": clustered,
        "interpretable": interpretable,
        # 🔴 **判定分歧率**（2026-10-21）：自一致性投票后的不一致比例。
        # 这是「这个指标有多可信」的直接度量 —— 分歧高说明
        # `key_point_coverage` 那个数字本身就不该被当精确值读。
        "judge_disagreement_rate": _judge_disagreement_rate(detail),
        "judge_votes_used": _judge_votes_used(detail),
        "granularity_note": _granularity_note(
            clustered,
            scope_counts,
            len(focus_miss),
            mixed_scope,
            cropped,
            focus_miss_reasons,
        ),
        "detail": detail,
    }


def _judge_disagreement_rate(detail: list[dict]) -> float | None:
    """
    汇总 Layer 4 判定的**分歧率**（要点级）。

    :param detail: `summary_layer4` 里的逐样本明细
    :return: 分歧要点数 / 参与投票的要点数；无投票信息时返回 None
    """
    disputed = 0
    voted = 0
    for row in detail:
        rate = row.get("judge_disagreement_rate")
        if rate is None:
            continue
        votes = row.get("judge_votes") or {}
        if not votes:
            continue
        # `judge_votes` 只记被判过 covered 的要点；
        # 分歧率的分母是「被至少一次判为 covered 的要点数」
        voted += len(votes)
        disputed += sum(1 for c in votes.values() if 0 < c < (row.get("judge_runs") or 1))
    return (disputed / voted) if voted else None


def _judge_votes_used(detail: list[dict]) -> int:
    """本次汇总用了几次判定投票（取众数；无投票信息时返回 1）"""
    counts: dict[int, int] = {}
    for row in detail:
        runs = row.get("judge_runs")
        if runs:
            counts[int(runs)] = counts.get(int(runs), 0) + 1
    if not counts:
        return 1
    return max(counts.items(), key=lambda kv: kv[1])[0]


def _granularity_note(
    clustered: bool,
    scope_counts: dict,
    focus_miss: int,
    mixed_scope: bool,
    cropped: bool,
    focus_miss_reasons: dict | None = None,
) -> str:
    """生成粒度相关告警文案（多条原因并列，而不是只报第一条）"""
    notes: list[str] = []
    if clustered:
        notes.append(
            "整篇分母的样本里覆盖率异常集中在低分区 —— "
            "金标按整篇提炼要点、而提问只问其中一个侧面，"
            "因此低分不代表答得差"
        )
    if mixed_scope:
        notes.append(
            f"分母口径混用：{scope_counts.get('focus', 0)} 条按提问子集、"
            f"{scope_counts.get('full', 0)} 条按整篇要点数，"
            "两者被平均在一起，数字含义不明确"
            "（先跑 eval.build_focus_map 补齐，再 --rejudge）"
        )
    if not cropped:
        notes.append(
            "没有任何样本完成粒度裁剪，分母全是整篇要点数 —— "
            "低分里混着「答得差」与「问的侧面没被提炼成要点」两种原因，"
            "无法区分（检查 focus_map.json 是否已生成、跑 eval.build_focus_map）"
        )
    if focus_miss:
        gap = (focus_miss_reasons or {}).get("key_point_gap", 0)
        notes.append(
            f"{focus_miss} 条样本的提问与要点集无交集（focus_miss），已排除在分母外"
            + (f"，其中 {gap} 条是真正的要点缺口" if gap else "")
        )
    if not notes:
        return ""
    return "；".join(notes) + "。主指标当前**不可解读为答案质量**。"


def _is_granularity_mismatch(detail: list[dict]) -> bool:
    """
    判断覆盖率分布是否异常集中（金标粒度与提问粒度错配的信号）

    ⚠️ **入参必须是 `scope == "full"` 的样本**（2026-10-21 修正）：
    分母已裁到提问子集的样本分数天然偏高，混进来会稀释信号。

    🔴 **不能用方差**（试过，失败）：首轮真实分布 stdev=0.2428，
    并不比正常分布小 —— 因为它是「双峰」（多数 1~2/5 + 一个 5/5 满分），
    方差被满分那一条撑起来了。方差在这里**测不到**要测的东西。

    ✅ **改用「低分堆积度」**：错配的真实特征是**绝大多数样本集中在低分区**，
    而与「是否答得好」无关。高分样本（答对了整篇）少数几条不会破坏这个特征。

    判据：`低分（≤40%）占比>= 70% 且 均值 < 0.5`。
    `and 均值 < 0.5` 这一条很重要 —— 它保证「整体答得好、只是分布窄」不被误报。

    :param detail: `summary_layer4` 里的逐条明细（应已过滤为 full 口径）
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


# ---------------------------------------------------------------- 失败归因
#
# 为什么需要（2026-11-17）：此前每条样本只有「对 / 错」，报告能说「85.9% 选对」，
# 但说不出错的 14 条里几条是工具选错、几条是检索没召回、几条是超预算反复试。
# 面试与迭代都需要「错在哪一类」，而不只是「错了」。

FAILURE_TYPES = {
    "execution_error": "执行异常（超时/崩溃）",
    "over_budget": "工具调用次数超上限",
    "tool_wrong": "工具选错或漏选",
    "retrieval_miss": "标准来源未进 top-k",
    "no_refusal": "库内无答案却未如实告知",
    "ok": "无失败",
}


def classify_failure(record: dict) -> str:
    """
    单条样本的失败归因（互斥，按上游先后取第一个命中）

    🔴 只给一个标签，不叠加：一条样本可能既「工具选错」又「检索未命中」，
    多标签会让各类之和超过总数、也没法按严重度排序。取最上游那个 ——
    工具都选错了，它带回来的检索结果本来就不该拿来评召回。

    :param record: 单条评测记录
    :return: FAILURE_TYPES 里的键
    """
    if record.get("error"):
        return "execution_error"
    if is_over_budget(record):
        return "over_budget"
    if not is_tool_selection_correct(record):
        return "tool_wrong"
    if expected_titles(record) and not is_recall_hit(record):
        return "retrieval_miss"
    if record.get("should_refuse") and not has_refusal_language(record.get("answer") or ""):
        return "no_refusal"
    return "ok"


def summarize_failures(records: list[dict]) -> dict:
    """按失败类型计数；execution_error 也计入，但注明不进指标分母"""
    counter: dict[str, int] = {key: 0 for key in FAILURE_TYPES}
    for r in records:
        counter[classify_failure(r)] += 1
    return counter


def summarize_latency(records: list[dict]) -> dict:
    """
    耗时与成本汇总

    分位数比平均值有用：P95 决定「用户最烦的那次有多烦」，
    平均会被少量快样本拉低。评测是无缓存、每轮新会话的冷启动场景，
    因此这些数字是**上界**，不能当线上体验对外说。
    """
    lat = sorted(r["latency"] for r in records if isinstance(r.get("latency"), (int, float)))
    tokens = [r.get("tokens") or {} for r in records]
    detail = [r.get("latency_detail") or {} for r in records]

    def pct(values: list[float], q: float) -> float:
        if not values:
            return 0.0
        idx = min(len(values) - 1, max(0, round(q * (len(values) - 1))))
        return round(values[idx], 2)

    def avg(key: str) -> float:
        vals = [float(d[key]) for d in detail if isinstance(d.get(key), (int, float))]
        return round(sum(vals) / len(vals), 2) if vals else 0.0

    ttfts = [float(d["ttft"]) for d in detail if isinstance(d.get("ttft"), (int, float))]

    return {
        "count": len(lat),
        "p50": pct(lat, 0.5),
        "p95": pct(lat, 0.95),
        "max": round(lat[-1], 2) if lat else 0.0,
        "avg_llm": avg("llm"),
        "avg_tools": avg("tools"),
        "avg_overhead": avg("overhead"),
        "avg_ttft": round(sum(ttfts) / len(ttfts), 2) if ttfts else None,
        "ttft_coverage": f"{len(ttfts)}/{len(records)}",
        "tokens_in": sum(int(t.get("input") or 0) for t in tokens),
        "tokens_out": sum(int(t.get("output") or 0) for t in tokens),
    }
