"""
溯源来源格式化模块

将检索到的文档转换为「结构化来源条目」，供 Agent 工具返回、SSE 推送与前端渲染共用。

设计要点：
1. source_id 必须稳定 —— 只用 doc_id 构造，不用内容 hash，
   笔记内容修订后重切 chunk 也不会失效。
2. 笔记与知识库的 ID 空间可能冲突，必须带类型前缀区分。
3. 笔记的 source_id 只到 note 粒度（二级检索取整篇），知识库到块粒度，因此两者取 ID 的方式不同。
"""

import hashlib
import re

SNIPPET_MAX_LENGTH = 200

NOTE_PREFIX = "note"
KB_PREFIX = "kb"

# 距离上限：超过它就算「不相关」。
#
# 🔴 本值已于 **2026-10-21 重新标定**（脚本 `eval/calibrate_threshold.py`，
#    报告 `eval/calibration_report.json`），因项 3a「标题进 embedding」使块向量整体上移。
#    实测 60 条正例（标准来源那一块的距离）+ 8 条负例（最小距离）：
#       正例 0.269 ~ 1.130（中位 0.728）
#       负例 1.068 ~ 1.282（中位 1.189）
#
# **结论：1.1 → 1.155。** 依据（3a 开启后）：
#   ① 正例分布整体上移约 +0.05（中位 0.680 → 0.728，p75 0.883 → 0.935），
#      **沿用 1.1 会开始漏判正例**（实测 2/60 漏判，基线是 0）；
#   ② 平坦区为 **1.135~ 1.175**（该区间内正例漏判 0、负例误放 2，
#      与基线 1.1 的代价完全相同）→ 取中点 1.155；
#   ③ **不是**为了「让指标好看」而调 —— 调它是因为阈值标定对象（块向量）已经变了，
#      不重标则 Layer 1 的变化无法归因于检索能力。
#
# ⚠️ **历史标定链（勿删，用于追溯）**：
#   - 2026-09-25（400 粒度）：正例 0.35~1.00 / 负例 1.18~1.32，完全分离；
#   - 2026-10-04（细切 150 + 语义合并）：正例 0.310~1.075 / 负例 1.009~1.421，
#     重叠 0.066，两组不再分离，但 1.05~1.15 取值结果相同 → 维持 1.1；
#   - 2026-10-21（+ 标题进 embedding）：见上，**1.1 失效 → 1.155**。
#
# ⚠️ **两组重叠的正例**都是**短泛词**（q_015/q_020/q_038 一类），
#   不是切分损坏；**压到 1.068 的负例**是 q_076/q_080「微前端架构 Module Federation」——
#   语料里确实没这个主题，但语义上离「前端缓存」很近，属**语料设计的留白区偏软**。
#   真正的解法是让留白区主题与语料语义距离更远（改语料），不是调阈值。
#
# ⚠️ **重跑标定的命令**（改切分 / 改embedding 内容 / 换embedding 模型后必做）：
#     NOTE_EMBED_TITLE=true KMP_DUPLICATE_LIB_OK=TRUE ./.venv/Scripts/python.exe -u \
#       -m eval.calibrate_threshold --dump
#     约 26 分钟（跑真实 Agent 拿改写后的 query；不跑裁判、不算指标）。
#     ⚠️ 必须与灌库时的开关一致 —— 标定要读**当前库里真实的向量**。
#
# 这是**绝对**口径，不随单次查询的最大值浮动——
# 而自适应归一化做不到「无结果」判断（全都不相关时最大值也会被拉成满分）。
# ⚠️ **另一个已知缺陷：本阈值是跨源混标定的，对知识库块系统性偏严**（2026-10-20 实测）
#
# 这把尺子按「混合内容」标定，但实测两源的距离分布**几乎不重叠**：
# query「准备分享 反复讲短 才敢发」
#     笔记侧距离 0.8614~1.0233 / 知识库侧 0.9986~1.2405
#     融合池 26 条里，**20 条笔记全部过阈值，知识库只有 6/20 过**
# 已排除「向量未归一化」—— 两源范数恒为 1.0（`text-embedding-v4` 已归一化），
# 差异来自**语域**：口语化生活叙事天然更接近短笔记、远离结构化长文档。
# ⇒ 同一把尺子下知识库块被系统性挤出 top5（q_046 即因此漏召回）。
#
# **正确解法是分源标定**，需要重跑 `eval/calibrate_threshold.py`（约 19 分钟真实 Agent 对话）
# 拿到分源分布再定两个阈值；**不要**直接调大1.1 —— 见上「结论：维持 1.1」，
# 放宽只会放进更多噪声笔记，把知识库块继续挤下去。完整归因见
# `docs/archive/eval-next-steps-log.md` §10。
RELEVANCE_DISTANCE_CEILING = 1.155

