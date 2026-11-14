"""
RAG 内容输入清洗模块。
"""
import re

# `![alt](/media/note/img/xxx.png)` → `[图片：alt]`
#
# 🔴 为什么要换掉 URL 而不是整段删掉：
# ① 路径对检索毫无信息量，`/media/note/img/2f8a...png` 只会污染向量；
# ② 但 alt 是视觉模型写的描述（"三层架构图：客户端→FastAPI→MySQL"），
#    它在语义上等价于这段内容 —— 删掉等于让图里的信息彻底搜不到。
_MD_IMAGE_RE = re.compile(r'!\[([^\]]*)\]\([^)]*\)')
_HTML_IMAGE_RE = re.compile(r'<img\b[^>]*>', re.IGNORECASE)
_HTML_ALT_RE = re.compile(r'alt\s*=\s*"([^"]*)"', re.IGNORECASE)


def _strip_markdown_image(match: re.Match) -> str:
    alt = (match.group(1) or "").strip()
    return f"[图片：{alt}]" if alt else "[图片]"


def _strip_html_image(match: re.Match) -> str:
    alt_match = _HTML_ALT_RE.search(match.group(0))
    alt = (alt_match.group(1) if alt_match else "").strip()
    return f"[图片：{alt}]" if alt else "[图片]"


def sanitize_content(content: str) -> str:
    """
    在存入向量数据库之前，对用户提供的内容进行清洗。

    该函数执行以下操作：
    1. 把图片语法（Markdown / HTML）替换成 `[图片：描述]`，丢掉文件路径
    2. 去除多余空白字符（连续换行、连续空格）

    Args:
        content: 原始用户内容

    Returns:
        清洗后的内容
    """
    if not content:
        return content

    content = _MD_IMAGE_RE.sub(_strip_markdown_image, content)
    content = _HTML_IMAGE_RE.sub(_strip_html_image, content)

    # 去除多余空白字符（换行、空格）
    content = re.sub(r'\n{3,}', '\n\n', content)
    content = re.sub(r' {2,}', ' ', content)

    return content.strip()
