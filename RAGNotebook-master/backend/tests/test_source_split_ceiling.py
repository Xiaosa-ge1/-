"""
分源距离阈值（P2 解法）的测试

**背景**：`RELEVANCE_DISTANCE_CEILING` 一直是「一把尺子量两个语域」，
实测笔记侧与知识库侧距离分布几乎不重叠 ⇒ 知识库块被系统性挤出 top5
（q_046 即因此漏召回，§10）。

本文件锁住三件事：
1. **分源确实生效** —— 知识库侧能过更宽的阈值而不笔记侧不能；
2. **只放宽不收紧** —— 笔记侧阈值不得比融合池标定值更严（收紧=把能答的题
   变成拒答，是不可逆的净损失）；
3. **可回退** —— 两个分源常量设成同值时，行为与旧的单阈值**完全等价**。
第 3 条最重要：它保证这个改动在任何时刻都能一键退回，不会把项目锁死。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.rag import source_formatter as sf


def _note(distance, title="笔记A"):
    return {
        "title": title,
        "score": distance,
        "source_type": "note",
        "note_id": "n1",
        "snippet": "s",
    }


def _kb(distance, title="KB.md"):
    return {
        "title": title,
        "score": distance,
        "source_type": "knowledge_base",
        "original_filename": title,
        "snippet": "s",
    }


@pytest.fixture
def restore_ceilings():
    """分源阈值是模块级常量，测试后必须还原，否则污染其他用例。"""
    note_old = sf.NOTE_DISTANCE_CEILING
    kb_old = sf.KB_DISTANCE_CEILING
    yield
    sf.NOTE_DISTANCE_CEILING = note_old
    sf.KB_DISTANCE_CEILING = kb_old


# ======================================================================
# 常量关系
# ======================================================================


def test_分源阈值不得收紧笔记侧():
    """
    🔴 收紧笔记侧 = 把原本能答的题变成拒答。

    拒答判定是「任一源有命中就不拒答」，所以放宽某源只会多召回；
    而收紧会直接损失召回，且这种损失表现为「模型变得爱拒答」——
    是用户体验最直接的退化，且**不会**在拒答正确率上体现为「变差」
    （负例本来就该拒答），所以特别容易漏过去。
    """
    assert sf.NOTE_DISTANCE_CEILING >= sf.RELEVANCE_DISTANCE_CEILING, (
        f"笔记侧阈值 {sf.NOTE_DISTANCE_CEILING} 严于融合池标定值 "
        f"{sf.RELEVANCE_DISTANCE_CEILING} —— 不得收紧，否则会把能答的题变成拒答"
    )


def test_知识库阈值应不严于笔记侧():
    """P2 的核心：知识库侧被系统性挤出，所以它的阈值应更宽。"""
    assert sf.KB_DISTANCE_CEILING >= sf.NOTE_DISTANCE_CEILING, (
        "知识库侧阈值不应严于笔记侧 —— 否则 P2 依然存在"
    )


def test_两阈值均不得超过_上限_避免放进噪声():
    """
    ⚠️ 阈值不能无限放宽：`filter_relevant` 是**唯一**挡住长尾噪声的机制，
    放到 2.0 就等于没有阈值，「用户问 A、来源挂着 B」的污染会回来。
    """
    assert sf.KB_DISTANCE_CEILING <= 1.5, "知识库侧阈值过宽，长尾噪声会失去过滤"
    assert sf.NOTE_DISTANCE_CEILING <= 1.5


# ======================================================================
# 分源生效
# ======================================================================


def test_merge_sources_知识库侧可用更宽阈值(restore_ceilings):
    """核心行为：同一个距离，笔记侧被滤掉、知识库侧保留。"""
    sf.NOTE_DISTANCE_CEILING = 1.0
    sf.KB_DISTANCE_CEILING = 1.3

    merged = sf.merge_sources([_note(1.1)], [_kb(1.1, "KB1.md"), _kb(1.5, "KB2.md")])

    titles = [m["title"] for m in merged]
    assert "KB1.md" in titles, "知识库侧该用更宽的阈值，1.1 应被保留"
    assert "KB2.md" not in titles, "1.5 超出任何阈值，应被滤掉"


def test_merge_sources_笔记侧不放宽(restore_ceilings):
    """笔记侧保持严阈值：1.1 不该因为知识库放宽而被放进来。"""
    sf.NOTE_DISTANCE_CEILING = 1.0
    sf.KB_DISTANCE_CEILING = 1.3

    merged = sf.merge_sources([_note(1.1)], [])
    assert merged == [], "笔记侧不该跟着知识库一起放宽"


def test_merge_sources_任一源有命中即不拒答(restore_ceilings):
    """
    拒答语义是「任一源有相关内容就答」，不是「两源都有」。
    笔记侧全滤掉但知识库侧有命中时，仍应返回结果而非空。
    """
    sf.NOTE_DISTANCE_CEILING = 1.0
    sf.KB_DISTANCE_CEILING = 1.3

    merged = sf.merge_sources([_note(1.4)], [_kb(1.05, "KB1.md")])
    assert len(merged) == 1
    assert sf.has_relevant_hit(merged) is True


def test_merge_sources_两源都无命中才拒答(restore_ceilings):
    sf.NOTE_DISTANCE_CEILING = 1.0
    sf.KB_DISTANCE_CEILING = 1.3

    merged = sf.merge_sources([_note(1.4)], [_kb(1.45, "KB1.md")])
    assert merged == []
    assert sf.has_relevant_hit(merged) is False


# ======================================================================
# 可回退性（最重要）
# ======================================================================


def test_merge_sources_两源阈值相同时等价于旧单阈值(restore_ceilings):
    """
    🔴 把两个分源常量设成同值 ⇒ 行为必须与旧的单阈值**逐条一致**。

    这是这个改动能被安全合并的前提：即使分源阈值选错了，
    把它设回一个值就能立刻恢复旧行为，不需要回滚代码。
    """
    note_items = [_note(0.5, "笔记A"), _note(1.4, "笔记B")]
    kb_items = [_kb(0.6, "KB1.md"), _kb(1.35, "KB2.md"), _kb(1.45, "KB3.md")]

    sf.NOTE_DISTANCE_CEILING = sf.KB_DISTANCE_CEILING = 1.155
    merged = sf.merge_sources(note_items, kb_items)

    # 旧行为 = 两源都过同一个阈值 RELEVANCE_DISTANCE_CEILING
    legacy_titles = {
        it["title"]
        for it in (note_items + kb_items)
        if it["score"] <= sf.RELEVANCE_DISTANCE_CEILING
    }
    assert {m["title"] for m in merged} == legacy_titles
    assert legacy_titles == {"笔记A", "KB1.md"}

    # 显式对照 filter_relevant 的旧口径
    note_expected = [it["title"] for it in sf.filter_relevant(note_items)]
    kb_expected = [it["title"] for it in sf.filter_relevant(kb_items)]
    assert note_expected == ["笔记A"]
    assert kb_expected == ["KB1.md"]  # 1.35/1.45 都超 1.155


def test_merge_sources_默认常量下单阈值入口仍可用():
    """
    `RELEVANCE_DISTANCE_CEILING` 作为**拒答**入口必须保持可用 ——
    它被 `has_relevant_hit` 用，且语义上拒答本就不分源。
    """
    assert isinstance(sf.RELEVANCE_DISTANCE_CEILING, float)
    assert sf.has_relevant_hit([_note(0.5)]) is True
    assert sf.has_relevant_hit([_note(1.4)]) is False


def test_merge_sources_空输入不崩(restore_ceilings):
    assert sf.merge_sources([], []) == []
    assert sf.merge_sources([_note(0.5)], []) != []
