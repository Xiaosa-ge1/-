"""
金标质量闸门纯函数测试

这些口径一旦松动，金标会悄悄劣化——「标准来源指向不存在的文档」
「query 与原文毫无交集」，两种情况都会让评测分虚低，
而读报告的人会误判成模型不行。
"""

from eval.golden_quality import (
    MIN_OVERLAP,
    MIN_UNIQUE_BIGRAMS,
    SIMPLE_OVERLAP_FLOOR,
    build_common_bigrams,
    cjk_bigrams,
    find_distractors,
    infer_difficulty,
    normalize_title,
    overlap_ratio,
    unique_bigram_count,
    validate,
    validate_ground_truth_titles,
)

# ---------- normalize_title：比对键归一化 ----------

def test_normalize_title_strips_md_suffix():
    """
    知识库来源的标题带 .md 后缀（写入的是 original_filename），
    语料里的 ground_truth_title 没有 —— 不归一化会把 KB 样本全判未召回
    """
    assert normalize_title("HTTP 缓存机制详解：Cache-Control 与 ETag.md") == (
        "HTTP 缓存机制详解：Cache-Control 与 ETag"
    )


def test_normalize_title_keeps_plain_title_unchanged():
    """笔记来源的标题不带后缀，归一化不该改动它"""
    assert normalize_title("PostgreSQL 查询计划与 EXPLAIN 分析") == (
        "PostgreSQL 查询计划与 EXPLAIN 分析"
    )


def test_normalize_title_strips_surrounding_whitespace():
    """首尾空白会让精确比对失败，顺手清掉"""
    assert normalize_title("  某篇笔记  ") == "某篇笔记"


def test_normalize_title_handles_empty():
    """空值不能抛异常——检索返回里标题偶尔为空"""
    assert normalize_title("") == ""
    assert normalize_title(None) == ""


def test_normalize_title_does_not_strip_md_in_middle():
    """.md 只在结尾才是后缀；标题中间出现不该被切掉"""
    assert normalize_title("a.md 与 b") == "a.md 与 b"


# ---------- 词汇重合度 ----------

def test_overlap_ratio_detects_identical_text():
    """完全相同的文本重合度应为 1.0"""
    assert overlap_ratio("PostgreSQL 索引优化", "PostgreSQL 索引优化") == 1.0


def test_overlap_ratio_counts_english_terms():
    """
    曾经只保留中文，导致 "Kafka、RabbitMQ 和 RocketMQ 该怎么选"
    被误杀成病态样本——技术语料里英文术语是常态，必须计入
    """
    ratio = overlap_ratio(
        "Kafka、RabbitMQ 和 RocketMQ 该怎么选",
        "消息队列选型对比：Kafka / RabbitMQ / RocketMQ",
    )
    assert ratio >= 0.3


def test_cjk_bigrams_splits_chinese_into_bigrams():
    """中文按相邻两字切，保证「索引优化」能匹配到「索引」这类片段"""
    assert "索引" in cjk_bigrams("索引优化")


# ---------- 难度反推 ----------

def test_infer_difficulty_high_overlap_is_simple():
    """直接出现原文关键词 → simple"""
    assert infer_difficulty(SIMPLE_OVERLAP_FLOOR) == "simple"
    assert infer_difficulty(0.8) == "simple"


def test_infer_difficulty_low_overlap_is_medium():
    """同义改写、不出现原文关键词 → medium"""
    assert infer_difficulty(MIN_OVERLAP) == "medium"
    assert infer_difficulty(0.2) == "medium"


# ---------- 独有 bigram：抽样密度指标 ----------

def test_unique_bigram_count_without_common_equals_all_bigrams():
    """不传 common 时退化为「全部 bigram 数」，便于单独观察"""
    assert unique_bigram_count("索引缓存") == len(cjk_bigrams("索引缓存"))


def test_unique_bigram_count_subtracts_common_tokens():
    """传了通用词集合后，通用词要被剔除，只剩内容词"""
    body = "索引缓存一致性"
    common = cjk_bigrams("索引缓存")
    # 只剩「一致」「致性」这类不带进 common 的内容词
    assert unique_bigram_count(body, common) == len(cjk_bigrams(body) - common)
    assert unique_bigram_count(body, common) < unique_bigram_count(body)


def test_build_common_bigrams_keeps_only_frequent():
    """只在 ≥min_docs 篇里出现的词才算「通用」——一篇里出现不算"""
    docs = ["索引缓存", "索引问题", "索引优化", "索引失效", "索引重建"]
    common = build_common_bigrams(docs, min_docs=5)
    assert "索引" in common
    assert "缓存" not in common  # 只出现在 1 篇


