"""
清理指定账号的数据

按用户精确清理：默认只删评测隔离账号 EVAL_USER_ID，可显式指定真实账号
（例如语料曾灌到体验账号下，需要重置时）：

    python -m eval.cleanup                                  # 预览（默认 dry-run）
    python -m eval.cleanup --yes                            # 真正删评测账号数据
    python -m eval.cleanup --user-id <uuid> --yes           # 删指定账号
    python -m eval.cleanup --user-id <a> --user-id <b> --yes  # 一次删多个

删除顺序：chat_messages（无 user_id 列，按 session 归属）→ chat_sessions
→ review_records → notes；向量库两个集合按 user_id 过滤删除。
`note_templates`（模板）与 `user_service`（账号）**永不触碰**。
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

# 直接带 user_id 列的表
USER_SCOPED_TABLES = ("notes", "review_records", "chat_sessions")
# 没有 user_id 列、必须经 session_id 归属的表（chat_messages.session_id → chat_sessions.id）
SESSION_SCOPED_TABLES = ("chat_messages",)


async def count_mysql(user_ids: list[str]) -> dict[str, dict[str, int]]:
    """统计每个账号在各表里的数据量"""
    from app.db.db_config import AsyncSessionLocal

    out: dict[str, dict[str, int]] = {}
    async with AsyncSessionLocal() as db:
        for uid in user_ids:
            per: dict[str, int] = {}
            for table in USER_SCOPED_TABLES:
                try:
                    per[table] = (await db.execute(
                        text(f"SELECT COUNT(*) FROM {table} WHERE user_id = :uid"), {"uid": uid}
                    )).scalar()
                except Exception as e:
                    logger.warning(f"【清理】统计 {table} 失败: {e}")
                    per[table] = 0

            for table in SESSION_SCOPED_TABLES:
                try:
                    per[table] = (await db.execute(
                        text(
                            f"SELECT COUNT(*) FROM {table} WHERE session_id IN "
                            "(SELECT id FROM chat_sessions WHERE user_id = :uid)"
                        ),
                        {"uid": uid},
                    )).scalar()
                except Exception as e:
                    logger.warning(f"【清理】统计 {table} 失败: {e}")
                    per[table] = 0
            out[uid] = per
    return out


async def count_chroma(user_ids: list[str]) -> dict[str, dict[str, int]]:
    """统计每个账号在两个向量集合里的数据量"""
    from app.core.background_init import init_manager
    from app.rag.vector_store import VectorStoreService
    from app.services.note_service import NOTES_COLLECTION_NAME

    vector_store = VectorStoreService()
    out: dict[str, dict[str, int]] = {}

    for uid in user_ids:
        per: dict[str, int] = {}
        for name, store in (
            (NOTES_COLLECTION_NAME, init_manager.note_service.notes_store),
            ("rag_collection", vector_store.vectors_store),
        ):
            try:
                got = await asyncio.to_thread(store.get, where={"user_id": uid})
                per[name] = len(got.get("ids") or [])
            except Exception as e:
                logger.warning(f"【清理】统计集合 {name} 失败: {e}")
                per[name] = 0
        out[uid] = per

    return out


async def delete_all(user_ids: list[str]) -> dict:
    """删除目标账号的全部数据（向量库 + MySQL）"""
    from app.core.background_init import init_manager
    from app.db.db_config import AsyncSessionLocal
    from app.rag.vector_store import VectorStoreService
    from app.services.note_service import NOTES_COLLECTION_NAME

    vector_store = VectorStoreService()
    notes_store = init_manager.note_service.notes_store

    async with AsyncSessionLocal() as db:
        for uid in user_ids:
            # 向量库
            await asyncio.to_thread(notes_store.delete, where={"user_id": uid})
            await asyncio.to_thread(vector_store.vectors_store.delete, where={"user_id": uid})

            # MySQL：chat_messages 没有 user_id 列，必须按 session 归属删除，
            # 顺序也必须是「先消息、后会话」，否则外键会拦住删除。
            await db.execute(
                text(
                    "DELETE FROM chat_messages WHERE session_id IN "
                    "(SELECT id FROM chat_sessions WHERE user_id = :uid)"
                ),
                {"uid": uid},
            )
            for table in ("chat_sessions", "review_records", "notes"):
                await db.execute(text(f"DELETE FROM {table} WHERE user_id = :uid"), {"uid": uid})
        await db.commit()

    logger.info(f"【清理】已删除集合 {NOTES_COLLECTION_NAME} 与 rag_collection 中 {len(user_ids)} 个账号的数据")
    return {"deleted": True}


async def main(user_ids: list[str], execute: bool) -> None:
    await ensure_initialized()

    mysql_counts = await count_mysql(user_ids)
    chroma_counts = await count_chroma(user_ids)

    print("\n=== 待清理的数据 ===")
    for uid in user_ids:
        tag = "  ← 评测隔离账号" if uid == EVAL_USER_ID else ""
        print(f"用户 {uid}{tag}")
        print(f"  MySQL: {mysql_counts.get(uid, {})}")
        print(f"  向量库: {chroma_counts.get(uid, {})}")

    if not execute:
        print("\n（dry-run，未做任何删除。加 --yes 才真正执行）")
        return

    await delete_all(user_ids)

    mysql_after = await count_mysql(user_ids)
    chroma_after = await count_chroma(user_ids)
    print("\n=== 清理后 ===")
    leftover = False
    for uid in user_ids:
        print(f"  {uid}  MySQL={mysql_after.get(uid, {})}  向量库={chroma_after.get(uid, {})}")
        if any(mysql_after.get(uid, {}).values()) or any(chroma_after.get(uid, {}).values()):
            leftover = True

    if leftover:
        print("⚠️ 仍有残留，请检查")
    else:
        print("✅ 目标账号数据已清空；账号表与模板表未受影响")


if __name__ == "__main__":
    if sys.platform == "win32":
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    parser = argparse.ArgumentParser(description="清理指定账号的评测/体验数据")
    parser.add_argument("--user-id", action="append", dest="user_ids",
                        help="要清理的账号 uuid，可重复；默认只清评测隔离账号")
    parser.add_argument("--yes", action="store_true", help="真正执行删除（默认仅预览）")
    args = parser.parse_args()
    asyncio.run(main(args.user_ids or [EVAL_USER_ID], args.yes))