# 🔴 **分源距离阈值（P2 解法，2026-10-21）**
#
# `RELEVANCE_DISTANCE_CEILING` 是**融合池**标定的。分源标定（99 条真实 Agent
# 对话，69 条有效样本）实测结果**推翻了 P2 原始假设** —— 详见
# `docs/archive/eval-next-steps-log.md` §16.7：
#
# | 侧 | 正例距 | 负例距 | 结论 |
# |---|---|---|---|
# | 笔记 | 0.2956 ~ 1.0991（n=49） | 1.0683 ~ 1.5003（n=8） | **存在重叠**，无干净切分点 |
# | 知识库 | 0.3105 ~ 1.0066（n=14） | 1.1761 ~ 1.4210（n=8） | **完全分离**，空隙 0.169 |
#
# ⇒ **知识库侧的正例距离比笔记侧更近**（max 1.0066 < 1.0991），
#   知识库侧阈值可以**更严**，不是更宽。
#
# ⚠️ **为什么笔记侧保持 1.155 不收紧**：笔记侧正例最大 1.0991（q_042）、
# 负例最小 1.0683（q_076）—— 两者只差 0.031，**根本分不开**。
# 收紧到 1.05 能挡住 q_076/q_080 两条负例，但会**漏掉 q_023(1.0830)、
# q_042(1.0991) 两条正例** ⇒ 把「能答的题变成拒答」，是净亏且不可逆。
# ⇒ 代价对比：放过 2 条长尾噪声（候选池污染）≪ 漏 2 条正例（拒答能力退化）。
#
# ⚠️ **拒答判定不区分源**（`has_relevant_hit` 仍是单一阈值）：
# 那是刻意的 —— 拒答是「有**任何**相关内容就答」，与来源无关；
# 分源只影响「哪些条目有资格进候选池」。
#
# ⚠️ **两个常量设成同值即退回旧行为**，已由测试锁住
# （`test_merge_sources_两源阈值相同时等价于旧单阈值`）——
# 这样「分源」永远是可回退的改动，不会把项目锁死在某个标定值上。
NOTE_DISTANCE_CEILING = 1.155
KB_DISTANCE_CEILING = 1.09

# 🔴 **单篇文档的席位上限**（2026-10-21 实测后新增）
#
# **问题**：知识库一篇文档切成多块，每块是独立向量 ⇒ 同一篇文档在候选池里
# 占用多个席位。实测 61 条正例的 top5 共 298 个席位，其中 **30 个（10.1%）
# 被同文档重复占用**，16/61 条样本受影响。
# 最极端的一条 top5 **五项全是同一篇文档的五个章节** ——
# 用户看到 5 个来源卡片，实际只有 1 篇文档；别的文档连机会都没有。
#
# ⚠️ 这才是 §10「q_046 知识库块被系统性挤出」的**真因** ——
# 不是距离问题，是**席位被瓜分**。§10 的归因是误诊（见 log §16.7.2）。
#
# **为什么限 2 而不是 1**：限 1 会丢掉 71.7% 的候选质量
# （实测被移除的 963 个块里，690 个比「保留集合里最差的块」更相关）——
# 知识库每篇切成多个**章节**，不同章节内容不同，各有检索价值。
# 限 2 是「不让单篇垄断」与「保留章节多样性」的平衡点。
#
# **受控实验结论**（61 条正例 + 8 条负例，固定 query，变量只剩本项）：
#   现状（不限）    Recall@5 80.3%  逐样本 ↑0 / ↓0
#   每篇 ≤1 块      Recall@5 82.0%  逐样本 ↑1 / ↓0
#   每篇 ≤2 块      Recall@5 82.0%  逐样本 ↑1 / ↓0   ← 取这档
#   每篇 ≤3 块      Recall@5 80.3%  逐样本 ↑0 / ↓0   （无变化）
#   每篇 ≤4 块      Recall@5 80.3%  逐样本 ↑0 / ↓0   （无变化）
# ⇒ ≤2 与 ≤1 效果相同（被挤掉的都占 3 席以上），≤3 起无变化 ⇒ **2 是拐点**。
#
# ⚠️ **设为 0 或 None 即关闭该限制**（退回旧行为），由测试锁住可回退性。
MAX_CHUNKS_PER_DOC = 2