def test_build_common_bigrams_threshold_is_inclusive():
    """恰好达到门槛的算通用（>= 而非 >）"""
    docs = ["索引缓存", "索引问题", "索引优化"]
    assert "索引" in build_common_bigrams(docs, min_docs=3)


def test_unique_bigram_count_separates_short_and_long_docs():
    """
    核心用途：把「碎句拼凑的短篇」与「有内容密度的长篇」区分开

    短篇全是通用词 → 剔掉通用词后所剩无几；长篇有大量独有内容词。
    这正是抽样过滤要的区分度。
    """
    short = "索引缓存" * 3  # 词都在通用集里
    long_body = (
        "消息队列重投导致库存超卖，我在消费端加了幂等表，"
        "用订单号做去重键，重投时先查表再扣减。"
    )
    docs = [short, long_body, "索引缓存", "索引缓存", "索引缓存"]
    common = build_common_bigrams(docs, min_docs=3)
    assert unique_bigram_count(short, common) < unique_bigram_count(long_body, common)


def test_min_unique_bigrams_is_sane():
    """下限必须高于「纯通用词文档」的实测值，否则过滤不起作用"""
    assert MIN_UNIQUE_BIGRAMS >= 50


# ---------- 闸门 ----------

def _corpus():
    return {
        "notes": [
            {"title": "数据库索引优化实践", "content": "索引能加速查询，但会拖慢写入。"},
            {"title": "读书笔记：书籍索引的用法", "content": "书末索引帮我们快速定位概念。"},
        ],
        "kb_docs": [
            {"title": "HTTP 缓存机制详解", "content": "Cache-Control 决定缓存是否可用。"},
        ],
    }


def _index():
    return {
        "notes": [
            {"title": "数据库索引优化实践", "category": "study"},
            {"title": "读书笔记：书籍索引的用法", "category": "life"},
        ],
        "kb_docs": [{"title": "HTTP 缓存机制详解"}],
    }


def test_validate_rejects_missing_ground_truth():
    """
    标准来源不在语料里必须拒绝 —— 这是最致命的一类问题：
    指标会恒为 0，而读报告的人会以为是模型不行
    """
    ok, reason = validate(
        {"query": "索引怎么优化", "ground_truth_title": "不存在的笔记"}, _corpus(), _index()
    )
    assert not ok
    assert "不在语料中" in reason


def test_validate_rejects_pathological_sample():
    """query 与原文毫无词汇交集 → 病态样本，测的是运气不是能力"""
    ok, reason = validate(
        {
            "query": "今天中午吃什么比较好呢",
            "ground_truth_title": "数据库索引优化实践",
        },
        _corpus(),
        _index(),
    )
    assert not ok
    assert "病态样本" in reason


def test_validate_accepts_healthy_sample():
    """同义但词汇有交集的样本应当通过"""
    ok, reason = validate(
        {"query": "索引会拖慢写入吗", "ground_truth_title": "数据库索引优化实践"},
        _corpus(),
        _index(),
    )
    assert ok, reason


def test_validate_skips_overlap_check_for_samples_without_ground_truth():
    """工具型 / 拒答型样本没有标准来源，不做重合度检查"""
    ok, _ = validate({"query": "今天天气怎么样", "ground_truth_title": None}, _corpus(), _index())
    assert ok


def test_validate_accepts_relaxed_floor_for_multi_source():
    """
    多来源查询天然更泛（「复盘那几篇都找出来」），
    用单来源阈值会把正常样本误杀
    """
    query = "索引相关的笔记都列出来"
    single = validate(
        {"query": query, "ground_truth_title": "数据库索引优化实践", "difficulty": "medium"},
        _corpus(),
        _index(),
    )
    multi = validate(
        {"query": query, "ground_truth_title": "数据库索引优化实践", "difficulty": "multi_source"},
        _corpus(),
        _index(),
    )
    # 放宽后不应当比单来源更严格
    assert not (single[0] is False and multi[0] is True)


def test_validate_rejects_unknown_distractor():
    """干扰项也必须真实存在于语料，否则抗干扰率的分母是假的"""
    ok, reason = validate(
        {
            "query": "索引会拖慢写入吗",
            "ground_truth_title": "数据库索引优化实践",
            "distractor_titles": ["根本不存在的干扰项"],
        },
        _corpus(),
        _index(),
    )
    assert not ok
    assert "干扰项" in reason


def test_validate_accepts_known_distractor():
    """真实存在的干扰项应当通过"""
    ok, reason = validate(
        {
            "query": "索引会拖慢写入吗",
            "ground_truth_title": "数据库索引优化实践",
            "distractor_titles": ["读书笔记：书籍索引的用法"],
        },
        _corpus(),
        _index(),
    )
    assert ok, reason


