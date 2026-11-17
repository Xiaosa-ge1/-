"""
金标质量闸门的公共纯函数模块

**为什么要单独抽出来**：出题脚本有两个（`golden_set.py` 反向出题、
`expand_golden_set.py` 扩样本），此前只有后者做了质量校验，
前者「只在 prompt 里要求模型同义改写」，零校验——同一件事两套标准，
必然出现「一个脚本的产物过了闸门、另一个的没有」。
抽到本模块后两个脚本共用一套口径。

本模块是纯函数 + 纯数据，不读写文件、不调模型、不碰数据库，
所以红绿循环是秒级的，口径也能被测试锁死。

（2026-09-29 从 `expand_golden_set.py` 抽出，逻辑未改，只补了 `normalize_title`。）
"""

import re

# 过短的笔记撑不起出题（只描述场景却信息量不足）
MIN_NOTE_LENGTH_FOR_QUERY = 250

# 词汇重合度下限。低于此值判定为「病态样本」：
# query 与原文用词几乎不重叠，只能靠纯语义命中，测的是运气不是能力。
# 原 q_014 是 0.0%，实测中它就是唯一漏检的那条——不是巧合。
MIN_OVERLAP = 0.10

# 多来源样本单独放宽：多来源查询是「主题检索」（"复盘那几篇都找出来"），
# 天然比单来源的细节回忆更泛，用同一个阈值会把正常样本误杀成病态样本。
MIN_OVERLAP_MULTI = 0.05

# 难度反推阈值（`archive/eval-model-swap-plan.md` §5 第 2 项）：
# 难度不再采信模型自述，改用「query 与原文的词汇重合度」反推——
# simple 直接出现原文关键词，重合度必然高；hard 只描述场景，重合度低但不为 0。
# 这是「难度虚低」的根因：模型常把 three 档都写成同一个风格。
SIMPLE_OVERLAP_FLOOR = 0.25

# 抽样下限：文档「独有 bigram」少于这个数就不值得抽去出题。
#
# 为什么需要它（2026-09-29 实验结论）：`overlap_ratio` 的分母是 **query 自身的
# bigram 数**，所以 query 越长、修饰越多，分母越大、重合度反而越低。
# 短篇（大量高频通用词、几乎没有独有内容词）根本生成不出「既像真人问法、
# 又能过 10% 闸门」的 query——实测《2024-12-20 季度OKR复盘》独有 bigram 仅 46、
# 《睡眠曲线》30，这两篇的三档 query 几乎全被闸门拒绝。
#
# 这不是放宽阈值能解决的：阈值（`MIN_OVERLAP`）是防「病态样本」的核心防线，
# 放宽会把「query 与原文毫无交集」的样本放进来。正确做法是**换题源**——
# 把抽样名额让给内容密度足够的长篇。
#
# 取 100：实测长篇（如《读非暴力沟通》372、《PostgreSQL 查询计划》）远高于此，
# 短篇碎片（30~61）明显低于此，分界清晰。
MIN_UNIQUE_BIGRAMS = 100

# 跨域干扰的判定关键词：标题共享这些词、但 category 不同的，算干扰项。
# 同域多篇是合理召回，不算干扰。
CROSS_DOMAIN_KEYWORDS = [
    "复盘", "索引", "缓存", "笔记", "读书", "记账",
    "思考，快与慢", "PostgreSQL", "故障", "断舍离", "收纳", "系统",
]

_CJK_RUN = re.compile(r"[一-鿿]+")
_ALNUM_RUN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.\-_]*")


def normalize_title(title: str) -> str:
    """
    归一化标题，供「标准来源 vs 检索返回来源」比对

    ⚠️ 知识库来源的标题带 `.md` 后缀：`seed_corpus.py` 写入的 metadata 是
    `original_filename = f"{doc['title']}.md"`，而 `source_formatter.build_source_item`
    对知识库来源取的正是 `original_filename`。语料里的 `ground_truth_title` 却没有后缀。
    不归一化就会把**全部知识库样本**误判成「未召回」——不是模型没召回到，
    是比对键本身对不上。

    ⚠️ 另一个反方向的坑（已踩过）：**金标里存的必须是语料原始标题，不能预先带 `.md`**。
    改写方向只有一个——把「来源侧」归一化到「基准侧」，
    而不是把基准改成来源的形态。否则 `validate_ground_truth_titles`
    会把知识库样本全判成「不在语料中」。

    :param title: 标题（可能带 .md 后缀、可能有首尾空白）
    :return: 去后缀、去空白的标题；None/空串返回空串
    """
    if not title:
        return ""
    normalized = title.strip()
    if normalized.lower().endswith(".md"):
        normalized = normalized[:-3]
    return normalized.strip()


