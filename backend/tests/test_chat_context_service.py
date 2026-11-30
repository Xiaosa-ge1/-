"""对话引用块的拼装规则（2026-11-16）。

这些测试不碰数据库：真正要钉住的是**边界**，不是查询本身 ——
单份截断、合计上限、坏引用只跳过它自己、空输入不产生任何字符
（多一个换行都会让提示词缓存失效）。
"""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from app.services import chat_context_service as svc


async def _fake_resolve(db, user_id, ref):
    """按 kind 造三种长度的正文，不连库。"""
    kind = ref["kind"]
    size = int(ref.get("size", 100))
    if kind == "note":
        return "note", "一篇笔记", "正" * size
    if kind == "document":
        return "document", "一份文档.md", "文" * size
    return "file", "临时.pdf", "附" * size


def _run(coro):
    return asyncio.run(coro)


class TestClip(unittest.TestCase):
    def test_不超限时原样返回(self):
        text, truncated = svc._clip("  正文  ", 100)
        self.assertEqual(text, "正文")
        self.assertFalse(truncated)

    def test_超限时截断并标记(self):
        text, truncated = svc._clip("字" * 50, 10)
        self.assertEqual(len(text), 10)
        self.assertTrue(truncated)


class TestBuildReferenceBlock(unittest.TestCase):
    def setUp(self):
        self._patcher = patch.object(svc, "_resolve_one", _fake_resolve)
        self._patcher.start()
        self.addCleanup(self._patcher.stop)

    def test_没有引用时返回空串(self):
        # 空串而不是 None：调用方会直接 append 到提示词，None 会拼成 "None"
        self.assertEqual(_run(svc.build_reference_block(None, "u", None)), "")
        self.assertEqual(_run(svc.build_reference_block(None, "u", [])), "")

    def test_单份正常时带标题和正文(self):
        block = _run(svc.build_reference_block(None, "u", [{"kind": "note"}]))
        self.assertIn("### 笔记《一篇笔记》", block)
        self.assertIn("<attached>", block)
        self.assertIn("只对本轮有效", block)
        self.assertNotIn("未附上", block)

    def test_单份超限时截断并注明节选(self):
        with patch.object(svc, "MAX_ITEM_CHARS", 10):
            block = _run(svc.build_reference_block(None, "u", [{"kind": "note", "size": 500}]))
        self.assertIn("以上为节选", block)
        self.assertEqual(block.count("正"), 10)

    def test_合计超限时后面的不再附上并提示(self):
        with patch.object(svc, "MAX_ITEM_CHARS", 100), patch.object(svc, "MAX_TOTAL_CHARS", 150):
            block = _run(svc.build_reference_block(
                None, "u", [{"kind": "note"}, {"kind": "document"}, {"kind": "file"}]
            ))
        # 前两份 100+100 > 150 → 只进第一份，后两份被丢弃
        self.assertIn("### 笔记《一篇笔记》", block)
        self.assertNotIn("### 临时文件《临时.pdf》", block)
        self.assertIn("未附上", block)

    def test_坏引用只跳过它自己(self):
        async def half_broken(db, user_id, ref):
            if ref["kind"] == "document":
                raise LookupError("知识库文档不存在")
            return await _fake_resolve(db, user_id, ref)

        with patch.object(svc, "_resolve_one", half_broken):
            block = _run(svc.build_reference_block(None, "u", [
                {"kind": "note"},
                {"kind": "document", "name": "没有.pdf"},
            ]))
        # 好的那份仍然要读到，坏的那份要明说读不到 —— 否则模型会假装看过
        self.assertIn("### 笔记《一篇笔记》", block)
        self.assertNotIn("### 文档", block)
        self.assertIn("读不到的资料", block)
        self.assertIn("知识库文档不存在", block)

    def test_正文为空的资料算读不到(self):
        block = _run(svc.build_reference_block(None, "u", [{"kind": "note", "size": 0}]))
        self.assertNotIn("### 笔记", block)
        self.assertIn("没有可读的文字", block)

    def test_引用以_attached_标签收尾(self):
        block = _run(svc.build_reference_block(None, "u", [{"kind": "note"}]))
        self.assertTrue(block.strip().endswith("</attached>"))


if __name__ == "__main__":
    unittest.main()