# ---------- 干扰项自动标注 ----------

def test_find_distractors_picks_cross_domain_same_keyword():
    """
    「索引」在数据库域和读书域都出现 → 跨域同词，是天然干扰项
    （这正是骨架里 CROSS_DOMAIN_TRAPS 的设计意图）
    """
    hits = find_distractors("数据库索引优化实践", _corpus(), _index())
    assert "读书笔记：书籍索引的用法" in hits


def test_find_distractors_excludes_same_category():
    """同域多篇是合理召回，不是干扰"""
    corpus = {
        "notes": [
            {"title": "索引优化 A", "content": "x"},
            {"title": "索引优化 B", "content": "y"},
        ],
        "kb_docs": [],
    }
    index = {
        "notes": [
            {"title": "索引优化 A", "category": "study"},
            {"title": "索引优化 B", "category": "study"},
        ],
        "kb_docs": [],
    }
    assert find_distractors("索引优化 A", corpus, index) == []


# ---------- 全量一致性闸门 ----------

def test_validate_ground_truth_titles_reports_missing():
    """
    这是「金标 vs 语料」的总闸门。语料重建后旧金标会整体失配
    （实测命中率 0/18），必须挡住，不许写盘
    """
    golden = [
        {"ground_truth_title": "数据库索引优化实践"},
        {"ground_truth_title": "已被删掉的旧笔记"},
    ]
    missing = validate_ground_truth_titles(golden, _corpus())
    assert missing == ["已被删掉的旧笔记"]


def test_validate_ground_truth_titles_checks_multi_source_field():
    """多来源样本的 ground_truth_titles 也要校验，不能只查单数字段"""
    golden = [{"ground_truth_titles": ["数据库索引优化实践", "也不存在的笔记"]}]
    missing = validate_ground_truth_titles(golden, _corpus())
    assert missing == ["也不存在的笔记"]


def test_validate_ground_truth_titles_passes_when_all_present():
    """全部命中时返回空列表"""
    golden = [{"ground_truth_title": "数据库索引优化实践"}, {"ground_truth_title": None}]
    assert validate_ground_truth_titles(golden, _corpus()) == []


def test_validate_ground_truth_titles_rejects_pre_normalized_titles():
    """
    金标里存的必须是语料原始标题，**不能预先带 .md**。

    实测踩过：知识库样本写 `f"{title}.md"`，结果闸门把它们全判成
    「不在语料中」而拒绝写盘——闸门是对的，标注写法是错的。
    归一化只朝一个方向走：把「来源侧」归到「基准侧」。

    这条测试锁住这个方向，防止有人为了「让闸门通过」去反向改基准。
    """
    golden = [{"ground_truth_titles": ["数据库索引优化实践.md"]}]
    assert validate_ground_truth_titles(golden, _corpus()) == ["数据库索引优化实践.md"]


def test_normalize_title_then_compare_resolves_md_mismatch():
    """
    `.md` 差异的**正确解法**是运行时归一化：
    「来源标题」归一化后应等于「金标里的原始标题」
    """
    golden_title = "数据库索引优化实践"
    returned_from_search = "数据库索引优化实践.md"
    assert normalize_title(golden_title) == normalize_title(returned_from_search)


# ---------- 第五道闸门：指代歧义（2026-10-20 新增）----------
#
# 由来：全量评测把 19 条漏召回交裁判判金标合理性 → correct/ambiguous/wrong=8/8/3，
# **58% 的漏召回是金标问题**。ambiguous那批全是「我记的那篇」类指代，
# 而金标文档在语料里有兄弟篇，谁都能答。
#
# 金标是反向出题生成的（ground truth 就是来源那篇），**天然不保证「只有它能答」**，
# 前四道闸门（来源存在/词汇重合/干扰项存在/标题全命中）一条都拦不住。

from eval.golden_quality import (  # noqa: E402
    find_sibling_titles,
    query_is_vague,
)


def _sibling_corpus():
    """语料里同主题有三篇卡片笔记，另有一篇独一份的 EXPLAIN 文档"""
    return {
        "notes": [
            {"title": "卡片笔记先记三行", "content": "x" * 300},
            {"title": "卡片笔记法（Zettelkasten）操作手册", "content": "y" * 300},
            {"title": "读《卡片笔记》那次的笔记", "content": "z" * 300},
            {"title": "PostgreSQL 查询计划踩坑记录", "content": "w" * 300},
        ],
        "kb_docs": [],
    }


