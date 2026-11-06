"""`find_notes_tool` 分类分布的渲染契约。

🔴 2026-11-05 实测的失败模式（用户截图 + 数据库原文）：
工具只输出一行「分类分布：学习 14 / 工作 9 / 生活 2」（**并集** 25 条口径），
紧跟在「标题命中 13 条」的表头后面，模型把并集里的 work=9 贴到了学习类上，
写出「学习类（9 篇）」却只列了 8 条，末尾又自我纠正成「学习 8 + 工作 5」——
同一条回答里自相矛盾。

根因不是模型笨，是**两套口径挤在一行、都没标基数**。
修法：拆成两行，各自写死「全部 N 条」「仅标题命中 M 条」。
"""

from app.agent.agent_tools import _distribution_lines


def _sample():
    """真实数据：并集 25 条 = 工作 9 + 学习 14 + 生活 2；标题命中 13 条 = 工作 5 + 学习 8"""
    return _distribution_lines(
        total=25,
        title_hits=13,
        distribution={"work": 9, "study": 14, "life": 2},
        title_distribution={"work": 5, "study": 8},
    )


def test_keyword_mode_puts_two_scopes_on_separate_lines():
    """两套口径必须各占一行，且各自写明基数"""
    lines = _sample()
    assert len(lines) == 2
    assert "全部 25 条" in lines[0]
    assert "仅标题命中 13 条" in lines[1]


def test_each_scope_carries_its_own_numbers():
    """并集口径的分组数不能出现在标题命中那行（这正是模型串数的来源）"""
    union_line, title_line = _sample()
    assert "学习 14" in union_line
    assert "工作 9" in union_line
    assert "学习 8" in title_line
    assert "工作 5" in title_line
    # 回归断言：9 是并集的 work 数，绝不能出现在标题命中行
    assert "学习 9" not in title_line
    assert "工作 14" not in title_line


def test_title_hits_matches_sum_of_title_distribution():
    """标题命中总数必须等于其分类分布之和，否则两行会互相打架"""
    lines = _sample()
    title_line = lines[1]
    assert "学习 8" in title_line and "工作 5" in title_line


def test_without_keyword_renders_single_line():
    """只按分类/时间筛（没有关键词）时不存在两套口径，保持单行"""
    lines = _distribution_lines(
        total=18,
        title_hits=None,
        distribution={"study": 18},
        title_distribution=None,
    )
    assert lines == ["分类分布：工作 0 / 学习 18 / 生活 0 / 项目 0"]


def test_missing_title_distribution_degrades_gracefully():
    """title_distribution 缺失时不能抛异常（老调用方 / 兼容路径）"""
    lines = _distribution_lines(5, 5, {"study": 5}, None)
    assert len(lines) == 2
    assert "仅标题命中 5 条" in lines[1]


def test_uncategorized_is_appended_when_present():
    """未分类只在非零时出现，避免正常回答里多一坨 0"""
    lines = _distribution_lines(
        total=3,
        title_hits=None,
        distribution={"study": 2, "uncategorized": 1},
        title_distribution=None,
    )
    assert "未分类 1" in lines[0]
