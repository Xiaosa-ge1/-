"""已落盘附件的公共读取入口。

「编辑器里插入附件」和「对话里附一份资料」用的**是同一批文件**
（`media/note/files/`），两边都要做同样三件事：

  ① 扩展名白名单校验
  ② 把前端传来的 `name` 还原成磁盘路径，并挡住路径穿越
  ③ 按扩展名分派到对应 loader

此前这三件事住在 `router/note_media_router.py` 里，`services/chat_context_service.py`
为了复用而反向 import 了它的两个私有函数（`_resolve_uploaded` / `_load_documents`）。
service 依赖 router 方向是反的：一个 service 只是要读文件，却因此把 APIRouter、
FastAPI 依赖整条链拉进了自己的 import 图，router 一改签名就断。

下沉到这里之后，router 和 service 都只依赖 utils，谁也不认识谁。

⚠️ 这里刻意抛 `HTTPException`：白名单/穿越/找不到 本来就是 HTTP 语义（415/400/404），
   router 直接透传即可。若将来要复用到非 HTTP 场景，再在外面包一层转换。
"""

import os

from fastapi import HTTPException

from app.utils.file_handler import (
    markdown_loader,
    pdf_loader,
    ppt_loader,
    txt_loader,
    word_loader,
)
from app.utils.paths import NOTE_FILE_DIR

#: 允许作为笔记附件落盘、并被解析的类型
FILE_EXTS = {".pdf", ".docx", ".pptx", ".md", ".txt"}


def safe_ext(filename: str, allowed: set[str]) -> str:
    """校验扩展名，不在白名单里就 415。

    只认扩展名不够（.exe 改名成 .pdf 一样能传），但它挡的是「明显用错入口」；
    内容层面的校验由各 loader 自己负责，图片另有 Pillow 实际解码。
    """
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in allowed:
        raise HTTPException(
            status_code=415,
            detail=f"不支持的文件类型 {ext or '（无扩展名）'}，可用：{'、'.join(sorted(allowed))}",
        )
    return ext


def resolve_uploaded(name: str) -> str:
    """把 name 还原成磁盘路径，并挡住路径穿越。

    `os.path.basename` 对比原文：任何带目录成分的输入（`../../etc/passwd`、
    `a/b.pdf`）都会在 basename 后与原串不等，直接拒绝。
    """
    base = os.path.basename(name)
    if base != name or not base:
        raise HTTPException(status_code=400, detail="非法的文件名")
    path = os.path.join(NOTE_FILE_DIR, base)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="文件不存在或已被清理")
    return path


async def load_documents(path: str, ext: str) -> list:
    """按扩展名分派到对应 loader，返回 LangChain Document 列表。"""
    if ext == ".pdf":
        return await pdf_loader(path)
    if ext == ".docx":
        return await word_loader(path)
    if ext == ".pptx":
        return await ppt_loader(path)
    if ext == ".md":
        return await markdown_loader(path)
    return await txt_loader(path)