def test_query_is_vague_detects_unresolvable_reference():
    assert query_is_vague("我记的卡片笔记那篇")
    assert query_is_vague("我当时怎么记的？")


def test_concrete_term_makes_query_not_vague():
    """
    「我记的 EXPLAIN 输出字段那篇」**不算**歧义 —— 有具体关键词可定位。
    实测 8 条金标正确样本里 5 条都带「我记的」，收进指代词会误杀正常样本。
    """
    assert not query_is_vague("我记的 EXPLAIN 输出字段那篇")
    assert not query_is_vague("我记的费曼学习法那篇，标准步骤是啥")


def test_query_without_pronoun_is_never_vague():
    """不含指代词 → 永远不是指代题，哪怕没有任何具体名词"""
    assert not query_is_vague("Redis 缓存与数据库一致性怎么处理")
    assert not query_is_vague("讲讲索引失效")


def test_find_sibling_titles_groups_same_topic():
    """标题共享 4 字片段 → 同主题兄弟篇"""
    corpus = _sibling_corpus()
    sib = find_sibling_titles("卡片笔记先记三行", corpus, {})
    assert "卡片笔记法（Zettelkasten）操作手册" in sib
    assert "读《卡片笔记》那次的笔记" in sib
    assert "PostgreSQL 查询计划踩坑记录" not in sib, "不同主题不该算兄弟"


def test_find_sibling_titles_ignores_date_digits():
    """
    🔴 纯数字/日期片段必须排除，否则任意两篇日期笔记都互为兄弟。
    初版没排除，`2024-09-25 支付结果页缓存与超时排查` 被判出 14 个假兄弟，
    闸门误杀率飙到 24/99。
    """
    corpus = {
        "notes": [
            {"title": "2024-09-25 支付结果页缓存与超时排查", "content": "a" * 300},
            {"title": "2024-05-06 拾贝笔记：新用户访谈", "content": "b" * 300},
            {"title": "Redis 缓存踩坑", "content": "c" * 300},
        ],
        "kb_docs": [],
    }
    sib = find_sibling_titles("2024-09-25 支付结果页缓存与超时排查", corpus, {})
    assert sib == [], f"日期笔记不应互为兄弟，实际: {sib}"


def test_validate_rejects_vague_query_with_siblings():
    """第五道闸门：指代题 + 有兄弟篇 → 拒绝，并给出可操作的改法"""
    corpus = _sibling_corpus()
    ok, why = validate(
        {
            "query": "我记的卡片笔记那篇",
            "difficulty": "simple",
            "ground_truth_title": "卡片笔记先记三行",
            "distractor_titles": [],
        },
        corpus,
        {},
    )
    assert not ok
    assert "指代题歧义" in why
    assert "卡片笔记法" in why, "报错应指出具体兄弟篇，便于修"


def test_validate_allows_vague_query_without_siblings():
    """指代措辞但独一份 → 放行（语料里没有竞争文档，指向是唯一的）"""
    corpus = _sibling_corpus()
    ok, why = validate(
        {
            "query": "我记的 PostgreSQL 那篇",
            "difficulty": "simple",
            "ground_truth_title": "PostgreSQL 查询计划踩坑记录",
            "distractor_titles": [],
        },
        corpus,
        {},
    )
    assert ok, why


def test_validate_allows_vague_query_with_concrete_keyword():
    """指代措辞 + 具体关键词 → 放行（本轮实测这类金标全部正确、召回命中）"""
    corpus = {
        "notes": [
            {"title": "PostgreSQL 查询计划踩坑记录",
             "content": "EXPLAIN 输出字段：cost、rows、actual time，BUFFERS 与 shared hit 要一起看。"},
        ],
        "kb_docs": [],
    }
    ok, why = validate(
        {
            "query": "我记的 EXPLAIN 输出字段那篇",
            "difficulty": "simple",
            "ground_truth_title": "PostgreSQL 查询计划踩坑记录",
            "distractor_titles": [],
        },
        corpus,
        {},
    )
    assert ok, why


def test_validate_allows_multi_source_vague_query():
    """
    多来源样本本身就说「都找出来」，兄弟篇正是期望答案 → 必须放行。
    否则第五道闸门会把所有 multi_source 的指代题误杀。
    """
    corpus = _sibling_corpus()
    ok, why = validate(
        {
            "query": "我那些卡片笔记的，都找出来",
            "difficulty": "multi_source",
            "ground_truth_title": "卡片笔记先记三行",
            "ground_truth_titles": ["卡片笔记先记三行", "卡片笔记法（Zettelkasten）操作手册"],
            "distractor_titles": [],
        },
        corpus,
        {},
    )
    assert ok, why
