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

SNIPPET_MAX_LENGTH = 200

NOTE_PREFIX = "note"
KB_PREFIX = "kb"

# 距离上限：超过它就算「不相关」。
#
# 🔴 本值已于 **2026-10-04 重新标定**（脚本 `eval/calibrate_threshold.py`，
#    报告 `eval/calibration_report.json`），块结构为「细切 150 → 语义合并 0.65 → 上限 400/1000」。
#    实测 60 条正例（标准来源那一块的距离）+ 8 条负例（最小距离）：
#       正例 0.310 ~ 1.075（中位 0.680）
#       负例 1.009 ~ 1.421（中位 1.171）
#
# **结论：维持 1.1，不改。** 依据：
#   ① 阈值取 1.05 / 1.08 / 1.10 / 1.12 / 1.15 的结果**完全相同**
#      （负例误判 2/8、正例漏判 0/60）→ 1.1 落在平坦区中部，改动无意义；
#   ② 旧标定（2026-09-25，400 粒度）是「正例 0.35~1.00 / 负例 1.18~1.32」的完全分离，
#      本次变成**重叠 0.066** —— 细切使距离分布压缩，**旧数据已失效**，故重新记录。
#
# ⚠️ **两组重叠的 3 条正例**都是**短泛词**（q_015「读到一半的书 阅读进度」1.040、
#    q_020「月末收口」1.020、q_038「书末索引」1.075），不是切分损坏；
#    **压到 1.009 的负例**是 q_076/q_080「微前端架构 Module Federation」——
#    语料里确实没有这个主题，但语义上离「前端缓存」很近，属**语料设计的留白区偏软**。
#    真正的解法是让留白区主题与语料语义距离更远（改语料），不是调阈值。
#
# ⚠️ **重跑标定的命令**（改切分 / 换 embedding 模型后必做）：
#     KMP_DUPLICATE_LIB_OK=TRUE ./.venv/Scripts/python.exe -u -m eval.calibrate_threshold --dump
#     约 19 分钟（跑真实 Agent 拿改写后的 query；不跑裁判、不算指标）。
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
RELEVANCE_DISTANCE_CEILING = 1.1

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

    合并前先各自截掉不相关的长尾，再按相似度排序。
    「截断」是这里的关键：两源都会带回长尾无关项，
    不截断就会出现「用户问 A，来源里挂着 B」的污染。

    :param note_items: 笔记结果（含 score，语义为距离）
    :param kb_items: 知识库结果（含 score，语义为距离）
    :return: 合并后按相似度降序的条目列表；两源都无相关结果时返回空列表
    """
    note_kept = filter_relevant(note_items)
    kb_kept = filter_relevant(kb_items)

    merged: list[dict] = []
    for items in (note_kept, kb_kept):
        scores = normalize_distances([_distance_of(it) for it in items])
        merged.extend({**item, "score": score} for item, score in zip(items, scores))

    return sorted(merged, key=lambda x: x["score"], reverse=True)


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
    snippet = content[:SNIPPET_MAX_LENGTH]
    if len(content) > SNIPPET_MAX_LENGTH:
        snippet += "..."

    return {
        "source_id": build_source_id(metadata, chroma_id),
        "source_type": source_type,
        "title": title,
        "snippet": snippet,
    }
