"""应答意图匹配的纯函数自测（不碰网络、音频、麦克风）。

跑法：backend/.venv/Scripts/python.exe -m unittest voice.tests.test_ack -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from voice.ack import ACK_TEXTS, PRESENCE_KEY, ack_text, match_intent  # noqa: E402


class MatchIntentTests(unittest.TestCase):
    def test_note_search_wins_over_plan(self):
        """「找一下关于计划的笔记」是找笔记，不是看计划。"""
        self.assertEqual(match_intent("帮我找一下关于计划的笔记"), "search_note")

    def test_verb_plus_note(self):
        self.assertEqual(match_intent("搜一下上周的笔记"), "search_note")
        self.assertEqual(match_intent("笔记里翻翻那个方案"), "search_note")

    def test_create_note_wins_over_today(self):
        """「记一下明天的安排」是记录，不是查今天。"""
        self.assertEqual(match_intent("记一下明天的安排"), "create_note")

    def test_fragment_before_create(self):
        self.assertEqual(match_intent("记个想法"), "fragment")
        self.assertEqual(match_intent("刚有个念头"), "fragment")

    def test_plan(self):
        self.assertEqual(match_intent("看看今天的计划"), "plan")
        self.assertEqual(match_intent("这周还有什么待办"), "plan")

    def test_review(self):
        self.assertEqual(match_intent("帮我复习一下"), "review")
        self.assertEqual(match_intent("今天要背单词"), "review")

    def test_today(self):
        self.assertEqual(match_intent("今天都干了什么"), "today")
        self.assertEqual(match_intent("看看今天的足迹"), "today")

    def test_knowledge(self):
        self.assertEqual(match_intent("知识库里有哪些资料"), "knowledge")

    def test_generic_fallback(self):
        self.assertEqual(match_intent("你觉得这个方案怎么样"), "generic")
        self.assertEqual(match_intent(""), "generic")
        self.assertEqual(match_intent("！？。"), "generic")

    def test_every_intent_has_a_phrase(self):
        for intent in ("search_note", "create_note", "fragment", "plan", "review", "today", "knowledge", "generic"):
            self.assertIn(intent, ACK_TEXTS)
            self.assertTrue(ack_text(intent))

    def test_unknown_intent_falls_back(self):
        self.assertEqual(ack_text("nope"), ACK_TEXTS["generic"])

    def test_phrases_are_short_enough(self):
        """应答必须短：超过 10 个字会把首句回答往后推。"""
        for key, text in ACK_TEXTS.items():
            self.assertLessEqual(len(text), 10, f"{key} 的应答太长：{text}")
        self.assertEqual(ACK_TEXTS[PRESENCE_KEY], "在")


if __name__ == "__main__":
    unittest.main()
