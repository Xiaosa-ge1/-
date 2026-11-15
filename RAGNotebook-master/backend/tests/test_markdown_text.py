"""`strip_outer_fence` 的边界。

这个函数会改写用户看到的内容，宁可少剥也不能剥错 —— 所以每条限制
都配一个「不该动」的用例。
"""

from app.utils.markdown_text import strip_outer_fence


def test_整篇被_markdown_围栏包住时剥掉外壳():
    raw = "```markdown\n## 一、Agent 与性能\n\n1. 能不能再快一点\n2. 图片识别\n```"
    out = strip_outer_fence(raw)
    assert out.startswith("## 一、Agent 与性能")
    assert "```" not in out
    assert out.endswith("2. 图片识别")


def test_无语言标记但内容是正文也剥():
    raw = "```\n## 标题\n\n- 条目一\n- 条目二\n```"
    assert strip_outer_fence(raw) == "## 标题\n\n- 条目一\n- 条目二"


def test_真代码的围栏不动():
    raw = "```python\ndef f():\n    return 1\n```"
    assert strip_outer_fence(raw) == raw


def test_无标记的纯代码片段不动():
    # 没有正文特征（无二级标题、无行首列表），不该被当成笔记外壳
    raw = "```\ndef f():\n    return 1\n```"
    assert strip_outer_fence(raw) == raw


def test_围栏前后还有文字时不动():
    raw = "看这段：\n\n```markdown\n## 标题\n```"
    assert strip_outer_fence(raw) == raw


def test_只有一段行内代码时不动():
    raw = "用 `##` 表示二级标题"
    assert strip_outer_fence(raw) == raw


def test_多个围栏时不动():
    raw = "```markdown\n## 一\n```\n\n```markdown\n## 二\n```"
    assert strip_outer_fence(raw) == raw


def test_空内容不报错():
    assert strip_outer_fence("") == ""
    assert strip_outer_fence(None) is None


def test_crlf_换行也能剥():
    raw = "```markdown\r\n## 标题\r\n\r\n- 一\r\n- 二\r\n```"
    out = strip_outer_fence(raw)
    assert out.startswith("## 标题")
    assert "```" not in out
