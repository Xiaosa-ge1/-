"""
锁定 `group_sources_by_index` 与裁判 prompt 的编号映射

**为什么要有这个测试**（2026-10-28 逐条核对 29 条 unsupported 得出）：
`format_for_model()` 每轮工具调用都从 `[1]` 编号，Agent 多轮改写检索时
`extract_sources_from_messages()` 累积出的 sources 里 `index` 会重复
（实测 q_047：`[1,2,3,4,5,2,3,4,6,7,7,10]`）。

裁判原先按**数组位置** `enumerate(sources, 1)` 重编号，与模型当时看到的编号错位，
系统性把正确的引用判成 unsupported。

本测试守两件事：
1. 编号重复时按 `index` 合并候选，且提示「任一候选支撑即算支持」
2. **编号唯一时输出与旧版逐字节一致** —— 多数样本走这条路，不能被这次的改动静默影响
"""

from eval.judge import build_judge_prompt, group_sources_by_index


def _src(index, title, snippet, source_type="note"):
    return {
        "index": index,
        "source_id": f"note:{title}",
        "source_type": source_type,
        "title": title,
        "snippet": snippet,
    }


# --------------------------------------------------------------- 分组

def test_unique_index_groups_are_identity():
    """编号连续唯一时，分组就是原样按位置 —— 与旧口径完全一致"""
    sources = [_src(i, f"标题{i}", f"正文{i}") for i in range(1, 6)]
    groups = group_sources_by_index(sources)

    assert [k for k, _ in groups] == [1, 2, 3, 4, 5]
    assert all(len(items) == 1 for _, items in groups)


def test_duplicate_index_merges_candidates():
    """重复编号合并成一条，候选按出现顺序保留"""
    sources = [
        _src(1, "A", "a"),
        _src(2, "B", "b"),
        _src(1, "C", "c"),
        _src(3, "D", "d"),
    ]
    groups = group_sources_by_index(sources)

    assert [k for k, _ in groups] == [1, 2, 3]
    first = dict(groups)[1]
    assert [item["title"] for item in first] == ["A", "C"]


def test_missing_or_invalid_index_falls_back_to_position():
    """index 缺失 / 非法（0、负数、字符串）时退回数组位置，不抛异常"""
    sources = [
        {"title": "无 index", "snippet": "x"},
        {"index": 0, "title": "零", "snippet": "y"},
        {"index": -3, "title": "负数", "snippet": "z"},
        {"index": "4", "title": "字符串", "snippet": "w"},
    ]
    groups = group_sources_by_index(sources)

    assert [k for k, _ in groups] == [1, 2, 3, 4]


# --------------------------------------------------------------- prompt

def test_prompt_unchanged_when_index_unique():
    """编号唯一时 prompt 与旧版格式一致（不含候选标记、不含多候选规则）"""
    sources = [_src(1, "甲", "内容甲"), _src(2, "乙", "内容乙")]
    prompt = build_judge_prompt("问", "答[1]", sources, [1])

    assert "[1] (note) 甲\n内容甲" in prompt
    assert "[2] (note) 乙\n内容乙" in prompt
    assert "候选" not in prompt
    assert "任意一条候选" not in prompt


def test_prompt_byte_identical_to_legacy_when_index_unique():
    """
    编号唯一时，整份 prompt 与改动前**逐字节相同**

    🔴 为什么用硬编码期望值而不是「调用旧函数对比」：
    旧实现已经删了，写个"参照实现"等于把 bug 抄两遍。硬编码才能抓出
    任何格式漂移（包括分隔符从 `\\n` 变成 `\\n\\n` 这种容易被忽略的改动 ——
    第一次改这版时就踩了：`"\\n\\n".join` 会让**所有**样本的输入都变）。
    """
    sources = [
        {"index": 1, "source_type": "note", "title": "甲", "snippet": "内容甲"},
        {"index": 2, "source_type": "note", "title": "乙", "snippet": "内容乙"},
    ]
    expected = """你是严格的引用审核员。下面是一段回答，以及它引用的资料。
回答里出现的引用编号只有：[1]
请只针对这些编号逐条判断：标注 [n] 的结论，是否真的能从第 n 条资料里找到依据？

判定标准：
- 资料里明确写了 → 算 supported
- 资料只沾边、但结论明显超出资料范围 → 算 unsupported（这是过度引用）
- 资料里完全没有这个意思 → 算 unsupported

【用户问题】
问

【回答】
答[1]

【资料】
[1] (note) 甲
内容甲
[2] (note) 乙
内容乙

请只输出 JSON，不要任何其他文字：
{"supported": [被正确支撑的编号], "unsupported": [编号合法但资料不支撑的编号]}"""
    assert build_judge_prompt("问", "答[1]", sources, [1]) == expected


def test_prompt_lists_all_candidates_and_adds_rule():
    """编号重复时列出全部候选，并追加「任一候选支撑即算支持」的规则"""
    sources = [
        _src(1, "甲", "内容甲"),
        _src(1, "乙", "内容乙"),
    ]
    prompt = build_judge_prompt("问", "答[1]", sources, [1])

    assert "[1]（该编号下有 2 条候选资料）" in prompt
    assert "<候选 1> (note) 甲" in prompt
    assert "<候选 2> (note) 乙" in prompt
    assert "任意一条候选" in prompt


def test_prompt_only_lists_judgeable_targets():
    """裁判只被允许对 judgeable 表态，没被引用的编号不进 targets"""
    sources = [_src(1, "甲", "内容甲"), _src(2, "乙", "内容乙")]
    prompt = build_judge_prompt("问", "答[2]", sources, [2])

    assert "回答里出现的引用编号只有：[2]" in prompt
