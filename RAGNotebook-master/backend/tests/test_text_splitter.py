"""
知识库切分链路测试（批次 C）

锁定 `app/rag/text_splitter.py` 的契约：
1. 细切参数来自 `chroma.yaml`，且**细切粒度与块长上限是两个独立参数**
2. **语义合并已接进两条真实调用路径**（`split_documents` / `split_documents_sync`）——
   这是 2026-10-04 的核心修复：原实现的语义合并是**死代码**（只有无调用者的
   `split_text` 系列会经过它）
3. 合并后 `Document.metadata` 仍被保留

**不碰真模型**：`embedding_model` 由测试注入假实现，因此可离线跑。

对应方案：`docs/decision-tracking/chunking-unify-plan.md` §3 / §4 / §8.2
"""

from langchain_core.documents import Document

from app.rag.chunking import semantic_merge_with_index
from app.rag.text_splitter import AsyncTextSplitter, _rebuild_docs
from app.utils.config import chroma_config

SEPS = ["\n\n", "\n", "。", "！", "？", "!", "?", " ", ""]


def _vec(seed: float) -> list[float]:
    """5 维固定维度的确定性向量（维度必须恒定，否则会触发维度不等保护）。"""
    return [seed, 1.0 - seed, 0.5, 0.0, 0.0]


def _fake_embed(mapping: dict[str, list[float]]):
    """假 embed_fn：对拼接后的新文本，取「所有子串映射」的向量平均。"""
    default = [0.0, 1.0, 0.5, 0.0, 0.0]
    cache: dict[str, list[float]] = {}

    def _embed(texts):
        out = []
        for t in texts:
            if t not in cache:
                parts = [v for k, v in mapping.items() if k in t]
                if parts:
                    n = len(parts)
                    cache[t] = [sum(v[i] for v in parts) / n for i in range(len(parts[0]))]
                else:
                    cache[t] = list(default)
            out.append(list(cache[t]))
        return out

    return _embed


class _FakeModel:
    """最小 Embeddings 替身：只有 embed_documents 被内核用到"""

    def __init__(self, mapping):
        self._fn = _fake_embed(mapping)

    def embed_documents(self, texts):
        return self._fn(texts)

    def embed_query(self, text):
        return self._fn([text])[0]


LONG = "。".join(f"第{i}句是一段相对完整的话长度适中用于测试切块" for i in range(1, 61))


class TestConfigContract:
    def test_细切粒度与块长上限是两个独立参数(self):
        """改造前只有 chunk_size（既是粒度也是最终块长），现在必须拆开"""
        assert "chunk_size" in chroma_config
        assert "max_chunk_size" in chroma_config
        assert "semantic_merge_threshold" in chroma_config
        # 细切粒度应显著小于上限
        assert chroma_config["chunk_size"] < chroma_config["max_chunk_size"]

    def test_形参无默认值(self):
        """F1：删掉 chunk_size / chunk_overlap 的默认值，杜绝「配置漂移」"""
        import inspect

        sig = inspect.signature(AsyncTextSplitter.__init__)
        assert sig.parameters["chunk_size"].default is inspect.Parameter.empty
        assert sig.parameters["chunk_overlap"].default is inspect.Parameter.empty


class TestSemanticMergeWiredIn:
    """🔴 核心：语义合并必须接进**真实调用路径**，否则等于没接"""

    def test_split_documents_会做语义合并(self):
        """async 路径（上传流程 processor.py:165）"""
        docs = [Document(page_content="骑行路线今天", metadata={"source": "a.md"}),
                Document(page_content="骑行路线明天", metadata={"source": "a.md"})]
        sp = AsyncTextSplitter(
            chunk_size=150, chunk_overlap=20, separators=SEPS,
            embedding_model=_FakeModel({"骑行路线今天": _vec(0.9),
                                       "骑行路线明天": _vec(0.92)}),
            semantic_merge_threshold=0.65, max_chunk_size=1000,
        )
        import asyncio

        out = asyncio.run(sp.split_documents(docs))
        assert len(out) == 1, "相似的两块应被粘回一块"
        # 合并块的正文 = 原两块正文顺次拼接（内核是纯拼接，无分隔符）
        assert out[0].page_content == "骑行路线今天骑行路线明天"
        assert out[0].metadata.get("source") == "a.md", "应保留首块 metadata"

    def test_split_documents_sync_会做语义合并(self):
        """同步路径（切片队列 knowledge_service.py:65）—— 改造前这条路径完全不经过合并"""
        docs = [Document(page_content="收纳整理", metadata={"source": "b.md"}),
                Document(page_content="收纳方法", metadata={"source": "b.md"})]
        sp = AsyncTextSplitter(
            chunk_size=150, chunk_overlap=20, separators=SEPS,
            embedding_model=_FakeModel({"收纳整理": _vec(0.9), "收纳方法": _vec(0.88)}),
            semantic_merge_threshold=0.65, max_chunk_size=1000,
        )
        out = sp.split_documents_sync(docs)
        assert len(out) == 1
        assert out[0].page_content == "收纳整理收纳方法"
        assert out[0].metadata.get("source") == "b.md"

    def test_不相似则不合并(self):
        docs = [Document(page_content="骑行路线", metadata={}),
                Document(page_content="数据埋点", metadata={})]
        sp = AsyncTextSplitter(
            chunk_size=150, chunk_overlap=20, separators=SEPS,
            embedding_model=_FakeModel({"骑行路线": [1.0, 0, 0, 0, 0],
                                       "数据埋点": [0, 1.0, 0, 0, 0]}),
            semantic_merge_threshold=0.65, max_chunk_size=1000,
        )
        out = sp.split_documents_sync(docs)
        assert [d.page_content for d in out] == ["骑行路线", "数据埋点"]

    def test_无嵌入模型时退化为纯细切(self):
        """embedding_model=None → 不合并，但不应报错"""
        docs = [Document(page_content="甲" * 80, metadata={}),
                Document(page_content="乙" * 80, metadata={})]
        sp = AsyncTextSplitter(chunk_size=150, chunk_overlap=20, separators=SEPS,
                               embedding_model=None, max_chunk_size=1000)
        out = sp.split_documents_sync(docs)
        assert len(out) == 2


