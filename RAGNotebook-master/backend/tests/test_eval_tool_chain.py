"""L1 工具选择判定：多步链与调用预算（2026-11-17 扩展口径）

扩展的由来：原判定只有单值 `expected_tool`，只看「有没有包含那个工具」，
于是库内无答案的样本连调 6 次、耗时 86.6 秒依然判对（实测 q_075）。
同时「标记复习」这类必须先拿 note_id 的两步链，用单值根本表达不出来。

这里锁住三件事：
  ① 有序链的顺序与完整性；
  ② 调用预算上限（调对了但调太多次也算错）；
  ③ 旧单值字段的向后兼容 —— 历史报告需要能被重新解读。
"""

from eval.metrics import is_over_budget, is_tool_selection_correct, summarize_layer1


def _rec(**kw) -> dict:
    base = {
        "id": "q_x",
        "error": None,
        "tools_called": [],
        "expected_tools": [],
        "should_refuse": False,
    }
    base.update(kw)
    return base


class TestSingleStep:
    def test_包含期望工具即算对(self):
        r = _rec(expected_tools=["find_notes_tool"], tools_called=["find_notes_tool"])
        assert is_tool_selection_correct(r)

    def test_允许中间插入其他工具(self):
        r = _rec(
            expected_tools=["find_notes_tool"],
            tools_called=["what_time_is_now", "find_notes_tool", "get_document_detail_tool"],
        )
        assert is_tool_selection_correct(r)

    def test_没调期望工具算错(self):
        r = _rec(expected_tools=["find_notes_tool"], tools_called=["search_knowledge_tool"])
        assert not is_tool_selection_correct(r)

    def test_兼容旧的单值字段(self):
        """历史 golden_set 与旧报告里是 expected_tool，不能被新字段判成「无期望」"""
        r = {"id": "q1", "expected_tool": "create_note_tool", "tools_called": ["create_note_tool"]}
        assert is_tool_selection_correct(r)

    def test_旧单值字段为空等同于干扰型(self):
        r = {"id": "q1", "expected_tool": None, "tools_called": []}
        assert is_tool_selection_correct(r)


class TestChain:
    def test_有序链全部按序出现算对(self):
        r = _rec(
            expected_tools=["get_today_reviews_tool", "mark_reviewed_tool"],
            tool_chain_ordered=True,
            tools_called=["get_today_reviews_tool", "mark_reviewed_tool"],
        )
        assert is_tool_selection_correct(r)

    def test_顺序颠倒算错(self):
        """先标记再查列表说明拿不到 note_id，这条路径本身走不通"""
        r = _rec(
            expected_tools=["get_today_reviews_tool", "mark_reviewed_tool"],
            tool_chain_ordered=True,
            tools_called=["mark_reviewed_tool", "get_today_reviews_tool"],
        )
        assert not is_tool_selection_correct(r)

    def test_少一步算错(self):
        r = _rec(
            expected_tools=["find_notes_tool", "update_note_tool"],
            tool_chain_ordered=True,
            tools_called=["find_notes_tool"],
        )
        assert not is_tool_selection_correct(r)

    def test_链中间允许插入其他工具(self):
        """取全文是合理的中间步骤，不该因为它打断链就判错"""
        r = _rec(
            expected_tools=["find_notes_tool", "update_note_tool"],
            tool_chain_ordered=True,
            tools_called=["find_notes_tool", "get_document_detail_tool", "update_note_tool"],
        )
        assert is_tool_selection_correct(r)

    def test_无序时不校验顺序(self):
        r = _rec(
            expected_tools=["find_notes_tool", "search_knowledge_tool"],
            tools_called=["search_knowledge_tool", "find_notes_tool"],
        )
        assert is_tool_selection_correct(r)


class TestBudget:
    def test_超预算即使调对也算错(self):
        r = _rec(
            expected_tools=["search_knowledge_tool"],
            max_tool_calls=3,
            tools_called=["search_knowledge_tool"] * 4,
        )
        assert not is_tool_selection_correct(r)

    def test_刚好卡在上限算对(self):
        r = _rec(
            expected_tools=["search_knowledge_tool"],
            max_tool_calls=3,
            tools_called=["search_knowledge_tool"] * 3,
        )
        assert is_tool_selection_correct(r)

    def test_未设上限时不限制次数(self):
        r = _rec(expected_tools=["search_knowledge_tool"], tools_called=["search_knowledge_tool"] * 9)
        assert is_tool_selection_correct(r)

    def test_预算判定可独立调用(self):
        assert is_over_budget({"max_tool_calls": 3, "tools_called": ["a"] * 4})
        assert not is_over_budget({"max_tool_calls": 3, "tools_called": ["a"] * 3})
        assert not is_over_budget({"tools_called": ["a"] * 9})


class TestSummarize:
    def test_超预算条数单列统计(self):
        """与「选对没选对」分开记 —— 调对了但调太多次是体验问题，不是选择问题"""
        records = [
            _rec(id="q1", expected_tools=["search_knowledge_tool"], max_tool_calls=3,
                 tools_called=["search_knowledge_tool"] * 4),
            _rec(id="q2", expected_tools=["search_knowledge_tool"],
                 tools_called=["search_knowledge_tool"]),
        ]
        s = summarize_layer1(records)
        assert s["total"] == 2
        assert s["tool_selection_correct"] == 1
        assert s["over_budget_count"] == 1

    def test_干扰型调了工具算过度调用(self):
        records = [_rec(id="q1", expected_tools=[], tools_called=["search_knowledge_tool"])]
        s = summarize_layer1(records)
        assert s["over_call_count"] == 1
        assert s["tool_selection_correct"] == 0

    def test_拒答型不算过度调用(self):
        """拒答样本允许先检索确认再如实告知，这是更严谨的行为"""
        records = [
            _rec(id="q1", expected_tools=["search_knowledge_tool"], should_refuse=True,
                 max_tool_calls=3, tools_called=["search_knowledge_tool"]),
        ]
        s = summarize_layer1(records)
        assert s["over_call_count"] == 0
