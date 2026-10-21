"""
Layer 4 粒度对齐的测试

锁住三件事：
1. **选要点时不能看回答**（否则指标必然虚高）
2. **选出的每条都要有query 里的字面依据**（挡住凭标题臆想相关性）
3. **分母裁剪与编号映射**（局部编号 ↔ 全集编号不能错位）

外加 `summary_layer4` 的新字段：`scope` 记账、`focus_miss` 不混入
`unjudged_records`、粒度错配检测的作用域。
"""

import inspect
import json

import pytest

from eval import focus_points
from eval.focus_points import (
    build_focus_prompt,
    focus_signature,
    parse_focus_result,
    resolve_focus,
    validate_focus,
)
from eval.metrics import summary_layer4


POINTS = [
    {"point": "卡壳时不要硬撑，先停下来重读一遍原文", "evidence": "..."},
    {"point": "换一种讲法讲给外行听，讲不通就说明还没懂", "evidence": "..."},
    {"point": "费曼学习法的核心是用教代学", "evidence": "..."},
]


# ---------------------------------------------------------------- 核心不变量


def test_focus_prompt_never_contains_answer():
    """
    🔴 最关键的一条：选要点的 prompt 里绝不能出现回答

    如果让裁判看着答案挑要点，它会挑答案实际答到的那几条 ——
    覆盖率立刻变成 100%，Layer 4 就彻底废了。
    """
    prompt = build_focus_prompt("讲不动的时候怎么办", POINTS)

    assert "讲不动的时候怎么办" in prompt
    for kp in POINTS:
        assert kp["point"] in prompt


def test_select_focus_signature_has_no_answer_parameter():
    """
    🔴 用**接口签名**保证「不看回答」，而不是靠调用方自觉

    意图性检查挡不住「有人日后加个参数」，签名检查能挡。
    """
    for func in (focus_points.select_focus_one, build_focus_prompt):
        params = list(inspect.signature(func).parameters)
        assert "answer" not in params, f"{func.__name__} 不该接受 answer 参数"


def test_focus_signature_changes_with_query_and_points():
    """指纹必须同时覆盖 query 与要点集 —— 改任一依赖都要让缓存失效"""
    base = focus_signature("问题A", POINTS)

    assert base != focus_signature("问题B", POINTS)
    assert base != focus_signature("问题A", POINTS[:2])
    # 只改要点顺序也要失效（裁出来的子集就不一样了）
    assert base != focus_signature("问题A", list(reversed(POINTS)))
    # 相同输入必须稳定，否则每次跑都是全量重算
    assert base == focus_signature("问题A", POINTS)


# ---------------------------------------------------------------- 解析与校验


def test_parse_focus_result_ok():
    parsed = parse_focus_result(
        '{"focus": [{"index": 2, "query_evidence": "讲不动的时候怎么办"}]}'
    )
    assert parsed == [{"index": 2, "query_evidence": "讲不动的时候怎么办"}]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "没有 JSON，只有一句话",
        '{"focus": "不是列表"}',
        "{坏JSON",
    ],
)
def test_parse_focus_result_rejects_garbage(text):
    """解析失败必须返回 None（上层判不合格），不能默认通过"""
    assert parse_focus_result(text) is None


def test_validate_focus_keeps_only_evidenced_indices():
    """只有「编号合法 + 依据能在 query 里找到」的才保留"""
    kept, dropped = validate_focus(
        [
            {"index": 1, "query_evidence": "讲不动的时候怎么办"},
            {"index": 2, "query_evidence": "原文里根本没有的一句话"},
        ],
        query="讲不动的时候怎么办",
        total=3,
    )

    assert kept == [1]
    assert len(dropped) == 1
    assert "找不到" in dropped[0]["reason"]


def test_validate_focus_drops_out_of_range_index():
    """越界编号必须丢弃 —— 要点集重提炼后编号会变，旧的 focus 不能直接用"""
    kept, dropped = validate_focus(
        [
            {"index": 99, "query_evidence": "讲不动的时候怎么办"},
            {"index": 0, "query_evidence": "讲不动的时候怎么办"},
        ],
        query="讲不动的时候怎么办",
        total=3,
    )

    assert kept == []
    assert len(dropped) == 2
    assert all("越界" in d["reason"] for d in dropped)


