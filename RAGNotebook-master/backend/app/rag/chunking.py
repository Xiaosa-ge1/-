"""
切分内核（两侧共用）

**为什么要有这个模块**：笔记侧与知识库侧各有一套切分逻辑，底层是同一个
`RecursiveCharacterTextSplitter`，但参数、壳（同步/异步、str/Document）各不同，
于是「看起来像两套东西」，改一处要记得改另一处。

本模块收敛**最内层**的三件事，两侧外壳保留：

- `build_char_splitter` —— 构造切分器（参数显式化，杜绝隐藏默认值）
- `merge_short_chunks` —— 短块合并（判据：长度）
- `semantic_merge`      —— 语义合并（判据：相邻块余弦相似度）

⚠️ **当前调用状态**（2026-10-04）：
`merge_short_chunks` **暂时无人调用** —— 笔记侧在 150 粒度下不再需要它
（最长块就是 150，短块现象不产生；保留下限 150 反而会把所有块并回一块 = 取消分块）。
函数**暂不删**：它锁定了「短块合并」这一契约，`tests/test_chunking.py` 有 6 条用例覆盖，
且知识库侧参数（D1 定为进 `chroma.yaml`）调整时可能重新需要。
⚠️ 若批次 C 完成后它仍未被接入，应连同其测试一并删除，避免留死代码。

**判据的分工**：「切多细」由 `chunk_size` 决定，「该粘的粘回来」由相似度决定，
不需要第三套逻辑。`semantic_merge` 的 `max_len` 用来防止累积合并把块粘穿。

🔴 **本模块不 import 任何 embedding 库** —— 相似度计算所需的向量由调用方
通过 `embed_fn` 注入。因此：
- 单测可传假实现，**离线可跑**（不碰真模型、不出网）
- 笔记侧（同步纯函数）与知识库侧（异步 Document 链路）都能用

对应方案：分块工具统一（已交付；方案文档 2026-10-26 移除，
行为由 `tests/test_chunking.py` / `test_text_splitter.py` 锁定）。
"""

from langchain_text_splitters import RecursiveCharacterTextSplitter


def build_char_splitter(
    size: int,
    overlap: int,
    separators: list[str],
    keep_separator: bool,
    strip_whitespace: bool = True,
) -> RecursiveCharacterTextSplitter:
    """构造字符切分器。

    每次新建实例，避免多线程共享同一个切分器对象。

    :param size: 单块目标长度
    :param overlap: 块间重叠
    :param separators: 分隔符，按优先级排列
    :param keep_separator: 是否保留分隔符。
        🔴 **笔记侧必须是 True** —— 关掉它分隔符会被吞掉，
        切块后内容丢失（空白归一后拼接 != 原文），3c 已实测。
    :param strip_whitespace: 是否剥掉每块首尾空白。
        🔴 **分层切分必须传 False** —— 它需要用「块在原文中的精确区间」还原内容，
        剥掉空白会让区间与文本对不上（`test_lossless` 系列正是为此存在）。
        默认 True = 保持既有两侧行为不变。
    :return: 切分器实例
    """
    return RecursiveCharacterTextSplitter(
        chunk_size=size,
        chunk_overlap=overlap,
        separators=separators,
        keep_separator=keep_separator,
        strip_whitespace=strip_whitespace,
    )