# 相似度展示用的参考距离：score=0 → 1.0，score>=REFERENCE → 0.0
# 同样取绝对口径，保证「相似度」在不同查询之间可比。
SIMILARITY_REFERENCE_DISTANCE = 1.5


def has_relevant_hit(items: list[dict], ceild: float = RELEVANCE_DISTANCE_CEILING) -> bool:
    """
    判断这批检索结果里是否存在「真的相关」的内容

    向量检索永远会返回 top-k（哪怕库里根本没有相关主题），
    所以不能用「返回条数 > 0」来代表「找到了」。必须看有没有任何一条足够近。

    :param items: 含 score（距离）的条目
    :param ceild: 距离上限，超过即视为不相关
    :return: 是否存在至少一条足够相关的条目
    """
    return any(_distance_of(item) is not None and _distance_of(item) <= ceild for item in items)


def filter_relevant(items: list[dict], ceild: float = RELEVANCE_DISTANCE_CEILING) -> list[dict]:
    """
    截掉不相关的长尾，只留下真正相关的条目（按相关度降序）

    仅靠 top-k 取前几条不够：实测「消息队列选型」的知识库结果里，
    前三条距离 0.35/0.54/0.65（真相关），第 4 条直接跳到 1.41（无关），
    若不截断，这些长尾会被当作来源挂给用户。

    :param items: 含 score（距离）的条目，顺序不限
    :param ceild: 距离上限
    :return: 距离升序（越相关越靠前）的相关条目；无相关条目返回空列表
    """
    relevant = [item for item in items if _distance_of(item) is not None and _distance_of(item) <= ceild]
    return sorted(relevant, key=lambda x: _distance_of(x))


def _distance_of(item: dict) -> float | None:
    """取出条目的距离值；缺失或非法返回 None（视为不可判定）"""
    score = item.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None
    return float(score)


def normalize_distances(distances: list[float]) -> list[float]:
    """
    把「距离」归一化为「相似度」

    用**绝对参考距离**而不是批内 min-max：
    批内归一化会让「全都不相关」的一批里最不相关的那条也拿到满分，
    从而使分数失去绝对意义、无法用于判断有没有结果（这正是此前的缺陷）。
    现在 score=0 → 1.0，score>=SIMILARITY_REFERENCE_DISTANCE → 0.0，跨查询可比。

    :param distances: 距离列表（越小越相似）
    :return: 相似度列表（越大越相似，落在 0-1）
    """
    if not distances:
        return []

    return [
        max(0.0, 1.0 - float(d) / SIMILARITY_REFERENCE_DISTANCE)
        for d in distances
    ]


def merge_sources(note_items: list[dict], kb_items: list[dict]) -> list[dict]:
    """
    合并笔记与知识库两源结果

    合并前先**各自按分源阈值**截掉不相关的长尾，再按相似度排序。
    「截断」是这里的关键：两源都会带回长尾无关项，
    不截断就会出现「用户问 A，来源里挂着 B」的污染。

    🔴 **分源阈值（P2 解法，2026-10-21）**：此前两源共用 1.155，实测两源距离
    分布几乎不重叠 ⇒ 知识库块被系统性挤出 top5（q_046 即因此漏召回）。
    笔记侧标定值 `NOTE_DISTANCE_CEILING`、知识库侧 `KB_DISTANCE_CEILING`，
    各自独立标定（`eval/calibrate_threshold.py` 的 `per_source` 段）。

    ⚠️ **只放宽知识库侧，不收紧笔记侧**：拒答判定是「**任一**源有命中就不拒答」
    （`has_relevant_hit`），所以放宽只会多召回；
    而收紧笔记侧会把原本能答的题变成拒答 —— 是净损失，且不可逆。

    ⚠️ 两源阈值都满足 ⇒ 合并后的行为与旧的单阈值**完全一致**（见测试
    `test_merge_sources_两源阈值相同时等价于旧单阈值`）——
    这让「分源」在任何时刻都可以通过把两个常量设成同值来退回。

    ⚠️ **单篇席位上限已移除**（2026-11-29）：原实现按 `MAX_CHUNKS_PER_DOC=2`
    限制同篇占位，理由是「一篇占满 5 席」。但受控实验里 61 条样本**只有 1 条改善**
    （80.3% → 82.0%），是噪声而非结论；且笔记侧 `_search_notes` 本就一篇留一块，
    那次调用是空转。标准 RAG 的召回池语义是「按相关性取前 K」，再按文档限席
    等于在召回阶段替 rerank 做多样性决策。
    同篇多块占满前 5 的问题改由**展示层聚合**解决：块照样进候选、照样喂模型，
    只是卡片合并成一张。函数本身保留（`cap=0` 可回退），但不再被这里调用。

    :param note_items: 笔记结果（含 score，语义为距离）
    :param kb_items: 知识库结果（含 score，语义为距离）
    :return: 合并后按相似度降序的条目列表；两源都无相关结果时返回空列表
    """
    note_kept = filter_relevant(note_items, ceild=NOTE_DISTANCE_CEILING)
    kb_kept = filter_relevant(kb_items, ceild=KB_DISTANCE_CEILING)

    merged: list[dict] = []
    for items in (note_kept, kb_kept):
        scores = normalize_distances([_distance_of(it) for it in items])
        merged.extend({**item, "score": score} for item, score in zip(items, scores))

    return sorted(merged, key=lambda x: x["score"], reverse=True)


