import os

from fastapi import Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.routing import APIRouter
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import rate_limit
from app.core.success_response import success_response
from app.db.db_config import get_db
from app.schemas.models import (
    DocumentChunksResponse,
    KnowledgeDocMove,
    KnowledgeDocumentDetail,
    KnowledgeDocUpdate,
    KnowledgeFolderCreate,
    KnowledgeFolderUpdate,
    KnowledgeListResponse,
    KnowledgeTreeResponse,
    KnowledgeWebCreate,
    MD5ListResponse,
    MD5Record,
)
from app.services.kb_service import kb_service
from app.services.knowledge_service import KnowledgeService, get_knowledge_service
from app.services.web_capture_service import web_capture_service
from app.utils.auth_utils import get_current_user_id

# 图片相关工具：定位存储目录，构建文件路径
from app.utils.image_extractor import get_image_storage_dir

knowledge_router = APIRouter(prefix="/knowledge", tags=["knowledge"])


@knowledge_router.post("/add/single")
async def add_vector_single(
        file: UploadFile = File(...),
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        _: None = Depends(rate_limit(limit=5, window=60))
):
    """上传文件，将文件保存到向量数据库，仅支持TXT和PDF"""
    filename = await knowledge_service.handle_add_vector_single(file, user_id)
    return success_response(message=f"文件 {filename} 已成功上传并存储到向量数据库")


@knowledge_router.post("/add/multiple")
async def add_vector_multiple(
        files: list[UploadFile] = File(..., description="要上传的文件列表，仅支持PDF和TXT格式"),
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        _: None = Depends(rate_limit(limit=3, window=60))
):
    """上传多个文件，将文件保存到向量数据库，仅支持TXT和PDF"""
    filenames = await knowledge_service.handle_add_vector_multiple(files, user_id)
    return success_response(message=f"文件 {filenames} 已成功上传并存储到向量数据库")


@knowledge_router.post("/add/multiple/stream")
async def add_vector_multiple_stream(
        files: list[UploadFile] = File(..., description="要上传的文件列表，仅支持PDF、TXT、MD、PPTX、DOCX格式"),
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        _: None = Depends(rate_limit(limit=3, window=60))
):
    """上传多个文件，流式返回处理进度，仅支持TXT、PDF、MD、PPTX、DOCX"""
    return StreamingResponse(
        knowledge_service.handle_add_vector_multiple_stream(files, user_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "Access-Control-Allow-Origin": "*"
        }
    )


@knowledge_router.delete("/clean")
async def clean_user_vectors(
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        db: AsyncSession = Depends(get_db)
):
    """删除用户上传的所有向量"""
    await knowledge_service.clean_user_upload(user_id)
    # 文档没了，文件夹归属也得跟着清 —— 否则左栏会出现指向空气的计数
    await kb_service.prune_orphans(db, user_id)
    return success_response(message="已成功删除用户上传的所有向量")


@knowledge_router.delete("/md5/clear")
async def clear_user_md5(
        delete_documents: bool = True,
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        db: AsyncSession = Depends(get_db)
):
    """
    清空用户的MD5记录
    :param delete_documents: 是否同时删除知识库文档（默认True）
    """
    await knowledge_service.handle_clear_user_md5(user_id, delete_documents)
    # 只清 MD5 记录时文档还在，prune 会把它们保留下来（以向量库为真源）
    await kb_service.prune_orphans(db, user_id)
    if delete_documents:
        return success_response(message="已成功清空用户的MD5记录和知识库文档")
    else:
        return success_response(message="已成功清空用户的MD5记录（保留知识库文档）")


@knowledge_router.delete("/md5/delete/{md5_value}")
async def delete_single_md5(
        md5_value: str,
        delete_documents: bool = True,
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        db: AsyncSession = Depends(get_db)
):
    """
    删除单个MD5记录及其对应的知识库内容
    :param md5_value: 要删除的MD5值
    :param delete_documents: 是否同时删除知识库文档（默认True）
    """
    success = await knowledge_service.handle_delete_single_md5(user_id, md5_value, delete_documents)
    if success:
        await kb_service.prune_orphans(db, user_id)
        if delete_documents:
            return success_response(message=f"已成功删除MD5记录 {md5_value} 及其对应的知识库文档")
        else:
            return success_response(message=f"已成功删除MD5记录 {md5_value}（保留知识库文档）")
    else:
        raise HTTPException(status_code=404, detail=f"MD5记录 {md5_value} 不存在")


