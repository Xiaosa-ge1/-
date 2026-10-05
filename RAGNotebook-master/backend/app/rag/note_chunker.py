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
   块长上限（`NOTE_MAX_CHUNK_LEN`）本身已经约束了块数。
3. 分隔符里**不要**加 Markdown 小标题（`"\\n## "`）。
   实测加入后块数与不加**完全一致**，零收益、纯增加复杂度。

**2026-10-04 起改为「细切 150 + 语义合并」**（原设计是「按 400 字切」）：

- 400 字粒度下，一篇多主题杂记只有 1 个向量 = 多个主题的平均值 → 召不回。
- 现改为**先细切到 150**（给合并提供候选），再按**相邻块余弦 > 0.65** 粘回，
  块长上限 `NOTE_MAX_CHUNK_LEN = 400`。
- 效果：**上限 = 改造前的粒度 ⇒ 单调细化** —— 最坏与改造前等价，
  最好是把混在一起的块按主题拆开。
- 短块合并已移除（150 粒度下最长块就是 150，碎块不再产生）—— 见 `NOTE_CHUNK_MIN_LENGTH` 上方注释。
"""

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.rag.chunking import (
    build_char_splitter,
    layered_split,
    semantic_merge,
)

# 🔴 **细切粒度**：切得比最终块长更细，为 `semantic_merge` 提供「可粘的候选」。
# 实测（`text-embedding-v4` + `eval/corpus.json` 49 篇）：150 字时相邻相似度中位 0.585、
# >0.65 粘连率 18.3%，是两侧粘连率最低的粒度。详见
# `docs/decision-tracking/semantic-chunking-plan.md` §3。
NOTE_FINE_CHUNK_SIZE = 150

# 🔴 **块长上限**：语义合并的硬约束 —— 超限即停止合并。
# 取值 = 该侧改造前的 `chunk_size`（400），换取「**单调细化**」：
# 最坏情况与改造前等价，最好情况是把混在一起的块按主题拆开。
# ⚠️ **不复用旧常量名 `NOTE_CHUNK_SIZE`** —— 它被 `tests/test_note_chunking.py` 引用，
# 复用会让「块长失控」那条断言跟着新值变，测试静默失去意义。
NOTE_MAX_CHUNK_LEN = 400

# ⚠️ **原 `NOTE_CHUNK_MIN_LENGTH = 150` 已于 2026-10-04 移除**，不再做短块合并。理由：
#
#   短块下限是为「400 粒度下长段落被切出的尾巴」设的（实测 22 个 <100 字的碎块）。
#   降到 150 粒度后，**最长块就是 150**（实测：最短 5 / p25 75 / 中位 107 / 最长 150），
#   即「碎块」这个现象**不再产生** —— 每块本身就是完整的一小段。
#   若仍保留下限 150，则**所有块都会被判为过短而被并回一块**，
#   1006 字的长笔记实测退化成 1 块 992 字（等于取消分块）。
#
#   块长上限由 `NOTE_MAX_CHUNK_LEN` 兜底，碎块不会「粘穿」。
#   （`merge_short_chunks` 函数仍保留在 `app/rag/chunking.py` 内供知识库侧与不变量测试使用。）
#
# 🔴 **常��名保留、值改为 0**：`tests/test_note_chunking.py` 的 `test_no_tiny_fragments`
# 引用了它，删掉会 ImportError。语义已变为「**0 = 关闭短块合并**」，与原意（150）不同，
# 故该断言在 150 粒度下需要重新表述（见测试内注释）。
NOTE_CHUNK_MIN_LENGTH = 0

# 块间重叠。切点落在段/句边界，重叠只会让同一笔记的块之间出现重复文本，无检索收益。
NOTE_CHUNK_OVERLAP = 0

# 语义合并阈值。取值依据是**相似度分布分位**（150 字粒度下 p75 ≈ 0.652~0.665），
# 不是「哪个阈值 Recall 最高」—— 后者会把评测集变成训练集。
NOTE_SEMANTIC_MERGE_THRESHOLD = 0.65

# 分隔符按优先级排列：先段、再句、最后才硬切。
# 刻意不包含 Markdown 小标题 —— 见模块 docstring 第 3 条。
NOTE_CHUNK_SEPARATORS = ["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""]

# 检索时的抓取放大倍数。一篇笔记现在是**多块**，抓 20 条块可能只覆盖十几篇笔记 ——
# 若不放大，等于「分块把候选池缩小了」，检索反而可能变差。
# 放大抓取、再由调用方按 note_id 去重，才能让「去重后的笔记数」与分块前持平。
# ⚠️ **块数变多后这个倍数可能需要重估**（块数 ×3 而抓取量不变 → 覆盖笔记篇数下降），
# 见 `docs/decision-tracking/chunking-unify-plan.md` §7 风险 2。
NOTE_RECALL_EXPANSION = 3


def _build_splitter() -> RecursiveCharacterTextSplitter:
    """构造切块器（每次新建，避免多线程共享实例）"""
    return build_char_splitter(
        size=NOTE_FINE_CHUNK_SIZE,
        overlap=NOTE_CHUNK_OVERLAP,
        separators=NOTE_CHUNK_SEPARATORS,
        keep_separator=True,
    )


# `merge_short_chunks` 已迁至 `app/rag/chunking.py`（两侧共用）。
# 2026-10-04 迁移：**逻辑原样搬迁、无行为变化**；由 `tests/test_chunking.py` 锁定其契约。

def chunk_note(
    content: str,
    embed_fn=None,
    threshold: float = NOTE_SEMANTIC_MERGE_THRESHOLD,
    max_len: int = NOTE_MAX_CHUNK_LEN,
) -> list[str]:
    """
    把笔记正文切成若干块（纯函数）。

    流程：**细切（150 字）→ 语义合并**。
    🔴 **不做短块合并** —— 150 粒度下最长块就是 150，「长段落被切出的尾巴」不再产生
    （详见 `NOTE_CHUNK_MIN_LENGTH` 上方注释）。

    :param content: 笔记正文（**应已过 `sanitize_content`**）
    :param embed_fn: 文本 → 向量的**批量**映射，由调用方注入。
        签名须为 ``(list[str]) -> list[list[float]]``。
        🔴 本模块**不 import 任何 embedding 库** → 单测可注入假实现，离线可跑。
        ⚠️ **为 None 时跳过语义合并**（退化为纯字符细切，仍可用）。
    :param threshold: 语义合并阈值（实测分布分位，见常量注释）
    :param max_len: 合并后的块长上限，超限即停止合并
    :return: 非空块列表；空/纯空白内容返回空列表
    """
    if not content or not content.strip():
        return []

    chunks = [c for c in _build_splitter().split_text(content) if c.strip()]

    # ⚠️ 无 embed_fn 时跳过语义合并 —— 保持「纯字符细切」这条退路可用（测试即走此路径）。
    if embed_fn is None:
        return chunks

    return semantic_merge(chunks, embed_fn, threshold, max_len)


# ======================================================================
# 分层切分入口（2026-10-05 Step 1 · 配套 retrieval-architecture-plan.md §2）
#
# 🔴 **为什么与 `chunk_note` 并存、且本步不改动它**：
# `chunk_note` 就是**线上行为**（笔记侧写入向量走它）。分层切分是**新结构**，
# 在 Step 1 阶段只落地「能算、能测」，**不接管线上** ——
# 换不换由 Step 3 的三方对照实验决定。
# 若在 Step 1 就让 `chunk_note` 转调新内核，线上切分行为会立刻变化、
# `tests/test_note_chunking.py` 会红，违反「Step 1 线上零变化」的红线。
#
# **与 `semantic_merge` 的关系**：子块**不做**语义合并。
# 合并是「在单层内把相似的相邻块粘回」，而分层要解决的是「层级没定」这个问题；
# 两者是不同阶段的手段。合并是否还需要，由实验结果决定，不在此处预设。
# ======================================================================

# 🔴 **父块长度上限**（证据单元）：给 LLM / 裁判看的那一段。
# 取 400 = 改造前的粒度，也与 C 轮基线可比。
NOTE_PARENT_MAX_LEN = 400

# 子块目标长度（检索单元）。与 `NOTE_FINE_CHUNK_SIZE` 同值但**用途不同**：
# 那个是「为语义合并提供候选的细切粒度」，这个是「真正进向量库 / BM25 的检索单元」。
NOTE_CHILD_SIZE = 150

# 🔴 **子块重叠**：150 的 10~15% ≈ 15~22，取 20（与知识库侧 `chroma.yaml` 一致）。
# 为什么笔记侧原来是 0：单层切分时重叠只会让相邻块重复占候选位；
# 现在子块是**检索单元**，跨块边界的语义被切断会让两半都匹配不上 → 需要冗余。
NOTE_CHILD_OVERLAP = 20


def chunk_note_layered(content: str) -> dict:
    """把笔记正文切成**父块 + 子块**两层，并带上位置与标题路径（纯函数）。

    🔴 与 `chunk_note` 的区别（不是「升级版」，是**另一种结构**）：

    | | `chunk_note` | `chunk_note_layered` |
    |---|---|---|
    | 返回 | `list[str]` | `{"parents": [...], "children": [...]}` |
    | 位置 | ❌ 丢失 | ✅ 每块带 `start` / `end`（原文绝对偏移）|
    | 父子关系 | ❌ 无 | ✅ child 带 `parent_idx` |
    | 标题路径 | ❌ 无 | ✅ 每块带 `heading_path` |
    | 合并 | 语义合并（需 embedding）| 不做合并（🔴 零 embedding，可离线跑）|

    :param content: 笔记正文（**应已过 `sanitize_content`**）
    :return: `{"parents": [...], "children": [...]}`；空/纯空白内容两者皆空
    """
    return layered_split(
        content,
        parent_max_len=NOTE_PARENT_MAX_LEN,
        child_size=NOTE_CHILD_SIZE,
        child_overlap=NOTE_CHILD_OVERLAP,
        separators=NOTE_CHUNK_SEPARATORS,
    )