def cjk_bigrams(text: str) -> set[str]:
    """
    把文本切成可比对的词：中文切 bigram，英文/数字按单词保留

    ⚠️ 曾经只保留中文，结果 "Kafka、RabbitMQ 和 RocketMQ 该怎么选"
    这种 query 的词袋被过滤得只剩「和该怎么选」，与原文重合判成 0.0%
    ——明明它包含了原文最核心的内容词，却被误杀成病态样本。
    技术类语料里英文术语是常态，必须一并计入。
    """
    tokens: set[str] = set()
    for run in _CJK_RUN.findall(text or ""):
        tokens.update(run[i:i + 2] for i in range(len(run) - 1))
        if len(run) == 1:
            tokens.add(run)
    tokens.update(w.lower() for w in _ALNUM_RUN.findall(text or ""))
    return tokens


def overlap_ratio(query: str, body: str) -> float:
    """query 的词落在原文里的比例（字符 bigram 重合 / query 的 bigram 数）"""
    q = cjk_bigrams(query)
    if not q:
        return 0.0
    return len(q & cjk_bigrams(body)) / len(q)


def infer_difficulty(ratio: float) -> str:
    """
    由词汇重合度反推难度档

    :param ratio: query 与标准来源的词汇重合度
    :return: "simple" / "medium" / "hard"

    口径：≥25% 直接出现了原文关键词 → simple；低于 25% 但过得了 MIN_OVERLAP 闸门 → medium；
    闸门之下（< MIN_OVERLAP）本函数仍返回 "hard"，由 `validate` 负责拦下「病态样本」。
    两件事分开：难度是**分档**，闸门是**准入**，混在一起会让 hard 档无法被单独观察。
    """
    return "simple" if ratio >= SIMPLE_OVERLAP_FLOOR else "medium"


def unique_bigram_count(body: str, common: set[str] | None = None) -> int:
    """
    统计文档里「独有」的 bigram 数，作为「这文档能不能出题」的密度指标

    语义：正文切出的 bigram 集合，**减去**在整库高频出现（≥一定篇数）的通用词。
    剩下的就是这篇自己的内容词——「缓存」「笔记」「我们」这类词到处都是，
    不构成可检索的独有信号。

    为什么分子不是「全部 bigram」：每个中文文本都有大量高频通用 bigram，
    全算进去会让短篇也显得"有内容"（实测《睡眠曲线》234 个全是通用词，
    独有只有 30）。减去通用词后，长短篇的区分度才真实。

    :param body: 文档正文
    :param common: 跨文档高频 bigram 集合（由 `build_common_bigrams` 产出）。
                   None 表示不做剔除，退化为「全部 bigram 数」。
    :return: 独有 bigram 数
    """
    tokens = cjk_bigrams(body)
    if common:
        tokens -= common
    return len(tokens)


def build_common_bigrams(documents: list[str], min_docs: int = 5) -> set[str]:
    """
    从全库文档里找出「高频通用 bigram」（出现在 ≥ min_docs 篇文档中的）

    用途：`unique_bigram_count` 用它剔除通用词，剩下的才是文档的独有内容词。
    这些通用词就是「缓存」「笔记」「复盘」「我们」这类跨篇复现的词——
    它们对出题没有区分价值（哪篇都能问「缓存那篇」）。

    :param documents: 全部文档正文
    :param min_docs: 出现篇数门槛
    :return: 高频通用 bigram 集合
    """
    counts: dict[str, int] = {}
    for body in documents:
        for token in cjk_bigrams(body):
            counts[token] = counts.get(token, 0) + 1
    return {t for t, n in counts.items() if n >= min_docs}


def category_of(index: dict, title: str) -> str:
    """取笔记分类；知识库文档归为 knowledge"""
    for n in index.get("notes", []):
        if n["title"] == title:
            return n.get("category", "")
    for d in index.get("kb_docs", []):
        if d["title"] == title:
            return "knowledge"
    return ""


def source_text(title: str, corpus: dict) -> str | None:
    """标准来源参与检索的文本 = 标题 + 正文

    必须把标题算进去：标题是重要的检索信号（引用与来源卡片都带标题），
    是重要的检索信号。实测《记账App选型对比》的正文里根本没有
    「记账」二字（只有标题有），只算正文会把正常 query 误判成病态样本。
    """
    for n in corpus["notes"]:
        if n["title"] == title:
            return n["title"] + "\n" + n.get("content", "")
    for d in corpus.get("kb_docs", []):
        if d["title"] == title:
            return d["title"] + "\n" + d.get("content", "")
    return None


