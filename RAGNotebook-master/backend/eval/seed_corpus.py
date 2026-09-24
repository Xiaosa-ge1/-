"""
把评测语料灌入向量库与数据库

两条链路都走**项目自己的写入路径**，不手工拼 SQL / 手搓 Chroma 调用：
- 笔记：note_service.create_note（与线上完全一致，含内容清洗与向量写入）
- 知识库：切分器 + vectors_store.add_documents（复现上传链路，含相同 metadata）

使用独立用户 EVAL_USER_ID，与真实用户数据完全隔离（检索按 user_id 过滤），
因此不需要删除任何既有数据也能保证评测不受污染。

用法：
    python -m eval.seed_corpus
"""

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.documents import Document

from app.core.logger_handler import logger
from app.schemas.models import NoteCreate
from eval.bootstrap import ensure_initialized
from eval.corpus_spec import EVAL_USER_ID

load_dotenv()

CORPUS_PATH = Path(__file__).parent / "corpus.json"
INDEX_PATH = Path(__file__).parent / "corpus_index.json"


async def seed_notes(corpus: dict) -> list[dict]:
    """
    灌入笔记（逐篇走 create_note，保证 metadata 与线上一致）

    :return: [{"note_id", "title", "category", "length"}, ...] 供 golden set 标注 ground truth
    """
    from app.core.background_init import init_manager
    from app.db.db_config import AsyncSessionLocal

    seeded: list[dict] = []
    async with AsyncSessionLocal() as db:
        for doc in corpus["notes"]:
            payload = NoteCreate(
                title=doc["title"],
                content=doc["content"],
                # 显式给 category：避免触发后台自动打标签任务（评测不需要）
                category=doc.get("category") or "study",
            )
            note = await init_manager.note_service.create_note(db, EVAL_USER_ID, payload)
            seeded.append({
                "note_id": note.id,
                "title": doc["title"],
                "category": payload.category,
                "length": len(doc["content"]),
            })
            logger.info(f"【灌库】笔记已写入: {doc['title']}")
    return seeded


async def seed_knowledge_base(corpus: dict) -> list[dict]:
    """
    灌入知识库文档（复现上传链路的切分与 metadata）

    注意：与线上一致，这里**不写 chunk_id**。线上也没写，
    所以 source_id 会回退成 source——这个行为要如实复现，不能为了好看而掩盖。

    :return: [{"title", "chunk_count", "source"}, ...]
    """
    from app.rag.vector_store import VectorStoreService

    vector_store = VectorStoreService()
    seeded: list[dict] = []

    for doc in corpus["kb_docs"]:
        filename = f"{doc['title']}.md"
        source = f"eval/{filename}"
        md5_hex = hashlib.md5(doc["content"].encode("utf-8")).hexdigest()

        # 与上传链路一致：先落成 Document，再由切分器切块
        documents = [Document(page_content=doc["content"], metadata={"source": source})]
        chunks = await vector_store.document_processor.spliter.split_documents(documents)

        for chunk in chunks:
            chunk.metadata["user_id"] = EVAL_USER_ID
            chunk.metadata["original_filename"] = filename
            chunk.metadata["md5"] = md5_hex

        await asyncio.to_thread(vector_store.vectors_store.add_documents, chunks)
        seeded.append({"title": doc["title"], "source": source, "chunk_count": len(chunks)})
        logger.info(f"【灌库】知识库文档已写入: {filename}（{len(chunks)} 块）")

    return seeded


async def main() -> None:
    if not CORPUS_PATH.exists():
        raise SystemExit(f"未找到语料文件 {CORPUS_PATH}，请先运行 python -m eval.generate_corpus")

    corpus = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    init_info = await ensure_initialized()
    logger.info(f"【灌库】初始化完成 {init_info}")

    notes = await seed_notes(corpus)
    kb_docs = await seed_knowledge_base(corpus)

    INDEX_PATH.write_text(
        json.dumps({"user_id": EVAL_USER_ID, "notes": notes, "kb_docs": kb_docs},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\n✅ 灌库完成：笔记 {len(notes)} 篇 / 知识库 {len(kb_docs)} 篇")
    print(f"   索引已写入 {INDEX_PATH}")


if __name__ == "__main__":
    if sys.platform == "win32":
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    asyncio.run(main())
