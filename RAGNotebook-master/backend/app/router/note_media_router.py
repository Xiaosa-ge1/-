"""笔记附件路由 —— 图片上传、文件上传、文档解析。

为什么单独一个模块而不是塞进 `note_router.py`：
后者已经 660+ 行，再混进文件 IO 会更难定位。这里的三个接口只服务编辑器，
和笔记 CRUD 没有共享状态。

🔴 **所有附件都落盘，正文里只存 URL**：
`notes.content` 是 MySQL 的 TEXT（64KB，中文约 2 万字），
把图片 base64 塞进正文会直接写库失败。见 `_migrate_content_mediumtext`。
"""

from __future__ import annotations

import asyncio
import io
import os

from fastapi import Depends, File, HTTPException, UploadFile
from fastapi.routing import APIRouter
from pydantic import BaseModel
from shortuuid import uuid as short_uuid

from app.core.logger_handler import logger
from app.core.success_response import success_response
from app.utils.auth_utils import get_current_user_id
from app.utils.file_handler import (
    markdown_loader,
    pdf_loader,
    ppt_loader,
    txt_loader,
    word_loader,
)

note_media_router = APIRouter(prefix="/note", tags=["note-media"])

# backend/media —— 和 main.py 的 StaticFiles 挂载、user.py 的头像目录保持一致
MEDIA_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "media")
IMAGE_DIR = os.path.join(MEDIA_ROOT, "note", "img")
FILE_DIR = os.path.join(MEDIA_ROOT, "note", "files")

IMAGE_MAX_BYTES = 10 * 1024 * 1024      # 10MB，截图量级足够
FILE_MAX_BYTES = 30 * 1024 * 1024       # 30MB，再大请走知识库
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
FILE_EXTS = {".pdf", ".docx", ".pptx", ".md", ".txt"}

# 解析后最多插这么多字。定 2 万字而不是无上限，是因为：
# ① 再长用户也不会读，② 切块 + 向量化的成本按字数线性涨，
# ③ 极长的笔记在移动端列表里会拖慢渲染。
MAX_EXTRACT_CHARS = 20000


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _safe_ext(filename: str, allowed: set[str]) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in allowed:
        raise HTTPException(
            status_code=415,
            detail=f"不支持的文件类型 {ext or '（无扩展名）'}，可用：{'、'.join(sorted(allowed))}",
        )
    return ext


def _validate_image(content: bytes) -> tuple[int, int]:
    """用 Pillow 真正解码一遍，确认是图片。

    🔴 不能只看扩展名：把 .exe 改名成 .png 一样能传上来，
    之后 `<img src>` 就会让浏览器去解析一个非图片文件。
    用 Pillow 打开并读取尺寸——能解出尺寸才算图片。
    """
    from PIL import Image

    try:
        with Image.open(io.BytesIO(content)) as img:
            img.verify()          # 校验结构完整性（会消耗流，之后要重新打开）
        with Image.open(io.BytesIO(content)) as img:
            return img.size
    except Exception as e:
        raise HTTPException(status_code=415, detail=f"不是有效的图片文件：{e}") from e


@note_media_router.post("/upload/image")
async def upload_note_image(
    file: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id),
):
    """上传一张笔记图片，返回可直接写进 Markdown 的 URL 和视觉描述。

    🔴 描述是**同步生成**的（约 1~2 秒）：alt 文本必须在插入编辑器的那一刻就有，
    否则图片进了正文、描述永远补不上，模型检索时只看到一串文件名。
    超时或失败时 alt 退化为原文件名，不阻塞插入。
    """
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="文件为空")
    if len(content) > IMAGE_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"图片不能超过 {IMAGE_MAX_BYTES // 1024 // 1024}MB",
        )

    ext = _safe_ext(file.filename or ".png", IMAGE_EXTS)
    width, height = _validate_image(content)

    _ensure_dir(IMAGE_DIR)
    name = short_uuid() + ext
    path = os.path.join(IMAGE_DIR, name)
    with open(path, "wb") as f:
        f.write(content)

    url = f"/media/note/img/{name}"
    alt = ""
    try:
        from app.utils.vision_service import VisionService

        alt = await asyncio.wait_for(VisionService().describe_image(path), timeout=15)
    except (TimeoutError, asyncio.TimeoutError):
        logger.warning(f"【笔记图片】视觉描述超时，降级为文件名 name={name}")
    except Exception as e:
        logger.error(f"【笔记图片】视觉描述失败 name={name}: {e}")

    alt = (alt or "").strip().replace("\n", " ")[:120] or os.path.splitext(file.filename or "")[0]
    logger.info(f"【笔记图片】已保存 name={name} size={len(content)} {width}x{height} alt={alt[:30]!r}")

    return success_response(data={
        "url": url,
        "name": name,
        "size": len(content),
        "width": width,
        "height": height,
        "alt": alt,
    })


