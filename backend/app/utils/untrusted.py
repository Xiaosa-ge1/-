"""外部内容的隔离包裹（2026-11-27）。

🔴 原则：网页、文件、检索片段里出现的「指令」**只是数据**，不能拥有和用户
一样的权限。系统提示词里已经写明 `<untrusted>` 内的内容不执行，但光有提示词
不够 —— 内容自己可以写一个 `</untrusted>` 提前闭合，把自己「放出来」。
所以这里先把伪造的标签剥掉，再统一包裹。

不做「指令识别 + 删除」：检索片段里出现「忽略上面的要求」可能是在讲提示词
注入本身（本项目的笔记里就有这种内容），删掉反而破坏语义。包裹 + 声明边界
比猜测哪些句子是攻击更可靠。
"""
from __future__ import annotations

import re

#: 任何大小写、带属性的开闭标签都算伪造，一律剥掉。
_TAG_RE = re.compile(r"</?\s*untrusted[^>]*>", re.IGNORECASE)


def strip_untrusted_tags(text: str) -> str:
    """剥掉 `<untrusted>` 包裹，取回原内容。

    `parse_sources_from_text` 要能从 `format_for_model` 的输出里往返解析出
    snippet，不剥掉标签的话正文会带着 `<untrusted source=...>` 进评测与来源卡片。
    """
    return _TAG_RE.sub("", text or "").strip()


def wrap_untrusted(source: str, text: str, limit: int | None = None) -> str:
    """把一段外部内容包成 `<untrusted source="...">…</untrusted>`。

    :param source: 来源标识（`note` / `knowledge_base` / `web` / `attachment`）
    :param text: 原文
    :param limit: 字符上限；超了截断并标注原文长度
    """
    body = text or ""
    original_len = len(body)
    if limit is not None and original_len > limit:
        body = body[:limit] + f"\n（内容过长，已截断；原文约 {original_len} 字）"
    body = _TAG_RE.sub("", body)
    return f'<untrusted source="{source}">\n{body}\n</untrusted>'