def cap_chunks_per_doc(items: list[dict], cap: int | None = None) -> list[dict]:
    """
    限制**同一篇文档**最多占用几个席位（超出的按距离从大到小丢弃）。

    🔴 **为什么需要**：知识库一篇文档切成多块，每块是独立向量 ⇒
    同一篇文档会在候选池里占多个席位，把别的文档挤出去。
    实测 61 条正例的 top5 里 30 个席位（10.1%）被同文档重复占用，
    最极端一条 top5 五项全是同一篇文档的五个章节。

    ⚠️ **限 1 会损失 71.7% 的候选质量**（实测）——
    知识库每篇切成多个**章节**，不同章节内容不同，各有检索价值。
    故默认限 2（受控实验：≤1 与 ≤2 效果相同，≤3 起无变化 ⇒ 2 是拐点）。

    ⚠️ **无 `doc_key` 的条目不参与限制** ——
    宁可放过，也不误伤（缺标识时无法判断是否同一篇）。

    :param items: 条目列表（需含 doc_key 与 score）
    :param cap: 每篇文档的席位上限；缺省用 `MAX_CHUNKS_PER_DOC`；
        传 0 或 None 表示**不限制**（退回旧行为）
    :return: 限制后的条目（按距离升序 —— 距离小的在前）
    """
    limit = MAX_CHUNKS_PER_DOC if cap is None else cap
    if not limit or limit <= 0 or not items:
        return items

    # 🔴 **显式按距离排序**，不依赖调用方已排序 ——
    # 「保留最相关的块」是这个函数的核心语义，依赖隐式前提很脆弱：
    # 一旦某天上游改了顺序，就会静默地保留错的那块。
    ordered = sorted(items, key=lambda x: _distance_of(x) if _distance_of(x) is not None else float("inf"))

    counts: dict[str, int] = {}
    kept: list[dict] = []
    for item in ordered:
        key = item.get("doc_key")
        if not key:
            kept.append(item)  # 无标识 → 不限制
            continue
        used = counts.get(key, 0)
        if used >= limit:
            continue
        counts[key] = used + 1
        kept.append(item)
    return kept


def build_source_id(metadata: dict, chroma_id: str = "") -> str:
    """
    构造稳定的来源 ID

    :param metadata: 文档 metadata
    :param chroma_id: ChromaDB 中的文档 ID（知识库切块时使用）
    :return: 形如 "note:n_001" / "kb:chunk_abc" 的稳定 ID
    """
    if not metadata:
        metadata = {}

    # 笔记：优先用 note_id（写入时即有；source_id 只到 note 粒度，二级检索取整篇）
    note_id = metadata.get("note_id")
    if note_id:
        return f"{NOTE_PREFIX}:{note_id}"

    # 知识库：优先用写入时落下的 chunk_id；
    # 兜底用调用方传入的 chroma_id，最后才退到 source。
    # ⚠️ source 是上传时的临时文件路径，指向磁盘上已删除的文件，
    # 用它做 id 会让二级检索必然取不到全文——只能当最后的兜底。
    doc_id = chroma_id or metadata.get("chunk_id") or metadata.get("source") or "unknown"
    return f"{KB_PREFIX}:{doc_id}"


#: user_id 缺失（公共知识库）时混入哈希的稳定占位符。
#: 不能因为 None 就跳过混哈希——否则公共库与任何用户库都可能撞 ID。
_PUBLIC_USER_SCOPE = "public"