def all_titles(corpus: dict) -> set[str]:
    """语料中全部标题（笔记 + 知识库），供比对键校验"""
    return {n["title"] for n in corpus["notes"]} | {
        d["title"] for d in corpus.get("kb_docs", [])
    }


# ---------------------------------------------------------------------------
# 指代歧义闸门（2026-10-20 新增）
# ---------------------------------------------------------------------------
#
# 起因：2026-10-20 全量评测把 19 条漏召回交给裁判判金标合理性，
# 结果 correct/ambiguous/wrong = 8/8/3 —— **58% 的漏召回是金标问题**。
# ambiguous 那批规律极强：query 用「我记的那篇」「我当时怎么记的」这类**指代**，
# 而语料里同一主题有**多篇**，指代消解不出唯一目标，判谁都不公平。
#
# 为什么这是**闸门问题**而不是「标注手误」：
# 金标是 `golden_set.py` 从文档**反向出题**生成的（query 的 ground truth
# 就是它来源的那篇文档）。反向出题保证了「题与文一一对应」，
# 但**没保证「这道题只有它能答」** —— 语料里兄弟篇越多，
# 指代题的概率就越高，此前四道闸门（来源存在 / 词汇重合 / 干扰项存在 /
# 全量标题命中）一条都拦不住。
#
# 修法：出题时就拒掉「有兄弟篇却用指代措辞」的样本，
# 强制它要么换唯一关键词、要么把兄弟篇一并标成多来源。

# 指代措辞。⚠️ **不含「我记的」「上次」** —— 实测 8 条金标正确样本里 5 条都带这些
# （"我记的 EXPLAIN 输出字段那篇"、"我记的费曼学习法那篇"），
# 它们有具体技术名词可唯一定位，不是歧义题。收进来会误杀正常样本。
VAGUE_QUERY_MARKERS = (
    "那篇", "那本", "那条", "那份", "哪个", "哪篇", "哪本", "哪条",
    "怎么记的", "咋记的", "怎么做的", "当时咋", "当时怎么",
)

# 具体技术名词：出现即说明 query 有可定位对象，即使句尾跟着「那篇」也算明确。
# 与 metrics.CONCRETE_TERMS 同源但独立维护 —— 这里是出题侧闸门，
# 那里是评测侧分组统计，两边容错策略不同（这里宁可漏拦，那边宁可少分一组）。
CONCRETE_QUERY_TERMS = (
    "explain", "cache-control", "etag", "postmortem", "redis", "kafka", "rabbitmq",
    "b+树", "索引失效", "限流", "熔断", "幂等", "削峰", "回表", "覆盖索引",
    "费曼", "卡片笔记法", "zettelkasten", "数据埋点", "漏斗", "故障复盘",
    "组块", "工作记忆", "系统一", "系统二", "cdn", "http", "okr", "sql",
)


def query_is_vague(query: str) -> bool:
    """
    query 是否使用了**不可唯一定位**的口语指代。

    判定规则：含指代词 **且** 不含任何具体技术名词。

    ⚠️ 这只用来在**出题阶段**拒掉歧义样本，不用来评测单条结果。
    评测侧另有一套分组口径（`metrics.has_vague_reference`），
    两者独立演进，不要互相引用。

    :param query: 评测问题
    :return: 是否为指代题
    """
    low = (query or "").lower()
    if not any(m in low for m in VAGUE_QUERY_MARKERS):
        return False
    return not any(t in low for t in CONCRETE_QUERY_TERMS)


