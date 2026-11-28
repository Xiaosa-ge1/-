"""编辑保存（整篇重注）的契约。

2026-11-29：知识库文档从「只能传不能改」变成可编辑。走的是 A 方案 ——
整篇重新切分、整篇重写，不做段落级 diff。所以这里要卡住四件事：

1. 文档不存在时不能悄悄新建一篇；
2. 正文为空要报错，不能让用户在不知情的情况下把文档清空；
3. **先删旧块再写**。编辑后正文变短时，靠 chunk_id upsert 会留下多出来的尾巴；
4. md5 必须换成新内容的，否则下次同名上传会被判「未变化」而跳过。

⚠️ 项目没装 pytest-asyncio，异步一律用 `asyncio.run()` 包（与既有测试一致）。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.rag.md5_manager.md5_store import MD5Store
from app.rag.vector_store import VectorStoreService

USER = "user-a"
FILENAME = "网络层设计.md"
OLD_MD5 = "old111"


class FakeVectorStore:
    """只记调用，不碰真 Chroma"""

    def __init__(self):
        self.deleted: list[dict] = []
        self.added_docs: list = []
        self.added_ids: list[str] = []

    def delete(self, where):
        self.deleted.append(where)

    def add_documents(self, documents, ids):
        self.added_docs = list(documents)
        self.added_ids = list(ids)


class FakeSplitter:
    """按空行切，够用来验证块数与 metadata 继承"""

    async def split_documents(self, documents):
        chunks = []
        for doc in documents:
            for part in [p.strip() for p in doc.page_content.split("\n\n") if p.strip()]:
                chunks.append(type(doc)(page_content=part, metadata=dict(doc.metadata)))
        return chunks


@pytest.fixture()
def service(tmp_path):
    """绕过 __init__：那里会连真 Chroma，测试只需要一个能被替换的壳"""
    svc = object.__new__(VectorStoreService)
    svc.md5_store = MD5Store()
    svc.md5_store.base_dir = str(tmp_path)
    svc.vectors_store = FakeVectorStore()
    svc.document_processor = SimpleNamespace(spliter=FakeSplitter())
    return svc


def _register(service):
    asyncio.run(service.md5_store.save_md5_hex(OLD_MD5, FILENAME, FILENAME, USER))


def test_文档不存在时不新建(service):
    """编辑一篇库里没有的文档，必须报错 —— 否则等于绕过上传直接写库"""
    with pytest.raises(LookupError):
        asyncio.run(service.reindex_document_from_text(USER, FILENAME, "随便一段"))

    assert service.vectors_store.added_docs == []


def test_正文为空时不动旧数据(service):
    """全空格等于清空。必须先报错，不能先把旧块删了再发现没内容"""
    _register(service)

    with pytest.raises(ValueError):
        asyncio.run(service.reindex_document_from_text(USER, FILENAME, "   \n\n  "))

    assert service.vectors_store.deleted == []
    assert service.vectors_store.added_docs == []


def test_先删旧块再写新块(service):
    """顺序错了就会新旧共存：先写后删会把刚写的一起删掉，只写不删会留尾巴"""
    _register(service)

    result = asyncio.run(
        service.reindex_document_from_text(USER, FILENAME, "第一段\n\n第二段\n\n第三段")
    )

    assert service.vectors_store.deleted == [
        {"$and": [{"user_id": USER}, {"md5": OLD_MD5}]}
    ]
    assert result["chunk_count"] == 3
    assert len(service.vectors_store.added_ids) == 3


def test_md5_换成新内容且记录只留一条(service):
    """同名记录删干净再登记：md5_hex_store.txt 是追加写的，不删会越堆越多"""
    _register(service)

    result = asyncio.run(service.reindex_document_from_text(USER, FILENAME, "改过之后的正文"))

    assert result["md5"] != OLD_MD5
    assert asyncio.run(service.md5_store.get_md5_by_filename(USER, FILENAME)) == result["md5"]

    records = asyncio.run(service.md5_store.get_all_md5_records(USER))
    same_name = [r for r in records if r.get("filename") == FILENAME]
    assert len(same_name) == 1


def test_每个块都带齐检索要用的_metadata(service):
    """少了 user_id 会串用户；少了 original_filename 详情页就找不到这篇；
    少了 chunk_id 二级检索取不到全文"""
    _register(service)

    result = asyncio.run(
        service.reindex_document_from_text(USER, FILENAME, "甲\n\n乙")
    )

    assert service.vectors_store.added_docs, "应该有块被写入"
    for doc in service.vectors_store.added_docs:
        assert doc.metadata["user_id"] == USER
        assert doc.metadata["original_filename"] == FILENAME
        assert doc.metadata["md5"] == result["md5"]
        assert doc.metadata["chunk_id"]

    # id 与 metadata 里的 chunk_id 必须是同一个值，否则检索侧读不到
    assert service.vectors_store.added_ids == [
        doc.metadata["chunk_id"] for doc in service.vectors_store.added_docs
    ]


def test_编辑一篇不影响别的文档(service):
    other = "另一篇.md"
    asyncio.run(service.md5_store.save_md5_hex("other999", other, other, USER))
    _register(service)

    asyncio.run(service.reindex_document_from_text(USER, FILENAME, "只改这一篇"))

    assert asyncio.run(service.md5_store.get_md5_by_filename(USER, other)) == "other999"


# ── 服务层：把底层异常翻译成对用户有意义的状态码 ──

def _patch_store(monkeypatch, behaviour):
    """把 service 里的 VectorStoreService 换成桩，只测错误映射"""
    from app.services import knowledge_service as mod

    class FakeStore:
        async def reindex_document_from_text(self, user_id, filename, content):
            return behaviour()

    monkeypatch.setattr(mod, "VectorStoreService", lambda: FakeStore())
    return mod


def test_文档不存在返回_404(monkeypatch):
    from fastapi import HTTPException

    mod = _patch_store(monkeypatch, lambda: (_ for _ in ()).throw(LookupError("没有这篇")))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(mod.KnowledgeService().handle_update_document(USER, FILENAME, "内容"))

    assert exc.value.status_code == 404


def test_正文为空返回_400(monkeypatch):
    from fastapi import HTTPException

    mod = _patch_store(monkeypatch, lambda: (_ for _ in ()).throw(ValueError("正文为空")))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(mod.KnowledgeService().handle_update_document(USER, FILENAME, "  "))

    assert exc.value.status_code == 400


def test_保存成功后清检索缓存(monkeypatch):
    """不清缓存的话，刚改完就问「这篇讲了什么」还会命中改之前的检索结果"""
    mod = _patch_store(
        monkeypatch,
        lambda: {"chunk_count": 4, "md5": "new222", "previous_md5": OLD_MD5},
    )
    reasons = []
    monkeypatch.setattr(mod, "_invalidate_search_cache", lambda uid, reason: reasons.append(reason))

    result = asyncio.run(mod.KnowledgeService().handle_update_document(USER, FILENAME, "新正文"))

    assert result["chunk_count"] == 4
    assert reasons == ["kb_edit"]
