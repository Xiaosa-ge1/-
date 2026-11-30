"""复习开关的判定逻辑（2026-11-22 复习策略改造后重写）。

新口径：**默认全不复习**，复习由用户逐篇开关；规则页只留每篇题数。
`should_review_by_default` 仍在 —— 它决定新建笔记的初始开关，
内置默认为空表 = 全 False；老用户留过非空配置的仍按配置判定，
所以判定函数本身的三层命中逻辑还要锁住。
"""
import pytest
from pydantic import ValidationError

from app.schemas.models import NoteCreate, NoteUpdate, ReviewSettingsUpdate
from app.services.review_service import DEFAULT_REVIEW_SETTINGS, should_review_by_default

S = DEFAULT_REVIEW_SETTINGS


def test_builtin_defaults_are_all_off():
    """🔴 2026-11-22 改定：内置默认全不复习，不能偷偷加回分类/关键词"""
    assert S["enabled_categories"] == []
    assert S["enabled_tags"] == []
    assert S["enabled_keywords"] == []
    assert S["default_question_count"] == 3


def test_everything_defaults_off_with_builtin_settings():
    """内置默认下，任何分类/标签/标题都不默认进复习"""
    for cat in ("study", "project", "work", "life", "other", None, ""):
        assert should_review_by_default(cat, [], "RAG 索引失效排查", S) is False


def test_category_hit_still_works_with_custom_settings():
    """老用户留过配置的，判定逻辑不能被改坏：分类命中 → 开"""
    settings = {**S, "enabled_categories": ["study"]}
    assert should_review_by_default("study", [], "读书笔记", settings) is True
    assert should_review_by_default("work", [], "读书笔记", settings) is False


def test_tag_hit_is_case_insensitive():
    settings = {**S, "enabled_tags": ["要背"]}
    assert should_review_by_default("life", ["要背"], "随便", settings) is True
    assert should_review_by_default("life", ["要背的"], "随便", settings) is False


def test_keyword_matches_title_and_tag_with_suffix():
    """关键词对标题+标签做包含匹配：标签常写成「RAG 检索」这种带修饰的"""
    settings = {**S, "enabled_keywords": ["RAG"]}
    assert should_review_by_default("work", [], "RAG 检索的召回率", settings) is True
    assert should_review_by_default("work", [], "周末骑行装备清单", settings) is False
    assert should_review_by_default("life", ["RAG 检索笔记"], "随手记", settings) is True


def test_no_rule_configured_means_off():
    """用户把所有规则清空 = 全不加入"""
    empty = {"enabled_categories": [], "enabled_tags": [], "enabled_keywords": []}
    assert should_review_by_default("study", ["RAG"], "RAG 架构", empty) is False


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
