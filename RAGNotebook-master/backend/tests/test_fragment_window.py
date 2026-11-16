"""碎片历史的时间窗（2026-11-16）。

只钉「往前看几天」这个换算：它错了不会报错，只会安静地少几天或多几天 ——
用户看到的症状是「我上周记的那句怎么没了」，而代码看起来完全正常。
"""

from __future__ import annotations

import unittest

from app.services.note_service import _recent_window_days


class TestRecentWindow(unittest.TestCase):
    def test_默认三十天原样返回(self):
        self.assertEqual(_recent_window_days(30), 30)

    def test_下界是一天(self):
        # 0 或负数没有意义，夹到「只看今天」，而不是让 SQL 条件变成未来时间
        self.assertEqual(_recent_window_days(0), 1)
        self.assertEqual(_recent_window_days(-5), 1)

    def test_上界是十年(self):
        self.assertEqual(_recent_window_days(10_000), 3650)

    def test_字符串数字也能转(self):
        # 查询参数从 URL 进来时是字符串，转不动就该在这里炸而不是带进 SQL
        self.assertEqual(_recent_window_days("7"), 7)


if __name__ == "__main__":
    unittest.main()