def test_validate_focus_requires_evidence_field():
    """没有依据就丢弃：光说「这条相关」没有任何证明力"""
    kept, dropped = validate_focus(
        [{"index": 1}, {"index": 2, "query_evidence": ""}],
        query="讲不动的时候怎么办",
        total=3,
    )

    assert kept == []
    assert all("query_evidence" in d["reason"] for d in dropped)


def test_validate_focus_dedupes_and_sorts():
    """重复选同一条只算一条，且结果要升序（编号顺序决定报告可读性）"""
    kept, _ = validate_focus(
        [
            {"index": 3, "query_evidence": "讲不动的时候怎么办"},
            {"index": 1, "query_evidence": "讲不动的时候怎么办"},
            {"index": 3, "query_evidence": "讲不动的时候怎么办"},
        ],
        query="讲不动的时候怎么办",
        total=3,
    )

    assert kept == [1, 3]


def test_validate_focus_empty_is_legal_not_failure():
    """
    🔴 空列表是**合法结论**，不是校验失败

    「提问问的内容要点集一条都没覆盖」是真实情况。
    上层要据此标记 focus_miss，而不是退回全集 —— 退回就等于把粒度错配
    又请回来了，而且没人看得见。
    """
    kept, dropped = validate_focus([], query="随便问点什么", total=3)

    assert kept == []
    assert dropped == []


def test_validate_focus_drops_only_bad_entries_not_whole_result():
    """
    逐条丢弃，不是整篇判失败

    某条要点拿不出依据只说明这一条 relevance 是编的；整篇丢弃会让
    这条样本永远进不了 Layer 4，代价太大。
    """
    kept, dropped = validate_focus(
        [
            {"index": 1, "query_evidence": "讲不动的时候怎么办"},
            {"index": 2, "query_evidence": "凭空编的一句话"},
            {"index": 3, "query_evidence": "讲不动的时候怎么办"},
        ],
        query="讲不动的时候怎么办",
        total=3,
    )

    assert kept == [1, 3]
    assert len(dropped) == 1


# ---------------------------------------------------------------- 缓存与指纹