@knowledge_router.delete("/delete/filename")
async def delete_by_filename(
        filename: str,
        delete_documents: bool = True,
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        db: AsyncSession = Depends(get_db)
):
    """
    通过文件名删除MD5记录及其对应的知识库文档
    :param filename: 要删除的文件名
    :param delete_documents: 是否同时删除知识库文档（默认True）
    """
    success = await knowledge_service.handle_delete_by_filename(user_id, filename, delete_documents)
    if success:
        await kb_service.prune_orphans(db, user_id)
        if delete_documents:
            return success_response(message=f"已成功删除文件 {filename} 的MD5记录及其对应的知识库文档")
        else:
            return success_response(message=f"已成功删除文件 {filename} 的MD5记录（保留知识库文档）")
    else:
        raise HTTPException(status_code=404, detail=f"文件 {filename} 不存在")


@knowledge_router.get("/md5/list", response_model=MD5ListResponse)
async def get_all_md5_records(
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        _: None = Depends(rate_limit(limit=10, window=60))
):
    """获取用户的所有MD5记录"""
    records = await knowledge_service.handle_get_all_md5_records(user_id)
    return success_response(data=MD5ListResponse(
        records=records,
        total_count=len(records)
    ))


@knowledge_router.get("/md5/{md5_value}", response_model=MD5Record)
async def get_md5_info(
        md5_value: str,
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        _: None = Depends(rate_limit(limit=10, window=60))
):
    """
    获取MD5对应的文档信息
    :param md5_value: MD5值
    """
    md5_info = await knowledge_service.handle_get_md5_info(user_id, md5_value)
    if md5_info:
        return success_response(data=md5_info)
    else:
        raise HTTPException(status_code=404, detail=f"MD5记录 {md5_value} 不存在")


@knowledge_router.get("/list", response_model=KnowledgeListResponse)
async def get_user_knowledge_list(
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        _: None = Depends(rate_limit(limit=10, window=60))
):
    """获取用户的知识库文档列表"""
    documents = await knowledge_service.handle_get_user_knowledge(user_id)
    return success_response(data=KnowledgeListResponse(
        documents=documents,
        total_count=len(documents)
    ))