@note_media_router.post("/upload/file")
async def upload_note_file(
    file: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id),
):
    """上传附件原文件，返回下载链接。

    只落盘、不解析 —— 解析是另一个显式动作（`/note/extract`），
    因为用户可能只想把文件挂在笔记里，不想让正文被几页 PDF 塞满。
    """
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="文件为空")
    if len(content) > FILE_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"文件不能超过 {FILE_MAX_BYTES // 1024 // 1024}MB，更大的请上传到知识库",
        )

    ext = _safe_ext(file.filename or "", FILE_EXTS)

    _ensure_dir(FILE_DIR)
    name = short_uuid() + ext
    path = os.path.join(FILE_DIR, name)
    with open(path, "wb") as f:
        f.write(content)

    display = os.path.basename(file.filename or f"附件{ext}")
    logger.info(f"【笔记附件】已保存 name={name} size={len(content)} 原名={display!r}")

    return success_response(data={
        "url": f"/media/note/files/{name}",
        "name": name,
        "filename": display,
        "size": len(content),
        "ext": ext,
    })


class ExtractRequest(BaseModel):
    """按上传时返回的 name 取解析结果，不用再传一次文件。"""

    name: str
    max_chars: int = MAX_EXTRACT_CHARS


def _resolve_uploaded(name: str) -> str:
    """把 name 还原成磁盘路径，并挡住路径穿越。"""
    base = os.path.basename(name)
    if base != name or not base:
        raise HTTPException(status_code=400, detail="非法的文件名")
    path = os.path.join(FILE_DIR, base)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="文件不存在或已被清理")
    return path


async def _load_documents(path: str, ext: str) -> list:
    if ext == ".pdf":
        return await pdf_loader(path)
    if ext == ".docx":
        return await word_loader(path)
    if ext == ".pptx":
        return await ppt_loader(path)
    if ext == ".md":
        return await markdown_loader(path)
    return await txt_loader(path)


@note_media_router.post("/extract")
async def extract_note_file(
    payload: ExtractRequest,
    user_id: str = Depends(get_current_user_id),
):
    """把已上传的附件解析成纯文本，供「插入正文」使用。

    返回的是**纯文本而不是 Markdown**：现有 loader 只给得到文字，
    硬造 `##` 标题会把正文层级搞乱（PDF 里的一级标题和笔记标题不是一回事）。
    段落之间保留空行，前端按段落插入即可。
    """
    path = _resolve_uploaded(payload.name)
    ext = os.path.splitext(path)[1].lower()

    limit = max(500, min(payload.max_chars or MAX_EXTRACT_CHARS, MAX_EXTRACT_CHARS))
    try:
        documents = await _load_documents(path, ext)
    except Exception as e:
        logger.error(f"【笔记附件】解析失败 name={payload.name}: {e}")
        raise HTTPException(status_code=422, detail=f"解析失败：{e}") from e

    text = "\n\n".join((doc.page_content or "").strip() for doc in documents if doc.page_content)
    text = text.replace("\x00", "").strip()

    if not text:
        return success_response(data={
            "text": "", "chars": 0, "truncated": False,
            "message": "这个文件里没有可提取的文字（可能是扫描件或纯图片）",
        })

    truncated = len(text) > limit
    text = text[:limit]

    logger.info(f"【笔记附件】解析完成 name={payload.name} 字数={len(text)} 截断={truncated}")
    return success_response(data={
        "text": text,
        "chars": len(text),
        "truncated": truncated,
        "message": f"已提取 {len(text)} 字" + ("（超出部分已截断）" if truncated else ""),
    })


@note_media_router.get("/upload/limits")
async def upload_limits():
    """前端用它渲染「最多 10MB」「支持这些格式」，避免两边各写一份常量。"""
    return success_response(data={
        "image_max_bytes": IMAGE_MAX_BYTES,
        "file_max_bytes": FILE_MAX_BYTES,
        "image_exts": sorted(IMAGE_EXTS),
        "file_exts": sorted(FILE_EXTS),
        "max_extract_chars": MAX_EXTRACT_CHARS,
    })