def test_load_focus_map_unwraps_samples_key(tmp_path, monkeypatch):
    """
    🔴 回归：文件顶层是 `{total, ok, samples: {...}}`，样本在 `samples` 下

    曾经 `load_focus_map` 直接返回整个 JSON，而 `resolve_focus` 按顶层键取样本
    —— 于是永远取不到，**所有样本静默退回整篇分母**。
    症状极隐蔽：`scope_counts` 全是 `full`，裁剪一条都没生效，
    而报告里「不可解读」告警反而消失了（因为不再有混用）。
    """
    path = tmp_path / "focus_map.json"
    path.write_text(
        json.dumps(
            {
                "total": 1,
                "ok": 1,
                "samples": {"q_010": {"ok": True, "focus": [2], "signature": "x"}},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(focus_points, "FOCUS_MAP_JSON", path)

    loaded = focus_points.load_focus_map()

    # 必须直接拿到样本字典，而不是 {"total":..., "samples":...}
    assert "q_010" in loaded
    assert loaded["q_010"]["focus"] == [2]


def test_load_focus_map_returns_empty_when_file_missing(tmp_path, monkeypatch):
    missing = tmp_path / "nope.json"
    monkeypatch.setattr(focus_points, "FOCUS_MAP_JSON", missing)

    assert focus_points.load_focus_map() == {}


def test_resolve_focus_returns_none_when_signature_stale(tmp_path, monkeypatch):
    """
    🔴 指纹不匹配必须返回 None，而不是照样返回旧 focus

    金标改问法后，旧 focus 裁出来的分母对应的是**另一个问题**。
    直接复用会让数字「看起来正常但含义已经变了」。
    """
    stale = {
        "q_010": {
            "ok": True,
            "focus": [1],
            "signature": "deadbeef0000",
        }
    }
    monkeypatch.setattr(
        focus_points, "load_focus_map", lambda: {"q_010": stale["q_010"]}
    )

    assert resolve_focus("q_010", "讲不动的时候怎么办", POINTS) is None


def test_resolve_focus_returns_entry_when_signature_matches(monkeypatch):
    good = {
        "id": "q_010",
        "ok": True,
        "focus": [1, 3],
        "signature": focus_signature("讲不动的时候怎么办", POINTS),
    }
    monkeypatch.setattr(focus_points, "load_focus_map", lambda: {"q_010": good})

    entry = resolve_focus("q_010", "讲不动的时候怎么办", POINTS)
    assert entry is not None
    assert entry["focus"] == [1, 3]


def test_resolve_focus_returns_none_for_failed_entry(monkeypatch):
    """失败条目不能被当成空 focus 使用"""
    monkeypatch.setattr(
        focus_points,
        "load_focus_map",
        lambda: {"q_010": {"ok": False, "reason": "timeout", "signature": "x"}},
    )

    assert resolve_focus("q_010", "讲不动的时候怎么办", POINTS) is None


# ---------------------------------------------------------------- run_eval 裁剪


def _record(coverage):
    return {
        "id": "q_010",
        "difficulty": "medium",
        "ground_truth_title": "费曼学习法实践指南",
        "coverage": coverage,
    }


def test_scoped_points_falls_back_to_full_without_focus_map(monkeypatch):
    """
    没有粒度对齐表时用全集，但**必须显式标 scope=full**

    静默回退会让「分母是整篇还是提问子集」这件事从报告里消失。
    """
    from eval import run_eval

    monkeypatch.setattr(focus_points, "load_focus_map", lambda: {})

    scoped, meta = run_eval._scoped_points({"id": "q_010", "query": "怎么补救"}, POINTS)

    assert len(scoped) == 3
    assert meta["scope"] == "full"
    assert "整篇" in meta["note"]


def test_scoped_points_crops_to_focus_and_maps_indices(monkeypatch):
    """
    🔴 编号映射是这里最容易错的地方

    判定用的是子集，局部编号 1 可能对应全集第 2 条。映射错了，
    报告里「漏了第 2 条」就会指向错误的要点。
    """
    from eval import run_eval

    monkeypatch.setattr(
        focus_points,
        "load_focus_map",
        lambda: {
            "q_010": {
                "ok": True,
                "focus": [2, 3],
                "signature": focus_signature("怎么补救", POINTS),
            }
        },
    )

    scoped, meta = run_eval._scoped_points({"id": "q_010", "query": "怎么补救"}, POINTS)

    assert len(scoped) == 2
    assert scoped[0]["point"] == POINTS[1]["point"]
    assert meta["scope"] == "focus"
    # 局部 1 → 全集 2，局部 2 → 全集 3
    assert meta["index_map"] == {1: 2, 2: 3}


def test_scoped_points_returns_none_on_empty_focus(monkeypatch):
    """空 focus 必须返回 None（focus_miss），不能退回全集"""
    from eval import run_eval

    monkeypatch.setattr(
        focus_points,
        "load_focus_map",
        lambda: {
            "q_010": {
                "ok": True,
                "focus": [],
                "signature": focus_signature("怎么补救", POINTS),
            }
        },
    )

    scoped, meta = run_eval._scoped_points({"id": "q_010", "query": "怎么补救"}, POINTS)

    assert scoped is None
    assert meta["scope"] == "miss"


def test_scoped_points_ignores_out_of_range_focus(monkeypatch):
    """
    focus 编号越界（要点集被重新提炼）时按缺失处理

    直接用会IndexError；而「静默取交集」又会让分母悄悄变小。
    """
    from eval import run_eval

    monkeypatch.setattr(
        focus_points,
        "load_focus_map",
        lambda: {
            "q_010": {
                "ok": True,
                "focus": [7],
                "signature": focus_signature("怎么补救", POINTS),
            }
        },
    )

    scoped, meta = run_eval._scoped_points({"id": "q_010", "query": "怎么补救"}, POINTS)

    assert len(scoped) == 3
    assert meta["scope"] == "full"


# ---------------------------------------------------------------- summary_layer4


def _coverage(covered_count, total, scope="focus", focus_total=5):
    return {
        "covered": list(range(1, covered_count + 1)),
        "covered_count": covered_count,
        "missed": [],
        "total": total,
        "coverage_rate": covered_count / total if total else 0.0,
        "scope": scope,
        "focus_ids": list(range(1, total + 1)),
        "focus_total": focus_total,
    }


def test_summary_separates_focus_and_full_scope():
    """两种分母必须分开记账，不能混成一个数字"""
    # 5 条 focus 口径全覆盖（5×2/5×2），5 条 full 口径 1/5（5×1/5×5）
    records = [
        {**_record(_coverage(2, 2, "focus", 5)), "id": f"q_{i:03d}"} for i in range(1, 6)
    ] + [
        {**_record(_coverage(1, 5, "full")), "id": f"q_{i:03d}"} for i in range(6, 11)
    ]

    summary = summary_layer4(records)

    assert summary["scope_counts"] == {"focus": 5, "full": 5}
    assert summary["focus_scoped_coverage"] == 1.0
    # 主指标是混合口径：(5×2 + 5×1) / (5×2 + 5×5)
    assert summary["key_point_coverage"] == 15 / 35
    # 混用本身就是不可解读的原因
    assert summary["interpretable"] is False
    assert "混用" in summary["granularity_note"]


def test_summary_all_full_scope_is_not_interpretable():
    """
    🔴 回归：一条都没裁剪时**必须**判不可解读

    这条规则最初写反了（判成「整篇口径自洽、可解读」），结果直接
    掩盖了一次全量接线失效 —— `load_focus_map` 没解包 `samples` 键，
    裁剪一条都没生效，而告警反而消失了。

    整篇分母不是「更严但仍可解读」，它就是**有偏**：低分里混着
    「答得差」和「问的侧面没被提炼成要点」两种原因，无法区分。
    """
    records = [
        {
            "id": f"q_{i:03d}",
            "difficulty": "medium",
            "ground_truth_title": "T",
            "coverage": _coverage(3, 5, "full"),
        }
        for i in range(1, 9)
    ]

    summary = summary_layer4(records)

    assert summary["scope_counts"] == {"focus": 0, "full": 8}
    # 分布正常、也没有混用，但仍不可解读 —— 因为压根没裁剪过
    assert summary["granularity_mismatch"] is False
    assert summary["interpretable"] is False
    assert "没有任何样本完成粒度裁剪" in summary["granularity_note"]


def test_summary_is_interpretable_when_all_focus_scoped():
    """全部裁到提问粒度且分布正常 → 可解读"""
    records = [
        {
            "id": f"q_{i:03d}",
            "difficulty": "medium",
            "ground_truth_title": "T",
            "coverage": _coverage(1, 2, "focus", 5),
        }
        for i in range(1, 9)
    ]

    summary = summary_layer4(records)

    assert summary["scope_counts"]["full"] == 0
    assert summary["interpretable"] is True
    assert summary["granularity_note"] == ""


def test_summary_granularity_mismatch_only_looks_at_full_scope():
    """
    🔴 错配检测的作用域必须是 full 口径

    分母裁小后分数天然偏高，混进来会把分布整体上移、稀释真实信号。
    """
    # 全部是 focus 口径且分布很好，但另外塞 full 口径的低分样本
    records = [
        {
            "id": f"q_{i:03d}",
            "difficulty": "medium",
            "ground_truth_title": "T",
            "coverage": _coverage(1, 2, "focus", 5),
        }
        for i in range(1, 7)
    ] + [
        {
            "id": f"q_{i:03d}",
            "difficulty": "medium",
            "ground_truth_title": "T",
            "coverage": _coverage(1, 5, "full"),
        }
        for i in range(7, 10)
    ]

    summary = summary_layer4(records)

    # full 口径只有 3 条 < 5，不足以判定分布 → 不报错配
    assert summary["granularity_mismatch"] is False
    # 两种分母混用 → 不可解读
    assert summary["interpretable"] is False
    assert "混用" in summary["granularity_note"]


def test_summary_reports_focus_miss_separately_from_unjudged():
    """
    🔴 focus_miss 不能混进 unjudged_records

    「提问与要点集无交集」要回去补要点/改金标；「裁判没判出来」要查额度。
    混在一起会让分母缺口看起来像裁判故障。
    """
    records = [
        {
            "id": "q_001",
            "difficulty": "medium",
            "ground_truth_title": "T",
            "coverage": _coverage(1, 2, "focus"),
        },
        {"id": "q_002", "difficulty": "medium", "ground_truth_title": "T", "focus_miss": True},
        {"id": "q_003", "difficulty": "medium", "ground_truth_title": "T"},
    ]

    summary = summary_layer4(records)

    assert summary["focus_miss_records"] == 1
    assert summary["focus_miss_ids"] == ["q_002"]
    # q_003 才是真正的「裁判未判定」
    assert summary["unjudged_records"] == 1


def test_summary_detail_carries_scope_columns():
    """逐条明细要能看出每条的分母口径，否则表里的 2/5 无法解释"""
    records = [
        {
            "id": "q_001",
            "difficulty": "medium",
            "ground_truth_title": "T",
            "coverage": _coverage(2, 2, "focus", 5),
        }
    ]

    detail = summary_layer4(records)["detail"][0]

    assert detail["scope"] == "focus"
    assert detail["focus_total"] == 5
    assert detail["total"] == 2


# ---------------------------------------------------------------- 枚举型排除


@pytest.mark.parametrize(
    "query",
    [
        "骑行相关的记录有哪几篇",
        "《思考，快与慢》我记过哪几篇",
        "我那些拾贝笔记，都找出来",
        "线上故障复盘相关的，笔记和资料都给我",
    ],
)
def test_enumeration_questions_are_recognized(query):
    """枚举/清单型必须被识别出来 —— 它们是口径假阴性，不是模型答错"""
    from eval.metrics import is_enumeration_question

    assert is_enumeration_question({"query": query}) is True


@pytest.mark.parametrize(
    "query",
    [
        "那天用户买东西一直转圈，后来怎么查的",
        "打开时东西太多用户会乱，怎么改来着",
        "上次为准备分享，我把一个东西反复讲短才敢发，当时怎么做的",
    ],
)
def test_content_questions_not_treated_as_enumeration(query):
    """🔴 不能误伤真正的内容型问题 —— 那会把真缺陷藏起来"""
    from eval.metrics import is_enumeration_question

    assert is_enumeration_question({"query": query}) is False


def test_focus_miss_and_enumeration_do_not_double_count():
    """
    🔴 同一条样本不能既算 focus_miss 又算枚举型排除

    实测踩过：上一轮遗留的 `focus_miss` 标记没被清掉，而本轮枚举规则
    已正确拦下该样本 —— 结果它同时出现在两个列表里，两个数字都虚高
    （报告里显示「10 条无交集 + 6 条枚举型」，实际只有 4 + 6）。
    """
    record = {
        "id": "q_069",
        "difficulty": "multi_source",
        "ground_truth_title": "T",
        "query": "骑行相关的记录有哪几篇",
        "focus_miss": True,       # 上一轮残留
        "enumeration_excluded": True,  # 本轮判定阶段拦下
    }

    summary = summary_layer4(
        [
            {
                "id": "q_001",
                "difficulty": "medium",
                "ground_truth_title": "T",
                "coverage": _coverage(2, 2, "focus", 5),
            },
            record,
        ]
    )

    assert summary["excluded_enumeration"] == 1
    assert summary["focus_miss_records"] == 0
    assert summary["focus_miss_ids"] == []


def test_coverage_prompt_guards_against_literal_matching():
    """
    🔴 覆盖度裁判不能把「没照抄原句」当成 missed

    实测两次零覆盖误判都是这个形态：
    · 要点「先合上书用自己的话讲，讲不顺说明没真懂」
      答案「写不出一句自己的话就回去重读」→ 同义却判missed
    · 要点「cost 是相对成本单位，不是毫秒」
      答案「cost 和 rows 会骗人，尤其数据倾斜时」→ 同义却判 missed
    """
    from eval.judge import build_coverage_prompt

    prompt = build_coverage_prompt("怎么补救", "写不出一句自己的话就回去重读", POINTS)

    assert "照抄" in prompt or "复述" in prompt
    assert "拿不准时" in prompt


# ---------------------------------------------------------------- focus_miss 归类


def test_classify_focus_miss_detects_correct_refusal():
    """
    🔴 Agent 如实说「没记录」是**正确行为**，不能算缺陷

    实测 q_046：金标问「上次为准备分享反复讲短那件事」，而资料里根本没记过
    这个事件。Agent 答「你的资料里没有专门记录…所以我没法还原」——
    这是该表扬的行为，拿要点去卡它必然 0 分，等于惩罚诚实。
    """
    from eval.run_eval import _classify_focus_miss

    record = {
        "id": "q_046",
        "query": "上次为准备分享，我把一个东西反复讲短才敢发，当时怎么做的",
        "answer": "你的资料里没有专门记录这件事，所以我没法还原当时的完整过程。",
        "ground_truth_title": "费曼学习法实践指南",
    }

    assert _classify_focus_miss(record) == "correct_refusal"


def test_classify_focus_miss_detects_cross_document():
    """答案引用了别的篇目 → 金标指向与答案来源不符，Layer 4 判不了"""
    from eval.run_eval import _classify_focus_miss

    record = {
        "id": "q_005",
        "query": "那天用户买东西一直转圈，后来怎么查的",
        "answer": "这个现象在 9/12 那次最明确……",
        "ground_truth_title": "下单超时联合复盘笔记",
        "sources": [
            {"title": "下单超时联合复盘笔记"},
            {"title": "2024-10-08 Q3线上故障复盘：订单超时专项"},
        ],
    }

    assert _classify_focus_miss(record) == "cross_document"


def test_classify_focus_miss_falls_back_to_key_point_gap():
    """既没拒答也没跨篇 → 要点集真缺口"""
    from eval.run_eval import _classify_focus_miss

    record = {
        "id": "q_039",
        "query": "打开时东西太多用户会乱，怎么改来着",
        "answer": "人一次能处理的组块大概 4到7 个，多了就乱。",
        "ground_truth_title": "产品笔记",
        "sources": [{"title": "产品笔记"}],
    }

    assert _classify_focus_miss(record) == "key_point_gap"


def test_classify_focus_miss_checks_refusal_before_cross_document():
    """
    🔴 归类顺序：先判拒答

    q_046 那种「先说没记录、再补相近做法」的回答，sources 里也有别的篇目。
    若先判 cross_document 就会把它归错 —— 而它其实是正确拒答。
    """
    from eval.run_eval import _classify_focus_miss

    record = {
        "id": "q_046",
        "query": "当时怎么做的",
        "answer": "你的资料里没有记录这个事件。不过有几条相近的做法有据可查……",
        "ground_truth_title": "费曼学习法实践指南",
        "sources": [
            {"title": "费曼学习法实践指南"},
            {"title": "从《思考，快与慢》到青鸟内容平台"},
        ],
    }

    assert _classify_focus_miss(record) == "correct_refusal"


def test_summary_breaks_down_focus_miss_reasons():
    """focus_miss 必须按成因分类输出 —— 三种成因要修的地方不同"""
    records = [
        {
            "id": "q_001",
            "difficulty": "medium",
            "ground_truth_title": "T",
            "coverage": _coverage(2, 2, "focus", 5),
        },
        {"id": "q_046", "difficulty": "medium", "focus_miss": True,
         "focus_miss_reason": "correct_refusal"},
        {"id": "q_005", "difficulty": "medium", "focus_miss": True,
         "focus_miss_reason": "cross_document"},
        {"id": "q_039", "difficulty": "medium", "focus_miss": True,
         "focus_miss_reason": "key_point_gap"},
    ]

    summary = summary_layer4(records)

    assert summary["focus_miss_records"] == 3
    assert summary["focus_miss_reasons"] == {
        "correct_refusal": 1,
        "cross_document": 1,
        "key_point_gap": 1,
    }
    # 真正需要补要点的只有 1 条
    assert "1 条是真正的要点缺口" in summary["granularity_note"]


# ---------------------------------------------------------------- 选要点 prompt


def test_focus_prompt_warns_against_literal_matching():
    """
    🔴 必须明确要求按语义而非字面判断

    首轮 prompt 写得含糊，裁判在 q_039 上漏选了明显相关的第 2 条
    （「打开时东西太多会乱」vs「人一次能处理的组块有限，大约 4 到 7 个」）。
    根因：金标问题是口语化指代，要点是书面表述，词面重合度天然低。
    """
    prompt = build_focus_prompt("打开时东西太多用户会乱，怎么改来着", POINTS)

    assert "语义" in prompt
    assert "字面" in prompt
    # 必须给出这个真实案例，否则裁判不知道该怎么处理低重合度
    assert "组块" in prompt or "怎么改来着" in prompt


# ---------------------------------------------------------------- 枚举型排除


def test_summary_excludes_enumeration_questions():
    """
    枚举型必须从分母排除，且条数要显式输出

    与 `simple` 同等对待：正确答案是一份清单，拿要点卡必然 0 分。
    """
    records = [
        {
            "id": "q_001",
            "difficulty": "medium",
            "ground_truth_title": "T",
            "coverage": _coverage(2, 2, "focus", 5),
        },
        {
            "id": "q_069",
            "difficulty": "multi_source",
            "ground_truth_title": "T",
            "query": "骑行相关的记录有哪几篇",
            "coverage": _coverage(0, 5, "full"),
        },
    ]

    summary = summary_layer4(records)

    assert summary["excluded_enumeration"] == 1
    assert summary["excluded_enumeration_ids"] == ["q_069"]
    assert summary["scored_records"] == 1
    # 排除的样本不能混进「金标歧义」那个计数
    assert summary["excluded_ambiguous"] == 0
    assert [d["id"] for d in summary["detail"]] == ["q_001"]


def test_summary_counts_early_excluded_enumeration(monkeypatch):
    """
    🔴 枚举型在判定阶段就跳过的样本，也必须计入 `excluded_enumeration`

    `judge_coverage_record` 会在判定前跳过枚举型（省一次裁判调用），
    这些样本没有 `coverage`。汇总层若只统计 `pool` 里的，
    「枚举型排除」这个数字就会随接线方式变化 —— 报告里看不出排除了多少。
    """
    from eval import run_eval

    record = {
        "id": "q_069",
        "difficulty": "multi_source",
        "ground_truth_title": "T",
        "query": "骑行相关的记录有哪几篇",
        "answer": "找到 5 篇：……",
        "coverage": None,
    }

    async def _noop():
        return None

    monkeypatch.setattr(run_eval, "judge_coverage", _noop)
    import asyncio

    asyncio.run(run_eval.judge_coverage_record(None, record, {"T": POINTS}))

    # 判定阶段就应打上标记，且不能是 focus_miss
    assert record.get("enumeration_excluded") is True
    assert "focus_miss" not in record

    summary = summary_layer4(
        [
            {
                "id": "q_001",
                "difficulty": "medium",
                "ground_truth_title": "T",
                "coverage": _coverage(2, 2, "focus", 5),
            },
            record,
        ]
    )

    assert summary["excluded_enumeration"] == 1
    assert summary["excluded_enumeration_ids"] == ["q_069"]
    # 主动排除不能算成「裁判没判出来」
    assert summary["unjudged_records"] == 0
    assert summary["focus_miss_records"] == 0
