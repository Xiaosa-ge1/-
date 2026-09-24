"""
清理评测数据

评测数据全部挂在独立用户 EVAL_USER_ID 下，所以清理是**精确且可验证**的：
只删这个用户的数据，不碰真实用户任何一行。

用法：
    python -m eval.cleanup --dry-run   # 先看会删什么（默认）
    python -m eval.cleanup --yes       # 真正执行
"""

import argparse
import asyncio
import os
import sys

from dotenv import load_dotenv
from sqlalchemy import text

from app.core.logger_handler import logger
from eval.bootstrap import ensure_initialized
from eval.corpus_spec import EVAL_USER_ID

load_dotenv()

# 评测用户会涉及的库表（chat_* 仅在评测触发了会话逻辑时才有数据）
TARGET_TABLES = ("notes", "review_records", "chat_messages", "chat_sessions")


async def count_mysql() -> dict:
    """统计各表里评测用户的数据量"""
    from app.db.db_config import AsyncSessionLocal

    counts: dict[str, int] = {}
    async with AsyncSessionLocal() as db:
        for table in TARGET_TABLES:
            column = "user_id"
            try:
                n = (await db.execute(
                    text(f"SELECT COUNT(*) FROM {table} WHERE {column} = :uid"), {"uid": EVAL_USER_ID}
                )).scalar()
                counts[table] = n
            except Exception as e:
                logger.warning(f"【清理】统计 {table} 失败: {e}")
                counts[table] = 0
    return counts


async def count_chroma() -> dict:
    """统计两个集合里评测用户的数据量"""
    from app.core.background_init import init_manager
    from app.rag.vector_store import VectorStoreService
    from app.services.note_service import NOTES_COLLECTION_NAME

    vector_store = VectorStoreService()
    counts: dict[str, int] = {}

    for name, store in (
        (NOTES_COLLECTION_NAME, init_manager.note_service.notes_store),
        ("rag_collection", vector_store.vectors_store),
    ):
        try:
            got = await asyncio.to_thread(store.get, where={"user_id": EVAL_USER_ID})
            counts[name] = len(got.get("ids") or [])
        except Exception as e:
            logger.warning(f"【清理】统计集合 {name} 失败: {e}")
            counts[name] = 0

    return counts


async def delete_all() -> dict:
    """删除评测用户的全部数据"""
    from app.core.background_init import init_manager
    from app.db.db_config import AsyncSessionLocal
    from app.rag.vector_store import VectorStoreService
    from app.services.note_service import NOTES_COLLECTION_NAME

    # 向量库
    vector_store = VectorStoreService()
    notes_store = init_manager.note_service.notes_store
    await asyncio.to_thread(notes_store.delete, where={"user_id": EVAL_USER_ID})
    await asyncio.to_thread(vector_store.vectors_store.delete, where={"user_id": EVAL_USER_ID})
    logger.info(f"【清理】已删除集合 {NOTES_COLLECTION_NAME} 与 rag_collection 中评测用户数据")

    # MySQL（按依赖顺序：先消息后会话）
    async with AsyncSessionLocal() as db:
        for table in ("chat_messages", "chat_sessions", "review_records", "notes"):
            await db.execute(text(f"DELETE FROM {table} WHERE user_id = :uid"), {"uid": EVAL_USER_ID})
        await db.commit()
    logger.info("【清理】已删除 MySQL 中评测用户数据")

    return {"deleted": True}


async def main(execute: bool) -> None:
    await ensure_initialized()

    mysql_counts = await count_mysql()
    chroma_counts = await count_chroma()

    print("\n=== 待清理的评测数据（用户 %s）===" % EVAL_USER_ID)
    print("MySQL:")
    for table, n in mysql_counts.items():
        print(f"  {table}: {n} 行")
    print("向量库:")
    for name, n in chroma_counts.items():
        print(f"  {name}: {n} 条")

    if not execute:
        print("\n（dry-run，未做任何删除。加 --yes 才真正执行）")
        return

    await delete_all()

    mysql_after = await count_mysql()
    chroma_after = await count_chroma()
    print("\n=== 清理后 ===")
    print("MySQL:", mysql_after)
    print("向量库:", chroma_after)

    if any(mysql_after.values()) or any(chroma_after.values()):
        print("⚠️ 仍有残留，请检查")
    else:
        print("✅ 评测数据已清空，真实用户数据未受影响")


if __name__ == "__main__":
    if sys.platform == "win32":
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    parser = argparse.ArgumentParser(description="清理评测数据")
    parser.add_argument("--yes", action="store_true", help="真正执行删除（默认仅预览）")
    args = parser.parse_args()
    asyncio.run(main(args.yes))