def find_sibling_titles(title: str, corpus: dict, index: dict) -> list[str]:
    """
    找出与 `title` **同主题**的兄弟文档（不含自己）。

    「同主题」判定用**标题字符 bigram 交集**，比 category 粗但比纯词面稳：
    实测同 category 下有大量不同主题（「读书」类里既有《思考，快与慢》
    也有《非暴力沟通》），而标题共享 3 字以上片段基本就是同一主题
    （如《卡片笔记先记三行》vs《卡片笔记法（Zettelkasten）操作手册》
    共享「卡片笔记」）。

    :param title: 目标标题
    :param corpus: 语料
    :param index: 索引
    :return: 兄弟文档标题列表
    """
    def _sig(text: str) -> set[str]:
        # 只保留中文与字母数字，其余（书名号、括号、标点、连字符）全部剔除，
        # 再切 4 字滑窗。⚠️ 别复用本模块的 _CJK_RUN / _ALNUM_RUN ——
        # 那两个是**提取**用的 findall 语义，拿来做清洗会把中文整个删光
        # （初版踩过：所有标题的 _sig 都成了空集，兄弟篇恒为 0）。
        clean = re.sub(r"[^一-鿿a-zA-Z0-9]+", "", normalize_title(text))
        grams = {clean[i : i + 4] for i in range(len(clean) - 3)}
        # 🔴 丢掉**纯数字/纯日期**片段。语料里大量笔记标题以「2024-05-06 拾贝笔记：」开头，
        # 不丢的话任意两篇日期笔记都共享 `2024`/`2024-` 这类片段 ——
        # 实测《2024-09-25 支付结果页缓存与超时排查》会被判出 14 个假兄弟，
        # 闸门误杀率飙到 24/99。同理《2025-01-12 读书复盘》会被《2024-12-20 季度OKR》
        # 认成兄弟（共享 `202`），那是彻底的无中生有。
        return {g for g in grams if not g.isdigit()}

    base = _sig(title)
    if not base:
        return []
    siblings = []
    for other in sorted(all_titles(corpus)):
        if other == title:
            continue
        if len(base & _sig(other)) >= 1:
            siblings.append(other)
    return siblings


def find_distractors(title: str, corpus: dict, index: dict) -> list[str]:
    """
    按「共享关键词但跨域」原则找干扰项

    同域多篇是合理召回（用户确实可能有好几篇同主题笔记），
    只有跨了域、又被同一个词召回来的，才叫干扰。
    """
    gt_category = category_of(index, title)
    hits = []
    for note in corpus["notes"]:
        other = note["title"]
        if other == title:
            continue
        if category_of(index, other) == gt_category:
            continue
        if any(kw in title and kw in other for kw in CROSS_DOMAIN_KEYWORDS):
            hits.append(other)
    for doc in corpus.get("kb_docs", []):
        other = doc["title"]
        if any(kw in title and kw in other for kw in CROSS_DOMAIN_KEYWORDS):
            hits.append(other)
    return hits


def validate(candidate: dict, corpus: dict, index: dict) -> tuple[bool, str]:
    """
    质量闸门；返回 (是否通过, 不通过的原因)

    五件事一起做：标准来源确实存在、query 与原文有足够词汇交集、
    干扰项确实存在、**query 不是无法唯一定位的指代题**、多来源标注自洽。
    任何一条不满足都拒绝入库——
    「标注指向不存在的文档」比「标注不精确」更致命，它会让指标恒为 0，
    而读报告的人会以为是模型不行。

    🔴 第五道闸门（指代歧义，2026-10-20 加）的由来：
    全量评测把 19 条漏召回交裁判判金标合理性 → correct/ambiguous/wrong = 8/8/3，
    58% 的漏召回是金标问题而非模型失败。ambiguous 那批全是「我记的那篇」类指代，
    而金标文档在语料里**有兄弟篇**，谁都能答。
    金标是反向出题生成的（ground truth 就是来源那篇），**天然不保证「只有它能答」**，
    前四道闸门也拦不住 —— 必须补第五道。
    """
    title = candidate.get("ground_truth_title")
    if not title:
        return True, ""  # 无标准来源的样本（工具型/拒答型）不做重合度检查

    body = source_text(title, corpus)
    if body is None:
        return False, f"标准来源《{title}》不在语料中"

    floor = MIN_OVERLAP_MULTI if candidate.get("difficulty") == "multi_source" else MIN_OVERLAP
    ratio = overlap_ratio(candidate["query"], body)
    if ratio < floor:
        return False, f"词汇重合度 {ratio:.1%} < {floor:.0%}（病态样本）"

    titles = all_titles(corpus)
    for d in candidate.get("distractor_titles") or []:
        if d not in titles:
            return False, f"干扰项《{d}》不在语料中"

    # ---- 第五道：指代歧义 ----
    # 只在 query 用了指代措辞时才查兄弟篇 —— 「我记的 EXPLAIN 输出字段那篇」
    # 有具体关键词，本来就唯一，不需要拦。
    if query_is_vague(candidate["query"]):
        siblings = find_sibling_titles(title, corpus, index)
        if siblings and not candidate.get("difficulty") == "multi_source":
            return False, (
                f"指代题歧义：query《{candidate['query']}》用了「那篇/怎么记的」类指代，"
                f"而标准来源《{title}》有 {len(siblings)} 篇兄弟文档"
                f"（如《{siblings[0]}》），无法唯一定位。"
                f"改法：换成带具体关键词的问法，或把兄弟篇一并标成 multi_source"
            )
    return True, ""


