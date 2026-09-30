import asyncio

from langchain_chroma import Chroma
from langchain_classic.retrievers import EnsembleRetriever
from langchain_community.retrievers import BM25Retriever
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever

from app.utils.config import chroma_config

from .empty_retriever import EmptyRetriever

# 回填到 `metadata` 里的 Chroma 文档 ID 键。
# 用途：调用方拿到 BM25 命中项后，按 ID 回查向量以算「距离准入」（见
# `knowledge_search._bm25_note_candidates`）。默认不写入，避免影响既有链路。
CHROMA_ID_KEY = "_chroma_id"


class HybridRetriever:
    """混合检索器（BM25 + 向量检索）"""

    def __init__(self, vectors_store: Chroma, *, preprocess_func=None):
        """
        :param vectors_store: 向量集合（Chroma 实例）
        :param preprocess_func: BM25 分词函数。**默认 None = 用 LangChain 默认
            （按空格切），使既有调用方的行为完全不变**；中文场景必须传
            （否则整句退化成 1 个 token、BM25 空转，见 `zh_tokenizer.py`）。
        """
        self.vectors_store = vectors_store
        self.preprocess_func = preprocess_func

    async def get_bm25_retriever(self, user_id: str = None, *, include_ids: bool = False):
        """
        获取BM25检索器
        :param user_id: 用户ID，必须提供，否则返回None
        :param include_ids: 是否把 Chroma 文档 ID 写进 `metadata[CHROMA_ID_KEY]`。
            **默认 False = 既有行为不变**；置 True 供调用方按 ID 回查向量。
        :return: BM25Retriever实例
        """
        if not user_id:
            return None

        all_docs_result = await asyncio.to_thread(
            self.vectors_store.get,
            include=['documents', 'metadatas'],
            where={'user_id': user_id}
        )
        documents = []
        for i, doc_content in enumerate(all_docs_result['documents']):
            metadata = all_docs_result['metadatas'][i] if i < len(all_docs_result['metadatas']) else {}
            if include_ids:
                metadata = {**(metadata or {}), CHROMA_ID_KEY: all_docs_result['ids'][i]}
            documents.append(Document(page_content=doc_content, metadata=metadata))

        if documents:
            kwargs = {"documents": documents, "k": chroma_config['k']}
            # 只在显式传入时才覆盖分词器 —— 保持既有调用方的行为完全不变
            if self.preprocess_func is not None:
                kwargs["preprocess_func"] = self.preprocess_func
            bm25_retriever = BM25Retriever.from_documents(**kwargs)
            return bm25_retriever
        else:
            return None

    async def _get_all_documents(self) -> list[Document]:
        """
        获取向量库中的所有文档
        :return: 文档列表
        """
        all_docs = await asyncio.to_thread(
            self.vectors_store.get,
            include=['documents', 'metadatas']
        )
        documents = []
        for i, doc in enumerate(all_docs['documents']):
            metadata = all_docs['metadatas'][i] if i < len(all_docs['metadatas']) else {}
            documents.append(Document(page_content=doc, metadata=metadata))
        return documents

    async def get_retriever(self, query: str = None, user_id: str = None) -> BaseRetriever:
        """
        获取混合检索器（BM25 + 向量检索）
        :param query: 查询语句，用于动态调整权重
        :param user_id: 用户ID，用于过滤用户的文档，为空时不返回任何文档
        :return: EnsembleRetriever实例或单独的向量检索器
        """
        if not user_id:
            return EmptyRetriever()

        filter_dict = {'user_id': user_id}
        vector_retriever = self.vectors_store.as_retriever(
            search_type='similarity',
            search_kwargs={'k': chroma_config['k'], 'filter': filter_dict},
        )
        bm25_retriever = await self.get_bm25_retriever(user_id)

        if bm25_retriever:
            weights = await self.get_dynamic_weights(query)
            ensemble_retriever = EnsembleRetriever(
                retrievers=[vector_retriever, bm25_retriever],
                weights=weights
            )
            return ensemble_retriever
        else:
            return vector_retriever

    @staticmethod
    async def get_dynamic_weights(query: str = None):
        """
        根据查询动态调整权重
        :param query: 查询语句
        :return: 权重列表 [向量检索权重, BM25检索权重]
        """
        default_vector_weight = 0.5
        default_bm25_weight = 0.5

        if not query:
            return [default_vector_weight, default_bm25_weight]

        query_length = len(query)
        query_words = len(query.split())

        if query_length > 50:
            vector_weight = 0.7
            bm25_weight = 0.3
        elif query_length < 20:
            vector_weight = 0.3
            bm25_weight = 0.7
        else:
            vector_weight = default_vector_weight
            bm25_weight = default_bm25_weight

        if query_words > 0:
            word_density = query_words / query_length
            if word_density > 0.1:
                bm25_weight = min(bm25_weight + 0.1, 0.7)
                vector_weight = max(vector_weight - 0.1, 0.3)

        return [vector_weight, bm25_weight]
