import asyncio
from typing import Any

from langchain.embeddings.base import Embeddings
from langchain_core.documents import Document

from app.rag.chunking import build_char_splitter, semantic_merge, semantic_merge_with_index
from app.utils.config import chroma_config


class AsyncTextSplitter:
    """
    异步文本分割器类

    核心功能：
    - 将文本分割成多个片段
    - 保留标题、段落、列表层级等结构
    - **细切 + 语义合并**（2026-10-04 起）：切到 `chunk_size`，再把相邻且语义相近的块粘回

    🔴 **本类原本带一段语义合并实现（`_optimize_chunks` 等），但从未被调用** ——
    `split_documents` / `split_documents_sync`（**真正的两条调用路径**）不经过它，
    而经过它的 `split_text` / `split_text_sync` 全项目无调用者。
    2026-10-04 已把逻辑迁至 `app/rag/chunking.py` 的 `semantic_merge`，
    **并接进 `split_documents` 两条真实路径**，同时修掉原实现三个缺陷
    （空列表 IndexError、`zip` 维度不等静默算出错误分数、累积合并无上限）。
    """

    def __init__(self,
                 chunk_size: int,
                 chunk_overlap: int,
                 separators: list[str] | None = None,
                 embedding_model: Embeddings | None = None,
                 semantic_merge_threshold: float = 0.65,
                 max_chunk_size: int = 1000):
        """
        初始化文本分割器

        🔴 `chunk_size` / `chunk_overlap` **必须显式传入，不给默认值**。
        原实现带默认值（1000 / **200**），而唯一构造点 `processor.py:35` 全量传参
        （取自 `chroma.yaml`）→ **默认的 200 从未生效，且与配置不符**。
        形参默认值与外部配置两处真相，是典型的「配置漂移」温床，故从根上取消。

        Args:
            chunk_size: **细切**粒度（每个候选片段的最大长度）
            chunk_overlap: 细切时的块间重叠
            separators: 细切分隔符列表
            embedding_model: 嵌入模型，用于计算相邻块语义相似度
            semantic_merge_threshold: 语义合并阈值。取值依据是**相似度分布分位**，
                不是「哪个阈值指标最高」—— 后者会把评测集变成训练集。
                实测（150 字粒度）：相似度中位 0.585~0.590、p75 ≈ 0.652~0.665。
            max_chunk_size: 语义合并后的块长上限，**超限即停止合并**。
                取值 = 该侧改造前的 `chunk_size`（1000）→ 换取「单调细化」：
                最坏情况与改造前等价，最好情况是把混在一起的块按主题拆开。
        """
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.separators = separators or chroma_config['separators']
        self.embedding_model = embedding_model
        self.semantic_merge_threshold = semantic_merge_threshold
        self.max_chunk_size = max_chunk_size

        self.splitter = build_char_splitter(
            size=chunk_size,
            overlap=chunk_overlap,
            separators=self.separators,
            keep_separator=False,  # 🔴 知识库侧沿用 False（与改造前一致，笔记侧才是 True）
        )

    async def split_text(self, text: str) -> list[str]:
        """
        分割文本成多个片段

        Args:
            text: 要分割的文本

        Returns:
            List[str]: 分割后的文本片段列表
        """
        chunks = await asyncio.to_thread(self.splitter.split_text, text)
        return self._apply_semantic_merge(chunks)

    async def split_documents(self, documents: list[Any]) -> list[Any]:
        """
        分割文档列表（**真实调用路径之一**：文档上传流程 `processor.py:165`）

        Args:
            documents: 文档对象列表

        Returns:
            List[Any]: 分割后的文档对象列表
        """
        split_docs = await asyncio.to_thread(self.splitter.split_documents, documents)
        return await self._apply_semantic_merge_docs(split_docs)

    def split_documents_sync(self, documents: list[Any]) -> list[Any]:
        """
        同步分割文档列表（**真实调用路径之二**：切片队列 `knowledge_service.py:65`）

        Args:
            documents: 文档对象列表

        Returns:
            List[Any]: 分割后的文档对象列表
        """
        split_docs = self.splitter.split_documents(documents)
        return self._apply_semantic_merge_docs_sync(split_docs)

    def split_text_sync(self, text: str) -> list[str]:
        """
        同步分割文本（用于多线程场景）

        Args:
            text: 要分割的文本

        Returns:
            List[str]: 分割后的文本片段列表
        """
        return self._apply_semantic_merge(self.splitter.split_text(text))

    # ---------------------------------------------------------------- 语义合并

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        """批量向量化。内核要求批量签名，故用 `embed_documents` 而非 `embed_query`。"""
        return self.embedding_model.embed_documents(texts)

    def _apply_semantic_merge(self, chunks: list[str]) -> list[str]:
        """对 `list[str]` 做语义合并（同步）。无嵌入模型 / 不足 2 块时原样返回。"""
        if not self.embedding_model or len(chunks) < 2:
            return chunks
        return semantic_merge(
            chunks, self._embed_batch, self.semantic_merge_threshold, self.max_chunk_size
        )

    async def _apply_semantic_merge_docs(self, docs: list[Any]) -> list[Any]:
        """对 `list[Document]` 做语义合并（异步），**保留每块的 metadata**。

        🔴 不能把 `Document` 直接喂给 `semantic_merge`（它只认 `str`）。
        这里抽正文做合并决策，再用 `semantic_merge_with_index` 拿到的**块数索引**
        映射回 Document —— 合并发生时，一个结果块对应多个原块，
        正文用合并后的，**metadata 走 `_merge_metadata` 取并集**（`image_paths` 尤其不能只取首块）。
        """
        if not self.embedding_model or len(docs) < 2:
            return docs

        contents = [d.page_content for d in docs]
        merged = await asyncio.to_thread(
            semantic_merge_with_index,
            contents,
            self._embed_batch,
            self.semantic_merge_threshold,
            self.max_chunk_size,
        )
        if len(merged) == len(docs):
            return docs  # 未发生合并 → 零拷贝返回

        return _rebuild_docs(docs, merged)

    def _apply_semantic_merge_docs_sync(self, docs: list[Any]) -> list[Any]:
        """`split_documents_sync` 的同步版语义合并（切片队列走这条路径）。"""
        if not self.embedding_model or len(docs) < 2:
            return docs

        contents = [d.page_content for d in docs]
        merged = semantic_merge_with_index(
            contents, self._embed_batch, self.semantic_merge_threshold, self.max_chunk_size
        )
        if len(merged) == len(docs):
            return docs

        return _rebuild_docs(docs, merged)


