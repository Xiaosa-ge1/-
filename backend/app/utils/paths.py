"""进程内唯一的媒体目录来源。

🔴 为什么必须只有一份（2026-11-16）：
`backend/media` 此前在三个地方各自推导 —— `main.py` 的 StaticFiles 挂载、
`router/user.py` 的头像上传、`router/note_media_router.py` 的笔记附件 ——
三处都靠「从 __file__ 往上数几层 dirname」猜。层级或打包形态一变，
三处就会指向不同目录，症状是「文件传上去了，但 /media/... 打不开」，
而且只在打包后复现，本地怎么试都正常。

统一从这里取，新增媒体类型时也只加一行。
"""

import os

from app.utils.path_tool import get_abstract_path

#: backend/media —— 所有用户上传物的根
MEDIA_ROOT = get_abstract_path("media")

#: 头像，对外 URL 是 /media/img/<name>
AVATAR_DIR = os.path.join(MEDIA_ROOT, "img")

#: 笔记正文里的插图，对外 URL 是 /media/note/img/<name>
NOTE_IMAGE_DIR = os.path.join(MEDIA_ROOT, "note", "img")

#: 笔记附件原文件与对话里的「资料」，对外 URL 是 /media/note/files/<name>
NOTE_FILE_DIR = os.path.join(MEDIA_ROOT, "note", "files")


def ensure_dir(path: str) -> str:
    """确保目录存在并返回它（上传路径每次都要先建目录）。"""
    os.makedirs(path, exist_ok=True)
    return path