@knowledge_router.post("/web")
async def save_web_page(
        payload: KnowledgeWebCreate,
        user_id: str = Depends(get_current_user_id),
        db: AsyncSession = Depends(get_db),
        _: None = Depends(rate_limit(limit=5, window=60))
):
    """把网页存进知识库：抓正文 → 建索引 → 记来源。

    同一 URL 再次保存会覆盖旧切片（先抓取成功才删，抓取失败不动旧数据）。
    """
    try:
        data = await web_capture_service.save_web_page(
            db,
            user_id,
            url=payload.url,
            title=payload.title,
            text=payload.text,
            folder_id=payload.folder_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 —— 抓取侧的错误统一给 502
        raise HTTPException(status_code=502, detail=f"网页保存失败：{exc}") from exc

    return success_response(
        message=f"已存入知识库：{data['filename']}",
        data=data,
    )


@knowledge_router.get("/tree", response_model=KnowledgeTreeResponse)
async def get_knowledge_tree(
        user_id: str = Depends(get_current_user_id),
        db: AsyncSession = Depends(get_db),
        _: None = Depends(rate_limit(limit=60, window=60))
):
    """左栏一次取全：文件夹树 + 文档归属 + 未分类数。

    替代 `/list` 作为新版知识库页的数据源。老接口保留，其它调用方不受影响。
    """
    return success_response(data=await kb_service.get_tree(db, user_id))


@knowledge_router.post("/folders")
async def create_knowledge_folder(
        payload: KnowledgeFolderCreate,
        user_id: str = Depends(get_current_user_id),
        db: AsyncSession = Depends(get_db)
):
    """新建文件夹；`parent_id` 为空时建在根下。"""
    folder = await kb_service.create_folder(db, user_id, payload.name, payload.parent_id)
    return success_response(data=folder, message=f"已建文件夹「{folder['name']}」")


@knowledge_router.put("/folders/{folder_id}")
async def update_knowledge_folder(
        folder_id: str,
        payload: KnowledgeFolderUpdate,
        user_id: str = Depends(get_current_user_id),
        db: AsyncSession = Depends(get_db)
):
    """改名或换父夹。`parent_id` 显式传 null 表示移到根下。"""
    folder = await kb_service.update_folder(
        db,
        user_id,
        folder_id,
        name=payload.name,
        parent_id=payload.parent_id,
        move_parent="parent_id" in payload.model_fields_set,
    )
    return success_response(data=folder)


@knowledge_router.delete("/folders/{folder_id}")
async def delete_knowledge_folder(
        folder_id: str,
        user_id: str = Depends(get_current_user_id),
        db: AsyncSession = Depends(get_db)
):
    """删文件夹（含子夹）。**文档不会删**，一律退回未分类。"""
    result = await kb_service.delete_folder(db, user_id, folder_id)
    return success_response(
        data=result,
        message=f"已删除 {result['deleted_folders']} 个文件夹，{result['moved_documents']} 篇文档退回未分类"
    )


@knowledge_router.post("/document/folder")
async def move_knowledge_document(
        payload: KnowledgeDocMove,
        user_id: str = Depends(get_current_user_id),
        db: AsyncSession = Depends(get_db)
):
    """把文档移进文件夹；`folder_id` 为空表示退回未分类。"""
    result = await kb_service.move_document(db, user_id, payload.filename, payload.folder_id)
    return success_response(data=result)


@knowledge_router.put("/document")
async def update_knowledge_document(
        payload: KnowledgeDocUpdate,
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        _: None = Depends(rate_limit(limit=5, window=60))
):
    """编辑文档正文，整篇重新切分并重建向量（2026-11-29）。

    限流比上传更松一点（5 次/分钟）：改错字可能连改两三次，
    但也不能让人拿这个接口当批量重灌用。
    """
    result = await knowledge_service.handle_update_document(
        user_id, payload.filename, payload.content
    )
    return success_response(message=f"已重新注入 {result['chunk_count']} 个切片", data=result)


@knowledge_router.get("/detail", response_model=KnowledgeDocumentDetail)
async def get_document_detail(
        filename: str,
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        _: None = Depends(rate_limit(limit=10, window=60))
):
    """获取文档详情内容"""
    document = await knowledge_service.handle_get_document_detail(user_id, filename)
    return success_response(data=document)


@knowledge_router.get("/chunks", response_model=DocumentChunksResponse)
async def get_document_chunks(
        filename: str,
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        _: None = Depends(rate_limit(limit=10, window=60))
):
    """获取文档切片信息"""
    chunks = await knowledge_service.handle_get_document_chunks(user_id, filename)
    return success_response(data=chunks)


# 图片服务端点：提供 PDF 中提取的原始图片的访问入口。
# 图片本身存储在服务器文件系统中，不直接对外暴露路径，而是通过此 API 做鉴权后返回。
# 这对安全性很重要——用户必须持有有效 JWT token 才能访问自己的图片。
@knowledge_router.get("/image/{md5}/{filename}")
async def serve_knowledge_image(
        md5: str,
        filename: str,
        user_id: str = Depends(get_current_user_id),
):
    """
    返回PDF中提取的原始图片（需JWT鉴权）
    图片存储在 data/extracted_images/{user_id}/{md5}/{filename}
    """
    image_dir = get_image_storage_dir(user_id, md5)
    image_path = os.path.join(image_dir, filename)

    if not os.path.exists(image_path):
        raise HTTPException(status_code=404, detail="图片不存在")

    # 根据文件扩展名设置正确的 Content-Type，确保浏览器正确渲染图片
    ext = os.path.splitext(filename)[1].lower()
    media_type_map = {
        '.png': 'image/png',
        '.jpg': 'image/jpeg',
        '.jpeg': 'image/jpeg',
        '.tiff': 'image/tiff',
        '.tif': 'image/tiff',
        '.bmp': 'image/bmp',
        '.gif': 'image/gif',
        '.webp': 'image/webp',
    }
    media_type = media_type_map.get(ext, 'application/octet-stream')
    return FileResponse(image_path, media_type=media_type)


# 批量图片获取接口：一次性拿到某个文档的所有图片，前端缓存后按需展示。
# 使用 base64 编码嵌入 JSON 中，减少前端的 HTTP 请求次数（尤其适合移动端）。
@knowledge_router.get("/images/all/{md5}")
async def serve_batch_images(
        md5: str,
        user_id: str = Depends(get_current_user_id),
        knowledge_service: KnowledgeService = Depends(get_knowledge_service),
        _: None = Depends(rate_limit(limit=10, window=60))
):
    """返回指定PDF的所有图片（单次请求，JSON + base64）"""
    result = await knowledge_service.handle_get_batch_images(user_id, md5)
    return success_response(data=result)
