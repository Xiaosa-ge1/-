"""网页抓取与入库的纯函数测试（2026-11-27）。

不联网：只测解析、命名、SSRF 判定与截断。真实抓取留给真机验证。
"""
import pytest

from app.services.web_capture_service import (
    assert_public_url,
    extract_article,
    make_filename,
    normalize_url,
    truncate_for_model,
)


def test_normalize_url_adds_scheme_and_drops_fragment():
    assert normalize_url("example.com/a#part") == "https://example.com/a"
    assert normalize_url("http://example.com/a") == "http://example.com/a"
    with pytest.raises(ValueError):
        normalize_url("   ")
    with pytest.raises(ValueError):
        normalize_url("ftp://example.com/a")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost/",
        "http://192.168.1.1/",
        "http://10.0.0.8/",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/",
    ],
)
def test_assert_public_url_rejects_internal_targets(url):
    with pytest.raises(ValueError):
        assert_public_url(url)


def test_make_filename_is_stable_and_safe():
    one = make_filename("间隔重复: 为什么/有效?", "https://example.com/a")
    two = make_filename("间隔重复: 为什么/有效?", "https://example.com/a")
    other = make_filename("间隔重复: 为什么/有效?", "https://example.com/b")
    assert one == two
    assert one != other
    assert one.endswith(".md")
    assert not any(ch in one for ch in '\\/:*?"<>|')


def test_extract_article_drops_nav_and_keeps_structure():
    html = """
    <html><head>
      <title>备用标题</title>
      <meta property="og:title" content="真正的标题" />
    </head><body>
      <nav>首页 产品 关于</nav>
      <article>
        <h1>真正的标题</h1>
        <p>第一段，包含<a href="/x">一个链接</a>。</p>
        <ul><li>要点一</li><li>要点二</li></ul>
        <pre>print(1)</pre>
      </article>
      <script>alert(1)</script>
    </body></html>
    """
    parsed = extract_article(html, "https://example.com/post")
    assert parsed["title"] == "真正的标题"
    body = parsed["markdown"]
    assert "第一段" in body
    assert "[一个链接](https://example.com/x)" in body
    assert "- 要点一" in body
    assert "```" in body
    assert "首页 产品 关于" not in body
    assert "alert(1)" not in body


def test_extract_article_handles_table():
    html = "<article><table><tr><th>名称</th><th>值</th></tr><tr><td>A</td><td>1</td></tr></table></article>"
    body = extract_article(html, "https://example.com")["markdown"]
    assert "| 名称 | 值 |" in body
    assert "| A | 1 |" in body


def test_extract_article_empty_returns_empty_markdown():
    parsed = extract_article("<html><body><script>x</script></body></html>", "https://e.com")
    assert parsed["markdown"] == ""
    assert parsed["title"] == "网页"


def test_truncate_for_model_keeps_head_and_tail():
    short = "短文本"
    assert truncate_for_model(short) == short
    long_text = "头" * 9000 + "中" * 9000 + "尾" * 3000
    cut = truncate_for_model(long_text, limit=12000)
    assert cut.startswith("头")
    assert cut.endswith("尾")
    assert "中间省略" in cut
    assert len(cut) < len(long_text)