def derive_chunk_id(md5: str, chunk_index: int, user_id: str | None = None) -> str:
    """
    由「用户 + 文件 md5 + 切片序号」推导出稳定的切片 ID

    用 md5 而非文件名：同一份文件重复上传、改名上传都得到同一批 ID，
    便于去重与定位；切片序号保证同一文件内各块互不相同。
    Chroma 的文档 ID 允许任意非空字符串，所以直接可用。

    🔴 **user_id 必须参与派生**（2026-10 起）：`rag_collection` 里所有用户的文档
    混在同一个 collection、检索时按 metadata.user_id 过滤，而 Chroma 按 **ID** upsert。
    若 ID 只由「内容 md5 + 序号」派生，两个用户上传**同一份文件**就会得到完全相同的
    ID ⇒ 后灌的覆盖先灌的（连user_id metadata 一起被改写）⇒ 先灌的用户再也检索不到。
    实证曾出现 evaluser 的知识库被 admin 覆盖为 0、评测双源检索直接失效。

    写法与 `eval/seed_corpus.py` 的既有绕过**完全一致**（md5(f"{user_id}:{md5}")），
    这是刻意保持的：eval 语料已按该写法灌入库中，若不一致那批数据会因ID 变化需重灌，
    评测基线就失去可比性。

    :param md5: 文件内容 md5（同内容必同 id）
    :param chunk_index: 该切片在文件内的序号（从 0 开始）
    :param user_id: 归属用户；None 表示公共知识库（用稳定占位符）
    :return: 形如 "c_<32位hex>_<index>" 的切片 ID
    """
    scope = user_id or _PUBLIC_USER_SCOPE
    digest = hashlib.md5(f"{scope}:{md5}".encode("utf-8")).hexdigest()
    return f"c_{digest}_{chunk_index}"


def assign_chunk_ids(documents: list, md5: str, user_id: str | None = None) -> list[str]:
    """
    给一批切片分配 chunk_id，并返回与之一一对应的文档 ID 列表

    必须在**写库之前**调用：切片写入 Chroma 时要同时把 id 与 metadata['chunk_id']
    设成同一个值，否则检索侧读 metadata['chunk_id'] 拿到空值，
    source_id 会退化成临时文件路径，二级检索（取全文）必然失败。

    已带 chunk_id 的切片不覆盖，避免破坏调用方既有的稳定标识。

    :param documents: Document 列表（会被就地补上 metadata['chunk_id']）
    :param md5: 文件内容 md5
    :param user_id: 归属用户；None 表示公共知识库。必须与写入时的 user_id 一致，
        否则ID 会在重灌后整体漂移。
    :return: 与 documents 等长的文档 ID 列表，供 add_documents(ids=...) 使用
    """
    ids: list[str] = []
    for index, doc in enumerate(documents):
        metadata = getattr(doc, "metadata", None)
        if metadata is None:
            metadata = {}
            doc.metadata = metadata

        chunk_id = metadata.get("chunk_id") or derive_chunk_id(md5, index, user_id)
        metadata["chunk_id"] = chunk_id
        ids.append(chunk_id)

    return ids