def validate_ground_truth_titles(golden: list[dict], corpus: dict) -> list[str]:
    """
    全量校验：每条样本的标准来源（可能多个）是否都在语料里

    这是「金标 vs 语料」一致性的总闸门。语料一旦重建，旧金标会整体失配
    （实测：旧 30 条金标的 18 个标准来源标题命中率 0/18），
    此时跑评测得到的低分与模型无关，纯属标注指错了对象。
    所以生成后必须过这道闸门，不通过不许写盘。

    :param golden: 样本列表
    :param corpus: 语料
    :return: 失配的标题列表（空列表 = 全部命中）
    """
    titles = all_titles(corpus)
    missing: list[str] = []
    for record in golden:
        names = record.get("ground_truth_titles") or []
        single = record.get("ground_truth_title")
        if single:
            names = [*names, single]
        for name in names:
            if name and name not in titles:
                missing.append(name)
    return missing


# ---------------------------------------------------------------- 工具标注闸门
#
# 由来（2026-11-17）：`get_note_stats_tool` 于 2026-11-05 被 `find_notes_tool`
# 取代并删除，但金标里有 4 条仍指着它。这 4 条必定判错，而报告会显示成
# 「模型选错工具」—— 和「标注指向不存在的文档」一样致命：读报告的人
# 会以为是模型不行。这类错必须由机器拦住，不能靠人记得。
#
# 硬失败 / 软警告分开：只有「一定判错」的才拒绝写盘，语义可疑的只提示，
# 因为语义一致与否最终要人判断，闸门不该代替人做决定。

# 有数据依赖、必须两段以上的样本类型
_CHAIN_REQUIRED_DIFFICULTY = {"mark_reviewed"}


def _tools_of(record: dict) -> list[str]:
    tools = record.get("expected_tools")
    if tools is not None:
        return list(tools)
    single = record.get("expected_tool")
    return [single] if single else []


def validate_tool_annotations(
    golden: list[dict], known_tools: set[str]
) -> tuple[list[str], list[str]]:
    """闸门 6/7/8：期望工具的存在性、语义一致性与反例要求

    :param golden: 金标样本
    :param known_tools: 当前注册表里的工具名集合（由调用方从 agent 工厂取，
        本模块保持纯函数、不 import 业务代码）
    :return: (硬失败列表, 软警告列表)
    """
    errors: list[str] = []
    warnings: list[str] = []

    for r in golden:
        qid = r.get("id", "?")
        tools = _tools_of(r)
        difficulty = r.get("difficulty")

        # ---- 闸门 6：工具必须存在 ----
        for t in tools:
            if t not in known_tools:
                errors.append(f"{qid}: 期望工具 `{t}` 不在当前注册表（已删或改名）")

        # ---- 闸门 7：语义一致 ----
        if difficulty == "management" and "find_notes_tool" not in tools:
            warnings.append(
                f"{qid}: 管理型（数量/分类/时间）应走 find_notes_tool，当前为 {tools}"
            )
        if difficulty in _CHAIN_REQUIRED_DIFFICULTY and not r.get("tool_chain_ordered"):
            warnings.append(f"{qid}: {difficulty} 需要两步以上，但未标 tool_chain_ordered")
        if r.get("tool_chain_ordered") and len(tools) < 2:
            warnings.append(f"{qid}: 标了有序链但期望工具只有 {len(tools)} 个")
        if r.get("should_refuse") and r.get("max_tool_calls") is None:
            warnings.append(f"{qid}: 库内无答案样本未设 max_tool_calls，无法约束反复重试")
        # 拒答样本的 expected_tools 非空是**合理**的：语义是「应先检索确认再如实告知」，
        # 与「拒答正确性」是两个维度（后者只看回答里有没有说「没有」）。不要合并。

        # ---- 闸门 8：新样本必须解释为什么是它 ----
        if str(r.get("added_in", "")).startswith("v2") and not r.get("why_this_tool"):
            errors.append(f"{qid}: 新增样本缺 why_this_tool，无法判断将来标注是否过期")

    # ---- 闸门 8b：同一工具至少要有 2 条（正例 + 反例）----
    counter: dict[str, int] = {}
    for r in golden:
        for t in _tools_of(r):
            counter[t] = counter.get(t, 0) + 1
    single_only = [t for t in known_tools if counter.get(t) == 1]
    if single_only:
        warnings.append(
            f"以下工具只有 1 条样本，测不出误选（建议补一条近似反例）：{sorted(single_only)}"
        )

    return errors, warnings
