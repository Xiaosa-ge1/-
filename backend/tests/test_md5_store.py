"""MD5Store 按文件名查 md5 的契约。

2026-11-28：查重从「只问 md5 在不在」改成「问这个名字现在对应哪个 md5」，
否则同名文件改了内容再传会新旧共存（旧块一条不删）。

⚠️ 项目没装 pytest-asyncio，异步一律用 `asyncio.run()` 包（与既有测试一致）。
"""
from __future__ import annotations

import asyncio

import pytest

from app.rag.md5_manager.md5_store import MD5Store

USER = "user-a"


@pytest.fixture()
def store(tmp_path):
    """把存储根目录指到临时目录，避免碰真实的 data/"""
    instance = MD5Store()
    instance.base_dir = str(tmp_path)
    return instance


def test_没有同名记录时返回_none(store):
    assert asyncio.run(store.get_md5_by_filename(USER, "网络层设计.md")) is None


def test_返回登记过的_md5(store):
    asyncio.run(store.save_md5_hex("aaa111", "a.md", "a.md", USER))
    assert asyncio.run(store.get_md5_by_filename(USER, "a.md")) == "aaa111"


def test_同名两条时取最新的一条(store):
    """旧记录没被删掉时必须返回后写的那条，否则重传永远判「未变化」"""
    asyncio.run(store.save_md5_hex("old111", "a.md", "a.md", USER))
    asyncio.run(store.save_md5_hex("new222", "a.md", "a.md", USER))
    assert asyncio.run(store.get_md5_by_filename(USER, "a.md")) == "new222"


def test_不同文件互不干扰(store):
    asyncio.run(store.save_md5_hex("aaa111", "a.md", "a.md", USER))
    asyncio.run(store.save_md5_hex("bbb222", "b.md", "b.md", USER))
    assert asyncio.run(store.get_md5_by_filename(USER, "a.md")) == "aaa111"
    assert asyncio.run(store.get_md5_by_filename(USER, "b.md")) == "bbb222"


def test_用户之间隔离(store):
    """同名文件被两个用户上传，各自查各自的 md5"""
    asyncio.run(store.save_md5_hex("aaa111", "a.md", "a.md", "user-a"))
    asyncio.run(store.save_md5_hex("bbb222", "a.md", "a.md", "user-b"))
    assert asyncio.run(store.get_md5_by_filename("user-a", "a.md")) == "aaa111"
    assert asyncio.run(store.get_md5_by_filename("user-b", "a.md")) == "bbb222"


def test_只有_original_filename_时也能查到(store):
    """老记录可能只写了 original_filename，按 filename 查要能兜住"""
    asyncio.run(store.save_md5_hex("aaa111", None, "a.md", USER))
    assert asyncio.run(store.get_md5_by_filename(USER, "a.md")) == "aaa111"


def test_delete_by_filename_清掉同名全部记录(store):
    """替换流程依赖它：删干净再写新的，同名只留一条"""
    asyncio.run(store.save_md5_hex("old111", "a.md", "a.md", USER))
    asyncio.run(store.save_md5_hex("new222", "a.md", "a.md", USER))

    deleted = asyncio.run(store.delete_by_filename(USER, "a.md"))

    assert deleted == "new222"
    assert asyncio.run(store.get_md5_by_filename(USER, "a.md")) is None
