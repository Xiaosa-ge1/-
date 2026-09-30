"""
笔记切块

**为什么需要**：一篇笔记整篇只产生一个向量时，那个向量是**全篇各主题的平均**。
一篇「骑行 + 收纳 + 预算 + 睡眠 + 订单履约」的杂记，对其中任何单一主题的查询
都不够近 —— 既排不进前 5，也可能被相关度阈值（`source_formatter.py:23`）滤掉。
切块之后，**每个子主题各自拥有向量**，检索命中的是「这篇笔记里最相关的那一段」。

**三条设计约束**（全部由 2026-09-30 的实测确定，见 `docs/archive/note-chunking-plan.md` §8）：

1. `keep_separator=True` 是**必需**的。关掉它会让分隔符被吞掉，
   切块后内容丢失（空白归一后拼接 ≠ 原文）。
2. **不设块数上限**。计数上限会截断内容 = 静默的数据丢失；
   块长上限（`chunk_size`）本身已经约束了块数。
3. 分隔符里**不要**加 Markdown 小标题（`"\\n## "`）。
   实测加入后块数与不加**完全一致**，零收益、纯增加复杂度。
"""

from langchain_text_splitters import RecursiveCharacterTextSplitter

# 单块目标长度。中位笔记约 450 字 → **短于 400 字的笔记仍只切 1 块，行为完全不变**，
# 只有长笔记才被拆开（实测单篇最多 8 块）。
NOTE_CHUNK_SIZE = 400

# 块间重叠。切点落在段/句边界，重叠只会让同一笔记的块之间出现重复文本，无检索收益。
NOTE_CHUNK_OVERLAP = 0

# 块长下限：低于它的块会被并入相邻块。
# 不设时会产生大量「长段落被切开后的尾巴」（实测 22 个 <100 字的碎块），
# 这类块的向量信息量低，却照样占用候选位、稀释检索质量。
NOTE_CHUNK_MIN_LENGTH = 150

# 分隔符按优先级排列：先段、再句、最后才硬切。
# 刻意不包含 Markdown 小标题 —— 见模块 docstring 第 3 条。
NOTE_CHUNK_SEPARATORS = ["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""]

# 检索时的抓取放大倍数。一篇笔记现在是**多块**，抓 20 条块可能只覆盖十几篇笔记 ——
# 若不放大，等于「分块把候选池缩小了」，检索反而可能变差。
# 放大抓取、再由调用方按 note_id 去重，才能让「去重后的笔记数」与分块前持平。
NOTE_RECALL_EXPANSION = 3


def _build_splitter() -> RecursiveCharacterTextSplitter:
    """构造切块器（每次新建，避免多线程共享实例）"""
    return RecursiveCharacterTextSplitter(
        chunk_size=NOTE_CHUNK_SIZE,
        chunk_overlap=NOTE_CHUNK_OVERLAP,
        separators=NOTE_CHUNK_SEPARATORS,
        keep_separator=True,
    )


def merge_short_chunks(
    chunks: list[str],
    min_length: int = NOTE_CHUNK_MIN_LENGTH,
) -> list[str]:
    """
    把过短的块并入相邻块（纯函数）

    过短的块多是「长段落被切开后的尾巴」：它们的向量信息量低，
    却和正常块一样占用候选位。并入相邻块即可消除这类噪声。

    首块过短时没有「前一块」可并，改并入后一块。

    :param chunks: 切块结果（顺序不变）
    :param min_length: 块长下限
    :return: 合并后的块列表
    """
    merged: list[str] = []
    for chunk in chunks:
        if merged and len(chunk) < min_length:
            merged[-1] = merged[-1] + chunk
        else:
            merged.append(chunk)

    if len(merged) > 1 and len(merged[0]) < min_length:
        merged[1] = merged[0] + merged[1]
        merged.pop(0)

    return merged


def chunk_note(content: str) -> list[str]:
    """
    把笔记正文切成若干块（纯函数）

    :param content: 笔记正文（**应已过 `sanitize_content`**）
    :return: 非空块列表；空/纯空白内容返回空列表
    """
    if not content or not content.strip():
        return []

    chunks = _build_splitter().split_text(content)
    return merge_short_chunks([chunk for chunk in chunks if chunk.strip()])