def build_snippet(content: str, max_length: int | None = None) -> str:
    """
    构造**句子边界**的片段预览（2026-10-21）。

    🔴 **为什么不能硬截**（实测 477 条来源里 **56 条（11.7%）** 被截断）：
    原来直接 `content[:200] + "..."`，切点**落在句子中间**，
    于是模型和用户看到的是这样的残句：
      「…知识网络不是卡片堆...」「…系统一负责快速...」
    Agent 甚至会因此判断「片段都被截断了」而白花一次工具调用去取全文。

    ⚠️ **snippet 同时喂给模型**（`format_for_model`）与引用裁判 ——
    所以这不是纯展示问题：残句既误导用户，也影响裁判核对「这句话有没有出处」。

    截断策略（**逐级退让**，宁短不残）：
      1. 切到 `max_length` 之前**最后一个句子结束符**；
      2. 找不到 → 退到**最后一个换行**（列表项/段落边界）；
      3. 还没有 → 退到**最后一个空格/标点**（不切在词中间）；
      4. 都找不到（超长无标点）→ 才硬截。

    ⚠️ **优先级：宁短不残 > 长度**。
    早期版本要求边界必须落在 `max_length * 0.4` 之后才接受，
    结果是「只有一个句号且靠前」的文本会一路退到硬截，
    **仍然把句子切在词中间**（实测 `后续内容没...`）——
    而用户的要求是「不允许向用户暴露残缺文本」。
    ⇒ 现在**只要存在边界就接受**，哪怕靠前（片段会短，但完整可读）。
    「不要过早截断」让位于「不要给残句」。

    省略号只在**确实截断了**时才加，且加在完整句子/词之后 ——
    它诚实地表明「这是摘要」，而不是伪装成完整内容。

    :param content: 原文
    :param max_length: 长度上限；缺省用 `SNIPPET_MAX_LENGTH`
    :return: 片段预览（不含 `...` 时说明原文本身就短）
    """
    limit = SNIPPET_MAX_LENGTH if max_length is None else max_length
    if not content:
        return ""
    if len(content) <= limit:
        return content

    head = content[:limit]

    # ① 句子边界：中英文句末标点 + 分号（列表项结尾也算）
    for sep in ("。", "！", "？", "；", ".\n", "!", "?", ";"):
        idx = head.rfind(sep)
        if idx > 0:
            return head[: idx + len(sep)].rstrip() + "..."

    # ② 换行（Markdown 列表项/段落的天然边界）
    idx = head.rfind("\n")
    if idx > 0:
        return head[:idx].rstrip() + "..."

    # ③ 空格 / 顿号 / 逗号（退到词边界，绝不切在词中间）
    for sep in (" ", "　", "、", "，", ","):
        idx = head.rfind(sep)
        if idx > 0:
            return head[:idx].rstrip() + "..."

    # ④ 实在没有边界：这段文本本身就是一整段无标点长文本。
    #    此时截到**最后一个常见词尾**（汉字/字母/数字），至少不切在字符内部。
    m = re.search(r"[一-鿿\w]$", head.rstrip())
    if m and m.end() > 0:
        return head[: m.end()].rstrip() + "..."

    return head.rstrip() + "..."


def build_source_item(page_content: str, metadata: dict, chroma_id: str = "") -> dict:
    """
    构造结构化来源条目

    :param page_content: 文档正文
    :param metadata: 文档 metadata
    :param chroma_id: ChromaDB 中的文档 ID
    :return: 含 source_id / source_type / title / snippet 的字典
    """
    if not metadata:
        metadata = {}

    source_type = metadata.get("source_type")
    if not source_type:
        source_type = "note" if metadata.get("note_id") else "knowledge_base"

    if source_type == "note":
        title = metadata.get("title") or "无标题"
    else:
        title = metadata.get("original_filename") or metadata.get("source") or "知识库文档"

    content = page_content or ""
    snippet = build_snippet(content)

    return {
        "source_id": build_source_id(metadata, chroma_id),
        "source_type": source_type,
        "title": title,
        "snippet": snippet,
        "doc_key": build_doc_key(metadata, source_type),
    }


def build_doc_key(metadata: dict, source_type: str = "") -> str:
    """
    构造**文档级**标识（区别于 `source_id` 的块级标识）。

    🔴 **为什么需要**（2026-10-21 实测）：
    知识库一篇文档切成多块后，**每一块都是独立向量**，
    于是「同一篇文档」会在候选池里占多个席位。
    实测 61 条正例的 top5 里，**30 个席位（10.1%）被同文档重复占用**，
    最极端的一条 top5 **五项全是同一篇文档的五个章节** ——
    用户看到 5 个来源卡片，实际只有 1 篇文档。

    ⇒ 合并时需要按**文档**而非块来限制席位占用。
    笔记侧本来就有 `note_id`（一篇笔记一个 id），
    知识库侧用 `original_filename`（上传时的原始文件名，即「哪一篇」）。

    :param metadata: 文档 metadata
    :param source_type: 已知来源类型时传入，省一次推导
    :return: 形如 "note:<id>" / "kb:<文件名>" 的文档级标识；
        缺元数据时退化为按 title 归一（保证同类条目仍能聚到一起）
    """
    if not metadata:
        metadata = {}
    if not source_type:
        source_type = metadata.get("source_type")
        if not source_type:
            source_type = "note" if metadata.get("note_id") else "knowledge_base"

    if source_type == "note":
        note_id = metadata.get("note_id")
        if note_id:
            return f"{NOTE_PREFIX}:{note_id}"
        return f"{NOTE_PREFIX}:{(metadata.get('title') or '').strip()}"

    filename = metadata.get("original_filename") or metadata.get("source")
    if filename:
        return f"{KB_PREFIX}:{filename}"
    return f"{KB_PREFIX}:{(metadata.get('title') or '').strip()}"