class TestMetadataPreserved:
    def test_合并后保留首块metadata(self):
        docs = [Document(page_content="收纳整理", metadata={"source": "x.md", "page": 3}),
                Document(page_content="收纳方法", metadata={"source": "x.md", "page": 4})]
        sp = AsyncTextSplitter(
            chunk_size=150, chunk_overlap=20, separators=SEPS,
            embedding_model=_FakeModel({"收纳整理": _vec(0.9), "收纳方法": _vec(0.88)}),
            semantic_merge_threshold=0.65, max_chunk_size=1000,
        )
        out = sp.split_documents_sync(docs)
        assert len(out) == 1
        assert out[0].metadata.get("source") == "x.md"
        assert out[0].metadata.get("page") == 3, "应取首块的 page"


class TestConsumedIndex:
    """`semantic_merge_with_index` 返回的 `consumed` 必须准确。

    🔴 知识库侧靠它把合并块映射回原 `Document` 取 metadata。
    曾经试过用「顺序拼接 + 前缀匹配」反推块数，**必错** ——
    `content + 下一块` 恒为 `content` 的前缀延长，前缀匹配永远成立。
    """

    def test_单块(self):
        # ⚠️ 不能用空 mapping —— 那会让所有文本拿到同一个默认向量 → 必然被判为相似而合并。
        # 「不合并」必须给**正交**向量。
        fe = _fake_embed({"abc": [1.0, 0, 0, 0, 0], "def": [0, 1.0, 0, 0, 0]})
        r = semantic_merge_with_index(["abc", "def"], fe, 0.65, 1000)
        assert [x["consumed"] for x in r] == [1, 1]

    def test_两块被合并(self):
        fe = _fake_embed({"abc": _vec(0.9), "def": _vec(0.9)})
        r = semantic_merge_with_index(["abc", "def"], fe, 0.65, 1000)
        assert len(r) == 1
        assert r[0]["consumed"] == 2
        assert r[0]["content"] == "abcdef"

    def test_三块被合并(self):
        fe = _fake_embed({"a": _vec(0.9), "b": _vec(0.9), "c": _vec(0.9)})
        r = semantic_merge_with_index(["a", "b", "c"], fe, 0.65, 1000)
        assert len(r) == 1
        assert r[0]["consumed"] == 3

    def test_不合并时各吃一块(self):
        fe = _fake_embed({"a": [1.0, 0, 0, 0, 0], "b": [0, 1.0, 0, 0, 0]})
        r = semantic_merge_with_index(["a", "b"], fe, 0.65, 1000)
        assert [x["consumed"] for x in r] == [1, 1]

    def test_部分合并(self):
        fe = _fake_embed({"a": _vec(0.9), "b": _vec(0.9), "c": [0.0, 1.0, 0, 0, 0]})
        r = semantic_merge_with_index(["a", "b", "c"], fe, 0.65, 1000)
        assert [x["consumed"] for x in r] == [2, 1]

    def test_空输入(self):
        assert semantic_merge_with_index([], _fake_embed({}), 0.65, 1000) == []

    def test_consumed总和等于输入块数(self):
        """不变量：所有 consumed 之和 == 输入块数"""
        fe = _fake_embed({"a": _vec(0.9), "b": _vec(0.9), "c": [0.0, 1.0, 0, 0, 0]})
        src = ["a", "b", "c"]
        r = semantic_merge_with_index(src, fe, 0.65, 1000)
        assert sum(x["consumed"] for x in r) == len(src)

