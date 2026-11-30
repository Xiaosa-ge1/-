"""知识库文件夹树 + 文档归属。

文档本体仍在 Chroma（正文、切片、图片），这里只维护「哪个文件在哪个夹子」。
本模块的纯函数（合并、递归计数、子孙收集）单独抽出，方便单测覆盖——
树形结构最容易在「删父夹」「循环移动」这两处出错。
"""
import uuid
from collections import defaultdict

from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger_handler import logger
from app.models.kb_folder import KBDocument, KBFolder

#: 文件夹名长度上限。太长的名字在 300px 的左栏里只会被截断，没有意义
MAX_FOLDER_NAME = 60


def normalize_folder_name(name: str) -> str:
    """去掉首尾空白并校验；空名和超长一律拒掉，不做静默截断。

    静默截断会造出两个看起来一模一样的文件夹名，用户改名后一脸问号。
    """
    cleaned = (name or "").strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="文件夹名不能为空")
    if len(cleaned) > MAX_FOLDER_NAME:
        raise HTTPException(status_code=400, detail=f"文件夹名不能超过 {MAX_FOLDER_NAME} 个字")
    return cleaned


def folder_descendants(folders: list[dict], root_id: str) -> set[str]:
    """收集 `root_id` 的所有子孙文件夹 ID（不含自己）。

    带 visited 防护：库里万一出现环（不该发生，但历史脏数据说不准），
    这里不能无限循环。
    """
    children: dict[str | None, list[str]] = defaultdict(list)
    for folder in folders:
        children[folder.get("parent_id")].append(folder["id"])

    seen: set[str] = set()
    stack = [root_id]
    while stack:
        current = stack.pop()
        for child in children.get(current, []):
            if child in seen or child == root_id:
                continue
            seen.add(child)
            stack.append(child)
    return seen


def folder_counts(folders: list[dict], documents: list[dict]) -> dict[str, int]:
    """算每个文件夹的**递归**文档数（含子夹）。

    只算直属会让父夹显示 0、点进去却有一堆东西，看着像丢文档。
    """
    direct: dict[str, int] = defaultdict(int)
    for doc in documents:
        folder_id = doc.get("folder_id")
        if folder_id:
            direct[folder_id] += 1

    children: dict[str | None, list[str]] = defaultdict(list)
    for folder in folders:
        children[folder.get("parent_id")].append(folder["id"])

    counts: dict[str, int] = {}
    visiting: set[str] = set()

    def total(folder_id: str) -> int:
        if folder_id in counts:
            return counts[folder_id]
        if folder_id in visiting:  # 脏数据成环，按 0 处理，别让接口 500
            return 0
        visiting.add(folder_id)
        value = direct.get(folder_id, 0) + sum(total(child) for child in children.get(folder_id, []))
        visiting.discard(folder_id)
        counts[folder_id] = value
        return value

    for folder in folders:
        total(folder["id"])
    return counts


def merge_documents(
    documents: list[dict],
    folder_of: dict[str, str | None],
    source_of: dict[str, dict] | None = None,
) -> list[dict]:
    """把 Chroma 的文档列表与归属/来源映射合并，按创建时间倒序。

    归属表里没有记录的文件 = 未分类（老数据都走这条路，不需要补迁移）。
    `source_of` 缺省时按本地文件处理，老调用方不用改。
    """
    merged: list[dict] = []
    for doc in documents:
        row = dict(doc)
        row["folder_id"] = folder_of.get(row.get("filename"))
        source = (source_of or {}).get(row.get("filename")) or {}
        row["source_url"] = source.get("source_url")
        row["source_kind"] = source.get("source_kind") or "file"
        # 统一补上 created_at：Chroma 老数据可能没这个 metadata，
        # 缺键会让响应模型和前端排序各写一套兜底
        row.setdefault("created_at", None)
        merged.append(row)
    merged.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return merged


