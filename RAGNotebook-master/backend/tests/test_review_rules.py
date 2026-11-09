"""按分类/标签/关键词的「复习默认规则」（2026-11-07 新增）。

规则只决定新建笔记的开关，已有笔记走显式补齐；这里锁的是判定本身，
因为「学习/技术默认加入」一旦漏判，用户会以为功能没做。
"""
import pytest
from pydantic import ValidationError

from app.schemas.models import NoteCreate, NoteUpdate, ReviewSettingsUpdate
from app.services.review_service import DEFAULT_REVIEW_SETTINGS, should_review_by_default

S = DEFAULT_REVIEW_SETTINGS


def test_study_and_technical_categories_default_on():
    """学习类、技术类默认加入 —— 界面上「技术」对应的值是 project"""
    assert should_review_by_default("study", [], "读书笔记", S) is True
    assert should_review_by_default("project", [], "索引失效排查", S) is True


def test_work_life_other_default_off():
    """非学习非技术类不加入：骑行记录、周记、会议流水不该被做成题目"""
    for cat in ("work", "life", "other", None, ""):
        assert should_review_by_default(cat, [], "周末100骑行记录", S) is False


def test_tag_hit_is_case_insensitive():
    settings = {**S, "enabled_categories": [], "enabled_keywords": [], "enabled_tags": ["要背"]}
    assert should_review_by_default("life", ["要背"], "随便", settings) is True
    assert should_review_by_default("life", ["要背的"], "随便", settings) is False


def test_keyword_matches_title_when_category_is_work():
    """库里 project 只有 1 篇，技术内容大多落在 work —— 没有关键词兜底会全漏"""
    assert should_review_by_default("work", [], "RAG 检索的召回率", S) is True
    assert should_review_by_default("work", [], "周末骑行装备清单", S) is False


def test_keyword_matches_tag_with_suffix():
    """标签常写成「RAG 检索」这种带修饰的，不能用相等比较"""
    assert should_review_by_default("life", ["RAG 检索笔记"], "随手记", S) is True


def test_no_rule_configured_means_off():
    """用户把所有规则清空 = 全不加入，不能回退到内置默认"""
    empty = {"enabled_categories": [], "enabled_tags": [], "enabled_keywords": []}
    assert should_review_by_default("study", ["RAG"], "RAG 架构", empty) is False


def test_builtin_defaults_are_sane():
    assert {"study", "project"} <= set(S["enabled_categories"])
    assert S["default_question_count"] == 3
    assert len(S["enabled_keywords"]) > 0


def test_question_count_is_bounded():
    """题数不能是 0 或 100：前者等于没题，后者一次调用会撑爆上下文"""
    assert NoteCreate(title="t", content="c", review_question_count=5).review_question_count == 5
    assert NoteUpdate(review_question_count=1).review_question_count == 1
    with pytest.raises(ValidationError):
        NoteCreate(title="t", content="c", review_question_count=0)
    with pytest.raises(ValidationError):
        NoteUpdate(review_question_count=50)


def test_empty_lists_are_legal_when_updating_settings():
    """空列表是「这类都不加入」的合法配置，不能被当成「没传」丢掉"""
    payload = ReviewSettingsUpdate(enabled_categories=[], enabled_tags=[], enabled_keywords=[])
    data = payload.model_dump(exclude_none=True)
    assert data["enabled_categories"] == []
    assert data["enabled_keywords"] == []
