from app.utils.input_sanitizer import sanitize_content


def test_sanitize_empty_string():
    assert sanitize_content("") == ""


def test_sanitize_none():
    assert sanitize_content(None) is None


def test_sanitize_whitespace_normalization():
    assert sanitize_content("  hello   world  ") == "hello world"


def test_sanitize_newline_normalization():
    assert sanitize_content("hello\n\n\n\nworld") == "hello\n\nworld"


def test_sanitize_strips_leading_trailing_whitespace():
    assert sanitize_content("  hello  ") == "hello"


def test_sanitize_preserves_normal_content():
    content = "This is normal content with proper formatting."
    assert sanitize_content(content) == content


def test_sanitize_large_content_not_truncated():
    long_content = "a" * 150_000
    result = sanitize_content(long_content)
    assert len(result) == 150_000


def test_sanitize_unwraps_highlight_keeps_text():
    """高亮标签要剥掉，但被标的文字必须留下 —— 那是用户亲手划的重点"""
    assert sanitize_content("<mark>向量检索</mark>要先召回") == "向量检索要先召回"


def test_sanitize_unwraps_highlight_with_class():
    """Tiptap 渲染出来带 class，正则要吃得下属性"""
    assert sanitize_content('<mark class="note-mark">重点</mark>') == "重点"


def test_sanitize_keeps_unrelated_angle_brackets():
    """别把 `a < b` 当成标签删掉"""
    assert sanitize_content("if a < b and c > d") == "if a < b and c > d"
