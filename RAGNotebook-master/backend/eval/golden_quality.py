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

    三件事一起做：标准来源确实存在、query 与原文有足够词汇交集、
    干扰项确实存在。任何一条不满足都拒绝入库——
    「标注指向不存在的文档」比「标注不精确」更致命，它会让指标恒为 0，
    而读报告的人会以为是模型不行。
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
