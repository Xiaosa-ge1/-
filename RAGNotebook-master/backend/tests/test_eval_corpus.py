"""
评测语料解析与自检的测试

LLM 生成的东西格式不可控，所以「解析」和「自检」都必须是纯函数、被测试锁死，
否则一次生成格式跑偏会让整套评测静默失效。
"""

import pytest

from eval.corpus_spec import DOMAINS, build_skeleton_text
from eval.corpus_utils import (
    check_blank_zone,
    parse_generated_docs,
    parse_query_triplet,
    summarize_lengths,
)

RAW_OK = """==DOC==
title: PostgreSQL 查询计划怎么看
category: study
content:
今天把 EXPLAIN 的输出又看了一遍，主要是那个 cost 估算。
顺序扫描和索引扫描的差别在 rows 和 actual time 上。
==DOC==
title: 周末骑行路线
category: life
content:
周六骑了 40 公里，腿有点酸。装备清单要补一条内胎。
"""


def test_parse_generated_docs_splits_on_delimiter():
    """按分隔符切分，标题与正文要能正确归位"""
    docs = parse_generated_docs(RAW_OK)
    assert len(docs) == 2
    assert docs[0]["title"] == "PostgreSQL 查询计划怎么看"
    assert docs[0]["category"] == "study"
    assert "cost 估算" in docs[0]["content"]


def test_parse_generated_docs_keeps_multiline_content():
    """正文是多行的，不能被截断成一行"""
    docs = parse_generated_docs(RAW_OK)
    assert "\n" in docs[0]["content"]
    assert "顺序扫描" in docs[0]["content"]


def test_parse_generated_docs_tolerates_leading_noise():
    """模型常在开头加一句说明，不能让它污染第一篇文档"""
    raw = "好的，我来生成这批笔记：\n\n" + RAW_OK
    docs = parse_generated_docs(raw)
    assert len(docs) == 2
    assert docs[0]["title"] == "PostgreSQL 查询计划怎么看"


def test_parse_generated_docs_skips_empty_blocks():
    """尾部多余的分隔符不应产生空文档"""
    docs = parse_generated_docs(RAW_OK + "==DOC==\n")
    assert len(docs) == 2


def test_parse_generated_docs_requires_title():
    """没有标题的块视为无效，直接丢弃而不是给出空标题的脏数据"""
    raw = "==DOC==\ncategory: study\ncontent:\n没有标题的一段\n"
    assert parse_generated_docs(raw) == []


# ---------- 留白区自检：决定语料能不能用 ----------

def test_check_blank_zone_detects_forbidden_topic():
    """留白区主题一旦出现，拒答样本就废了，必须能被检出来"""
    docs = [{"title": "Kubernetes 调优笔记", "content": "讲 Pod 调度", "category": "study"}]
    assert check_blank_zone(docs) == ["Kubernetes 集群调优与 Operator 开发"]


def test_check_blank_zone_passes_clean_corpus():
    """干净语料不应误报"""
    docs = [{"title": "查询计划", "content": "EXPLAIN 的 cost", "category": "study"}]
    assert check_blank_zone(docs) == []


def test_check_blank_zone_scans_title_too():
    """标题里提到留白区同样作废，不能只扫正文"""
    docs = [{"title": "区块链共识算法整理", "content": "略", "category": "study"}]
    assert check_blank_zone(docs) != []


# ---------- 长度分布自检 ----------

def test_summarize_lengths_reports_min_max_and_buckets():
    """长度刻意不均是真实语料的关键特征，太均匀说明生成失败"""
    docs = [
        {"title": "a", "content": "短" * 50, "category": "study"},
        {"title": "b", "content": "中" * 500, "category": "study"},
        {"title": "c", "content": "长" * 2000, "category": "study"},
    ]
    result = summarize_lengths(docs)
    assert result["count"] == 3
    assert result["min"] == 50
    assert result["max"] == 2000
    assert result["fragment"] == 1
    assert result["long"] == 1


def test_summarize_lengths_empty_corpus():
    """空语料返回零值而不是抛异常，避免自检阶段把主流程带崩"""
    result = summarize_lengths([])
    assert result["count"] == 0
    assert result["min"] == 0


# ---------- 骨架渲染 ----------

def test_build_skeleton_text_contains_blank_zone_and_domains():
    """骨架文本必须同时带上主题域与留白区，缺一半生成就废"""
    text = build_skeleton_text()
    assert DOMAINS[0]["name"] in text
    assert "留白区" in text
    assert "绝对不能出现" in text


@pytest.mark.parametrize("domain", DOMAINS)
def test_every_domain_declares_category(domain):
    """每个主题域都要有 category，否则灌库时无法归类"""
    assert domain["category"]


# ---------- 反向出题：从文档生成三个难度的问题 ----------

TRIPLET_OK = """简单: 我记的 EXPLAIN 那篇在哪
中等: 数据库查询为什么会变慢
困难: 上次那个订单接口突然卡住，我当时是怎么定位的
"""


def test_parse_query_triplet_splits_three_difficulties():
    """反向出题必须拿到三个难度，缺一个该文档就作废"""
    result = parse_query_triplet(TRIPLET_OK)
    assert result["simple"] == "我记的 EXPLAIN 那篇在哪"
    assert result["medium"] == "数据库查询为什么会变慢"
    assert result["hard"] == "上次那个订单接口突然卡住，我当时是怎么定位的"


def test_parse_query_triplet_tolerates_bold_and_spacing():
    """模型常加粗或改空格，格式微差不应导致整批作废"""
    raw = "**简单**：  查询计划怎么看\n**中等**: 为啥查询慢\n**困难**：上次卡住那事"
    result = parse_query_triplet(raw)
    assert result["simple"] == "查询计划怎么看"
    assert result["medium"] == "为啥查询慢"


def test_parse_query_triplet_missing_difficulty_returns_none():
    """缺难度时返回 None，让调用方丢弃该文档而不是猜"""
    result = parse_query_triplet("简单: 只有一条")
    assert result is None


def test_parse_query_triplet_rejects_overlong_query():
    """超过 30 字的问题不像真人说话，说明生成跑偏了"""
    raw = "简单: " + "很长的问题" * 12 + "\n中等: 正常问题\n困难: 另一个问题"
    assert parse_query_triplet(raw) is None