class TestRebuildDocs:
    def test_映射回Document且保留顺序(self):
        docs = [Document(page_content="A", metadata={"i": 0}),
                Document(page_content="B", metadata={"i": 1}),
                Document(page_content="C", metadata={"i": 2})]
        out = _rebuild_docs(docs, [{"content": "AB", "consumed": 2}, {"content": "C", "consumed": 1}])
        assert len(out) == 2
        assert out[0].page_content == "AB"   # 🔴 必须用合并后的正文（曾只取首块 → 丢内容）
        assert out[1].page_content == "C"
        assert out[0].metadata["i"] == 0     # metadata 取首块
        assert out[1].metadata["i"] == 2

    def test_未合并时content原样(self):
        docs = [Document(page_content="X", metadata={}), Document(page_content="Y", metadata={})]
        out = _rebuild_docs(docs, [{"content": "X", "consumed": 1}, {"content": "Y", "consumed": 1}])
        assert [d.page_content for d in out] == ["X", "Y"]


class TestImagePathsUnion:
    """🔴 `image_paths` 必须取并集（曾只取首块 → 被粘掉的块图片永久失联）。"""

    def test_合并后图片取并集(self):
        docs = [
            Document(page_content="A", metadata={"image_paths": ["p1.jpg"], "md5": "m"}),
            Document(page_content="B", metadata={"image_paths": ["p2.jpg"], "md5": "m"}),
        ]
        out = _rebuild_docs(docs, [{"content": "AB", "consumed": 2}])
        assert out[0].metadata["image_paths"] == ["p1.jpg", "p2.jpg"]
        assert out[0].metadata["md5"] == "m"

    def test_图片去重且保序(self):
        docs = [
            Document(page_content="A", metadata={"image_paths": ["p1.jpg", "p2.jpg"]}),
            Document(page_content="B", metadata={"image_paths": ["p2.jpg", "p3.jpg"]}),
        ]
        out = _rebuild_docs(docs, [{"content": "AB", "consumed": 2}])
        assert out[0].metadata["image_paths"] == ["p1.jpg", "p2.jpg", "p3.jpg"]

    def test_后续块无图片时不凭空造键(self):
        docs = [Document(page_content="A", metadata={"image_paths": ["p1.jpg"]}),
                Document(page_content="B", metadata={})]
        out = _rebuild_docs(docs, [{"content": "AB", "consumed": 2}])
        assert out[0].metadata["image_paths"] == ["p1.jpg"]

    def test_所有块都无图片时不加该键(self):
        docs = [Document(page_content="A", metadata={"md5": "m"}),
                Document(page_content="B", metadata={"md5": "m"})]
        out = _rebuild_docs(docs, [{"content": "AB", "consumed": 2}])
        assert "image_paths" not in out[0].metadata

    def test_image_paths为None时不当成列表(self):
        """`pdf_multimodal_loader.py:59` 无图时写的是 `None` 而非 []"""
        docs = [Document(page_content="A", metadata={"image_paths": None}),
                Document(page_content="B", metadata={"image_paths": ["p2.jpg"]})]
        out = _rebuild_docs(docs, [{"content": "AB", "consumed": 2}])
        assert out[0].metadata["image_paths"] == ["p2.jpg"]

    def test_未合并的块保留各自图片(self):
        docs = [Document(page_content="A", metadata={"image_paths": ["p1.jpg"]}),
                Document(page_content="B", metadata={"image_paths": ["p2.jpg"]})]
        out = _rebuild_docs(docs, [{"content": "A", "consumed": 1},
                                    {"content": "B", "consumed": 1}])
        assert out[0].metadata["image_paths"] == ["p1.jpg"]
        assert out[1].metadata["image_paths"] == ["p2.jpg"]


class TestRealPipelineOffline:
    """用真实切分器（不加模型）跑一遍，确认链路不崩"""

    def test_纯细切可用(self):
        """⚠️ 知识库侧 `keep_separator=False`（与改造前一致）→ 分隔符会被吞，
        所以**不能用「拼接 == 原文」做断言**（那是笔记侧 `True` 才成立的性质）。
        这里只验「链路能跑通、块数合理、每块非空」。
        """
        sp = AsyncTextSplitter(chunk_size=150, chunk_overlap=20,
                               separators=SEPS, embedding_model=None)
        docs = [Document(page_content=LONG, metadata={"source": "l.md"})]
        out = sp.split_documents_sync(docs)
        assert len(out) > 1
        assert all(d.page_content.strip() for d in out), "不应产生空块"
        # 分隔符被吞 → 拼接长度小于原文（这是 keep_separator=False 的既定行为）
        assert len("".join(d.page_content for d in out)) <= len(LONG)

    def test_块长不超过细切粒度(self):
        """细切结果必然 ≤ chunk_size（这是「碎块不再产生」的根据）"""
        sp = AsyncTextSplitter(chunk_size=150, chunk_overlap=20,
                               separators=SEPS, embedding_model=None)
        docs = [Document(page_content=LONG, metadata={})]
        out = sp.split_documents_sync(docs)
        assert all(len(d.page_content) <= 150 for d in out)