class KBService:
    """文件夹与归属的读写。文档本体一律委托给 VectorStoreService。"""

    @staticmethod
    async def _all_folders(db: AsyncSession, user_id: str) -> list[dict]:
        rows = (
            await db.execute(
                select(KBFolder)
                .where(KBFolder.user_id == user_id)
                .order_by(KBFolder.sort_order.asc(), KBFolder.name.asc())
            )
        ).scalars().all()
        return [{"id": row.id, "parent_id": row.parent_id, "name": row.name} for row in rows]

    @staticmethod
    async def _get_folder(db: AsyncSession, user_id: str, folder_id: str) -> KBFolder:
        folder = (
            await db.execute(
                select(KBFolder).where(
                    KBFolder.id == folder_id, KBFolder.user_id == user_id
                )
            )
        ).scalar_one_or_none()
        if folder is None:
            raise HTTPException(status_code=404, detail="文件夹不存在")
        return folder

    @staticmethod
    async def _assert_name_free(
        db: AsyncSession, user_id: str, parent_id: str | None, name: str, exclude_id: str | None = None
    ) -> None:
        """同一层不允许重名。跨层可以重名（「项目」下面再放「项目」是用户的选择）。"""
        condition = [
            KBFolder.user_id == user_id,
            KBFolder.name == name,
            KBFolder.parent_id.is_(None) if parent_id is None else KBFolder.parent_id == parent_id,
        ]
        if exclude_id:
            condition.append(KBFolder.id != exclude_id)
        exists = (await db.execute(select(KBFolder.id).where(*condition))).first()
        if exists:
            raise HTTPException(status_code=400, detail=f"这一层已经有叫「{name}」的文件夹了")

    async def get_tree(self, db: AsyncSession, user_id: str) -> dict:
        """一次返回左栏需要的全部数据：文件夹 + 文档 + 未分类数。"""
        from app.rag.vector_store import VectorStoreService

        store = VectorStoreService()
        documents = await store.get_user_documents(user_id)

        folder_rows = (
            await db.execute(
                select(KBFolder)
                .where(KBFolder.user_id == user_id)
                .order_by(KBFolder.sort_order.asc(), KBFolder.name.asc())
            )
        ).scalars().all()
        folders = [
            {
                "id": row.id,
                "parent_id": row.parent_id,
                "name": row.name,
                "sort_order": row.sort_order,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in folder_rows
        ]

        mapping_rows = (
            await db.execute(select(KBDocument).where(KBDocument.user_id == user_id))
        ).scalars().all()
        folder_of = {row.filename: row.folder_id for row in mapping_rows}
        source_of = {
            row.filename: {
                "source_url": row.source_url,
                "source_kind": row.source_kind or "file",
            }
            for row in mapping_rows
        }

        merged = merge_documents(documents, folder_of, source_of)
        counts = folder_counts(folders, merged)
        for folder in folders:
            folder["document_count"] = counts.get(folder["id"], 0)

        return {
            "folders": folders,
            "documents": merged,
            "unfiled_count": sum(1 for doc in merged if not doc.get("folder_id")),
        }

    async def create_folder(
        self, db: AsyncSession, user_id: str, name: str, parent_id: str | None = None
    ) -> dict:
        name = normalize_folder_name(name)
        if parent_id:
            await self._get_folder(db, user_id, parent_id)
        await self._assert_name_free(db, user_id, parent_id, name)

        max_order = (
            await db.execute(
                select(func.max(KBFolder.sort_order)).where(
                    KBFolder.user_id == user_id,
                    KBFolder.parent_id.is_(None) if parent_id is None else KBFolder.parent_id == parent_id,
                )
            )
        ).scalar() or 0

        folder = KBFolder(
            id=str(uuid.uuid4()),
            user_id=user_id,
            parent_id=parent_id,
            name=name,
            sort_order=max_order + 1,
        )
        db.add(folder)
        await db.flush()
        logger.info(f"【知识库】用户 {user_id} 新建文件夹 {name}（parent={parent_id}）")
        return {
            "id": folder.id,
            "parent_id": folder.parent_id,
            "name": folder.name,
            "sort_order": folder.sort_order,
            "document_count": 0,
        }

    async def update_folder(
        self,
        db: AsyncSession,
        user_id: str,
        folder_id: str,
        name: str | None = None,
        parent_id: str | None = None,
        move_parent: bool = False,
    ) -> dict:
        """改名 / 换父夹。`move_parent=True` 才处理 parent_id（含显式置为根）。"""
        folder = await self._get_folder(db, user_id, folder_id)
        target_parent = parent_id if move_parent else folder.parent_id

        if move_parent:
            if parent_id == folder_id:
                raise HTTPException(status_code=400, detail="文件夹不能放进自己")
            folders = await self._all_folders(db, user_id)
            if parent_id and parent_id in folder_descendants(folders, folder_id):
                raise HTTPException(status_code=400, detail="不能把文件夹放进它的子文件夹")
            if parent_id:
                await self._get_folder(db, user_id, parent_id)

        # 重名检查必须用「移动后的最终名字」：只改名时传了 name，
        # 只换父夹时 name 是 None —— 但新父夹下可能已有一模一样的名字。
        final_name = normalize_folder_name(name) if name is not None else folder.name
        if name is not None or move_parent:
            await self._assert_name_free(db, user_id, target_parent, final_name, exclude_id=folder_id)

        if name is not None:
            folder.name = final_name
        if move_parent:
            folder.parent_id = parent_id
        await db.flush()

        return {
            "id": folder.id,
            "parent_id": folder.parent_id,
            "name": folder.name,
            "sort_order": folder.sort_order,
        }

    async def delete_folder(self, db: AsyncSession, user_id: str, folder_id: str) -> dict:
        """删文件夹（含子夹）；里面的文档退回未分类，**不删文档**。"""
        await self._get_folder(db, user_id, folder_id)
        folders = await self._all_folders(db, user_id)
        ids = {folder_id} | folder_descendants(folders, folder_id)

        moved = (
            await db.execute(
                update(KBDocument)
                .where(KBDocument.user_id == user_id, KBDocument.folder_id.in_(ids))
                .values(folder_id=None)
            )
        ).rowcount or 0
        await db.execute(
            delete(KBFolder).where(KBFolder.user_id == user_id, KBFolder.id.in_(ids))
        )
        await db.flush()
        logger.info(f"【知识库】用户 {user_id} 删除文件夹 {folder_id}，{moved} 篇文档退回未分类")
        return {"deleted_folders": len(ids), "moved_documents": int(moved)}

    async def move_document(
        self, db: AsyncSession, user_id: str, filename: str, folder_id: str | None
    ) -> dict:
        """把一篇文档放进文件夹；`folder_id=None` 表示退回未分类。"""
        if folder_id:
            await self._get_folder(db, user_id, folder_id)

        row = (
            await db.execute(
                select(KBDocument).where(
                    KBDocument.user_id == user_id, KBDocument.filename == filename
                )
            )
        ).scalar_one_or_none()

        if row is None:
            row = KBDocument(
                id=str(uuid.uuid4()), user_id=user_id, filename=filename, folder_id=folder_id
            )
            db.add(row)
        else:
            row.folder_id = folder_id
        await db.flush()
        return {"filename": filename, "folder_id": folder_id}

    async def prune_orphans(self, db: AsyncSession, user_id: str) -> int:
        """清掉指向已不存在文档的归属行。

        删除文档有三条路径（按文件名 / 按 MD5 / 清空全部），每条都去解析
        文件名列表容易漏。这里统一以向量库为真源：库里没有的文件，
        归属行就是垃圾。读失败时**不清理** —— 宁可留脏数据，不能把用户
        的文件夹归属全删了。
        """
        from app.rag.vector_store import VectorStoreService

        try:
            documents = await VectorStoreService().get_user_documents(user_id)
        except Exception as e:
            logger.warning(f"【知识库】清理归属失败（读向量库出错，跳过）: {e}")
            return 0

        alive = {doc.get("filename") for doc in documents}
        condition = [KBDocument.user_id == user_id]
        if alive:
            condition.append(KBDocument.filename.notin_(alive))
        removed = (await db.execute(delete(KBDocument).where(*condition))).rowcount or 0
        if removed:
            logger.info(f"【知识库】用户 {user_id} 清理了 {removed} 条失效归属")
        return int(removed)


kb_service = KBService()