def _rebuild_docs(docs: list[Any], merged: list[dict]) -> list[Any]:
    """把合并结果映射回 Document 列表（**用合并后的正文** + 各块 metadata 的并集）。

    🔴 三点必须做对，否则会**静默丢内容**（实测踩过）：
    1. **正文要用合并后的 `content`**，不能沿用 `docs[cursor].page_content`
       —— 那只是首块原文，合并的后半段会丢，写进向量库就成了「块被切短了」。
    2. **块数靠 `consumed` 拿**，不能靠字符串反推（正文是无分隔符拼接的，
       `content + 下一块` 恒为 `content` 的前缀延长，前缀匹配永远成立）。
    3. **`image_paths` 必须取并集**，不能只取首块的 ——
       `pdf_multimodal_loader` 给**每一页**都写了该页图片列表
       （`pdf_multimodal_loader.py:59,196,366`），只取首块会让被粘掉的块**图片失联**
       （正文还在、能检索到，但详情页那几张图永远显示不出来，且不报错）。
    """
    result: list[Any] = []
    cursor = 0
    for item in merged:
        taken = item["consumed"]
        merged_metadata = _merge_metadata(docs[cursor : cursor + taken])
        result.append(
            Document(page_content=item["content"], metadata=merged_metadata)
        )
        cursor += taken
    return result


def _merge_metadata(sources: list[Any]) -> dict:
    """合并若干原块的 metadata。

    - `image_paths`：**并集 + 去重 + 保序**（其余块若没有该键则不凭空创建）
    - 其余键：取**第一个有值的**（同一篇文档内 `user_id` / `md5` / `original_filename`
      等本就一致；`chunk_id` 是写库前才分配的，此处尚未存在）
    """
    merged: dict = {}
    images: list = []
    seen: set = set()

    for doc in sources:
        meta = getattr(doc, "metadata", None) or {}
        for key, value in meta.items():
            if key == "image_paths":
                if isinstance(value, list):
                    for img in value:
                        if img not in seen:
                            seen.add(img)
                            images.append(img)
            elif key not in merged or merged[key] in (None, ""):
                merged[key] = value

    if images:
        merged["image_paths"] = images
    return merged

