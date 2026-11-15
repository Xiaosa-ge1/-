"""笔记正文的 Markdown 清洗。

只做一件事：剥掉「整篇被一个代码块包住」的外壳。

## 为什么需要

模型有时候会把「整理后的正文」整段塞进 ``` 里再交给 `create_note_tool`。
存进库之后，标题、列表、图片语法全成了字面量（`## 一、…` 原样显示），
打开笔记看到的是深色代码块里的一堆井号 —— 用户只会觉得「排版坏了」，
但真正坏的是内容：正文不该是代码。

前端 `utils/markdown.ts` 里有同一份逻辑，负责把**已经存坏的历史笔记**
在读入编辑器时还原。两边都做，是因为只靠提示词管不住模型，而只靠前端
又会让库里的脏数据一直留着（检索命中的也是带 ``` 的那份）。

## 三条限制，避免误伤「整篇就是代码」的笔记

1. 只认 markdown / md / 空语言标记的围栏 —— ```python 一律不动
2. 必须整篇只有一个围栏，前后没有别的文字
3. 围栏内部要确实像正文（`##` 标题、列表、有序列表、表格分隔行）

第 3 条挡的是「没写语言标记的纯代码片段」：Python 的 `# 注释` 是单个井号，
不会命中 `#{2,6}`；缩进的 `- ` 也不会命中行首列表。
"""

from __future__ import annotations

import re

# 整篇只有一个围栏：开头 ``` 语言，结尾 ```
_FENCE_RE = re.compile(r"\A```[ \t]*([A-Za-z0-9_+-]*)[ \t]*\r?\n([\s\S]*?)\r?\n?```\Z")

_FENCE_LANGS = frozenset({"", "markdown", "md", "commonmark", "gfm"})

# 内部还出现围栏行（``` 开头）说明不是单一外壳
_INNER_FENCE_RE = re.compile(r"(?m)^[ \t]*```")

# 正文特征：二级以上标题、无序列表、有序列表、表格分隔行
_PROSE_SIGNAL = re.compile(
    r"(^|\n)[ \t]*(#{2,6}[ \t]|[-*+][ \t]+\S|\d+[.)][ \t]+\S|\|?[ \t]*:?-{3,}:?[ \t]*\|)"
)


def strip_outer_fence(markdown: str) -> str:
    """整篇被一个 Markdown 代码块包住时返回里面的内容，否则原样返回。"""
    text = (markdown or "").strip()
    if not text.startswith("```"):
        return markdown

    match = _FENCE_RE.match(text)
    if match is None:
        return markdown
    if match.group(1).lower() not in _FENCE_LANGS:
        return markdown

    body = match.group(2)
    # 里面还有围栏 = 不是「整篇套一个壳」，剥了会把两段并成一段
    if _INNER_FENCE_RE.search(body) is not None:
        return markdown
    if _PROSE_SIGNAL.search(body) is None:
        return markdown
    return body.lstrip("\r\n").rstrip()