def merge_short_chunks(chunks: list[str], min_length: int) -> list[str]:
    """把过短的块并入相邻块（纯函数）。

    过短的块多是「长段落被切开后的尾巴」：向量信息量低，却照样占候选位。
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


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """计算余弦相似度，范围 [-1, 1]。

    🔴 **维度不等时返回 0.0，不做静默截断**。原实现用 `zip(vec1, vec2)` 累加，
    长度不同时会算出「看起来合法但完全错误」的分数 —— 换 embedding 模型后
    维度不同，必然踩到。

    :return: 相似度；维度不等 / 含零向量 / 维度为 0 时返回 0.0
    """
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0

    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = sum(a * a for a in vec_a) ** 0.5
    norm_b = sum(b * b for b in vec_b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0

    return dot / (norm_a * norm_b)


def semantic_merge(
    chunks: list[str],
    embed_fn,
    threshold: float,
    max_len: int,
) -> list[str]:
    """相邻块语义相似度超阈值则粘回，带长度上限（纯函数）。

    流程：从第一块开始，把后续块与「当前正在长的那一块」比相似度——
    超阈值就粘到当前块后面，否则把当前块定案、换下一块当新的当前块。

    🔴 **正文拼接是无分隔符的纯拼接**，所以「结果里的一��」可能被误读成
    「若干原块的拼接」。调用方若需要知道每块吃掉了原序列的几块，
    应改用 `semantic_merge_with_index`（返回索引，无歧义）。

    :param chunks: 切块结果（顺序不变）
    :param embed_fn: 文本 → 向量的映射，由调用方注入。
        签名须为 ``(list[str]) -> list[list[float]]``（批量）。
        🔴 本函数**不 import embedding 库**，因此单测可注入假实现。
    :param threshold: 粘连阈值。取值依据是**相似度分布分位**，
        不是「哪个阈值指标最高」—— 后者会把评测集变成训练集。
        实测（150 字粒度）：相似度中位 0.585~0.590、p75 ≈ 0.652~0.665。
    :param max_len: 合并后的长度上限。**超限即停止合并。**
        🔴 没有它，累积合并会把多块粘穿（这是原实现的 bug 之一）。
        取值约定为「等于该侧原 chunk_size」→ 保证最坏情况与改造前等价。
    :return: 合并后的块列表；输入为空时返回空列表
    """
    return [m["content"] for m in semantic_merge_with_index(chunks, embed_fn, threshold, max_len)]


def semantic_merge_with_index(
    chunks: list[str],
    embed_fn,
    threshold: float,
    max_len: int,
) -> list[dict]:
    """同 `semantic_merge`，但每项附带它在**原序列中吃掉的块数**。

    🔴 知识库侧必须用这个：合并后的 `Document` 需要回到原块取 metadata，
    而正文是无分隔符拼接的，**靠字符串反推吃掉几块不可靠**
    （实测「content + 下一块」恒为 content 的前缀，无法用前缀匹配判定边界）。

    :return: `[{"content": str, "consumed": int}, ...]`，顺序与合并结果一致
    """
    if not chunks:
        return []

    merged: list[dict] = [{"content": chunks[0], "consumed": 1}]
    current = chunks[0]
    consumed = 1

    for candidate in chunks[1:]:
        vec_current, vec_candidate = embed_fn([current, candidate])
        similarity = cosine_similarity(vec_current, vec_candidate)

        if similarity > threshold and len(current) + len(candidate) <= max_len:
            current = current + candidate
            consumed += 1
            merged[-1] = {"content": current, "consumed": consumed}
        else:
            merged.append({"content": candidate, "consumed": 1})
            current = candidate
            consumed = 1

    return merged


# ======================================================================
# 分层切分（2026-10-05 Step 1 落地的内核 · **设计已作废、未接入写入侧**）
#
# 🔴 **与上面三个函数的关系**：上面是**单层**内核（切多细 + 该粘的粘回），
# 已被笔记侧与知识库侧使用，**契约冻结**；以下是**新增的并列实现**，
# 产出「父块 / 子块 / 位置 / 标题路径」四样东西。
#
# **为什么必须分层**（这是整个改造的根问题，不是优化项）：
# 现状下库里只有「块」一种实体，它同时是**检索单元 + 排序依据 + 答案证据**。
# 三者想要的粒度互相矛盾（检索要细、证据要全），于是改任何一个必损另外两个
# ⇒ 历次单点实验都只能得出「无效」。
# 分层之后：父块管证据、子块管检索、元数据管回捞，**三者互不干扰**。
#
# 🔴 **本段不 import 任何 embedding 库**（与本模块其余部分一致），
# 因此全部用例可离线跑（`tests/test_layered_chunking.py`，不碰真模型）。
# ======================================================================


def _resolve_spans(segment: str, pieces: list[str], base: int) -> list[tuple[int, int]]:
    """把切分器给出的**文本块**还原成它们在 `segment` 中的**精确区间**。

    🔴 `RecursiveCharacterTextSplitter` **只返回文本、不返回位置**，
    而分层切分的全部价值都挂在位置上（可回捞、可拼父块）。
    这里用「在原片段里从上一个起点起顺序查找」还原偏移。

    :param segment: 被切分的原片段
    :param pieces: 切分器返回的文本块（顺序与原文一致）
    :param base: `segment` 在全文中的起始偏移
    :return: `[(全局起点, 全局终点), ...]`，与 `pieces` 一一对应
    :raises ValueError: 某块在片段里定位不到 —— **不静默兜底**，
        因为那意味着「返回的文本不是原文的连续子串」，属于上游契约被破坏。
    """
    spans: list[tuple[int, int]] = []
    cursor = 0
    for piece in pieces:
        found = segment.find(piece, cursor)
        if found < 0:
            raise ValueError(
                f"切分结果无法在原文中定位（长度 {len(piece)}，片段长 {len(segment)}）："
                f"{piece[:40]!r} —— 请检查切分器是否改写了文本"
            )
        spans.append((base + found, base + found + len(piece)))
        cursor = found
    return spans


def _split_range(
    content: str,
    start: int,
    end: int,
    size: int,
    separators: list[str],
    overlap: int = 0,
) -> list[tuple[int, int, str]]:
    """把 `content[start:end]` 切成不超过 `size` 的块，返回 `(全局起点, 全局终点, 文本)`。

    :param content: 全文
    :param start: 片段在全文中的起点
    :param end: 片段在全文中的终点
    :param size: 单块目标长度
    :param separators: 分隔符
    :param overlap: 块间重叠
    """
    segment = content[start:end]
    if len(segment) <= size:
        return [(start, end, segment)]

    pieces = [
        p
        for p in build_char_splitter(
            size=size,
            overlap=overlap,
            separators=separators,
            keep_separator=True,
            strip_whitespace=False,  # 🔴 必须 False，否则区间与文本对不上
        ).split_text(segment)
        if p
    ]
    if not pieces:
        return []

    spans = _resolve_spans(segment, pieces, start)
    return [(s, e, content[s:e]) for s, e in spans]


def split_parents(
    content: str,
    max_len: int,
    separators: list[str],
) -> list[dict]:
    """按 Markdown 标题边界切父块，**超长的一节再按长度兜底切开**。

    :param content: 笔记正文
    :param max_len: 单个父块的长度上限
    :param separators: 超长节内部再切时用的分隔符
    :return: `[{"idx", "text", "heading_path", "start", "end"}, ...]`
    """
    from app.rag.md_structure import iter_sections

    parents: list[dict] = []
    for section in iter_sections(content):
        for start, end, text in _split_range(
            content, section.start, section.end, max_len, separators
        ):
            parents.append(
                {
                    "idx": len(parents),
                    "text": text,
                    "heading_path": section.heading_path,
                    "start": start,
                    "end": end,
                }
            )
    return parents


def split_children(
    content: str,
    parent: dict,
    size: int,
    overlap: int,
    separators: list[str],
) -> list[dict]:
    """把一个父块细切成子块，**偏移是相对全文的绝对位置**。

    :param content: 全文（用于按偏移反查文本，保证与 `text` 严格一致）
    :param parent: `split_parents` 的某一项
    :param size: 子块目标长度
    :param overlap: 子块间重叠
    :param separators: 分隔符
    :return: `[{"idx", "parent_idx", "text", "heading_path", "start", "end"}, ...]`
    """
    pieces = _split_range(content, parent["start"], parent["end"], size, separators, overlap)
    return [
        {
            "idx": 0,  # 由 layered_split 统一编号
            "parent_idx": parent["idx"],
            "text": text,
            "heading_path": parent["heading_path"],
            "start": start,
            "end": end,
        }
        for start, end, text in pieces
    ]


def layered_split(
    content: str,
    parent_max_len: int,
    child_size: int,
    child_overlap: int,
    separators: list[str],
) -> dict:
    """分层切分：一次产出**父块（证据单元）+ 子块（检索单元）+ 位置与标题路径**。

    与 `semantic_merge` 的关系 —— **本函数不调用它**：
    合并是「在单层内把相似的相邻块粘回」，而现在要的是「先把层级定下来，
    再决定每层用多细」。两者是不同阶段的手段，不是同一层的替代方案。
    （`merge_short_chunks` / `semantic_merge` 的契约**保持不变**，
    知识库侧与笔记侧现有行为不受影响。）

    :param content: 笔记正文
    :param parent_max_len: 父块长度上限（证据单元，太大则稀释、太小则碎）
    :param child_size: 子块目标长度（检索单元）
    :param child_overlap: 子块重叠（0 表示不重叠）
    :param separators: 字符切分器用的分隔符
    :return: `{"parents": [...], "children": [...]}`
    """
    parents = split_parents(content, parent_max_len, separators)

    children: list[dict] = []
    for parent in parents:
        for child in split_children(content, parent, child_size, child_overlap, separators):
            child["idx"] = len(children)
            children.append(child)

    return {"parents": parents, "children": children}
