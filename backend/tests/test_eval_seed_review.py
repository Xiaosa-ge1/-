"""
语料灌库：预插回顾记录的目标匹配（2026-09-29 方案项 2）

`mark_reviewed` 工具在 `ReviewRecord` 不存在时必返「回顾记录不存在」，
而 seed 默认不插 → 语料 `review_records = 0` → 该场景本就不成立。
这里锁死「按标题前缀匹配」的行为：样本 query 里的书名常带《》且语料标题带副标题，
精确匹配会漏（q_065 即如此）。
"""

from datetime import datetime

from eval.seed_corpus import (
    REVIEW_SEED_TITLE_PREFIXES,
    match_review_targets,
    review_reset_values,
)


def test_match_review_targets_hits_title_with_subtitle():
    """q_065 的 query 说《家庭收纳与断舍离实践》，语料实际标题带副标题 —— 前缀匹配必须命中"""
    notes = [
        {"title": "家庭收纳与断舍离实践：从满到空的三个月", "note_id": "n_2"},
        {"title": "读《非暴力沟通》：把指责翻译成需求", "note_id": "n_1"},
        {"title": "完全无关的笔记", "note_id": "n_9"},
    ]
    note_ids = [note_id for _, note_id in match_review_targets(notes)]
    assert "n_1" in note_ids
    assert "n_2" in note_ids
    assert "n_9" not in note_ids


def test_match_review_targets_skips_missing_prefix():
    """找不到匹配时跳过而非抛错 —— 不能因一篇笔记改标题就让整轮灌库失败"""
    assert match_review_targets([{"title": "无关笔记", "note_id": "x"}]) == []


def test_match_review_targets_tolerates_missing_fields():
    """缺 title / note_id 的脏数据不能让函数崩掉"""
    assert match_review_targets([{"title": None, "note_id": "x"}, {}]) == []


def test_review_seed_prefixes_are_meaningful():
    """种子前缀必须非空，且是刻意挑选（不是空表导致功能静默失效）"""
    assert REVIEW_SEED_TITLE_PREFIXES
    assert all(prefix.strip() for prefix in REVIEW_SEED_TITLE_PREFIXES)


def test_review_reset_values_are_state_independent():
    """重置值只依赖入参、与记录当前状态无关 —— 这是「可反复重置」的根据（P1）

    反面：若实现成 `review_count + 1` 的累加，跑两轮就漂移，
    第二轮的前提与第一轮不同，A/B 对比随即失效。
    """
    now = datetime(2026, 9, 30, 12, 0)
    assert review_reset_values(now) == review_reset_values(now)
    assert review_reset_values(now)["review_count"] == 0


def test_review_reset_values_put_record_back_to_due():
    """重置后必须处于「到期」状态，否则 get_today_reviews 仍返回空"""
    now = datetime(2026, 9, 30, 12, 0)
    values = review_reset_values(now)
    assert values["next_review_at"] < now
    assert values["last_reviewed_at"] is None
    assert values["interval_days"] >= 1
