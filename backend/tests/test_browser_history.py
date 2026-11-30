"""浏览历史的纯函数与地址规范化。

只测「不依赖数据库、不依赖窗口」的部分：密码学/截断/补协议这类逻辑，
出错的后果是历史里出现重复条目、或者打开一个非法地址。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from browser_window import _normalize_url  # noqa: E402

from app.services.browser_service import normalize, url_digest  # noqa: E402


def test_url_digest_is_stable_and_normalized():
    """同一地址前后空格不同，必须是同一条历史（否则会堆重复条目）"""
    assert url_digest("https://a.com/x") == url_digest("  https://a.com/x  ")
    assert url_digest("https://a.com/x") != url_digest("https://a.com/y")


def test_normalize_trims_and_truncates():
    assert normalize("  https://a.com  ") == "https://a.com"
    assert normalize("") == ""
    assert len(normalize("x" * 5000)) == 2000


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("example.com", "https://example.com"),
        ("https://example.com/a?b=1", "https://example.com/a?b=1"),
        ("http://example.com", "http://example.com"),
        ("  bing.com  ", "https://bing.com"),
        ("", ""),
    ],
)
def test_normalize_url_adds_scheme(raw, expected):
    assert _normalize_url(raw) == expected


def test_normalize_url_keeps_search_queries_intact():
    """搜索词的 URL 里可能有 & 和中文转义，不能被二次编码"""
    target = "https://cn.bing.com/search?q=%E4%B8%AD%E6%96%87&form=QBLH"
    assert _normalize_url(target) == target
