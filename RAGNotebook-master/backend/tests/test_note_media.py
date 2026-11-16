"""笔记附件（图片 / 文件上传与解析）的单元测试。

不打数据库、不起 HTTP：只测纯函数与校验规则 ——
这几条一旦错了，后果是「上传成功但正文炸掉」，从界面上看不出来。
"""

import io
import os

import pytest
from fastapi import HTTPException
from PIL import Image

from app.router import note_media_router as media
from app.utils import attachment_io
from app.utils.input_sanitizer import sanitize_content


def _png_bytes(size=(20, 10)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, format="PNG")
    return buf.getvalue()


# ── 图片校验 ──────────────────────────────────────────────────────────

def test_真图片能取到尺寸():
    assert media._validate_image(_png_bytes((32, 18))) == (32, 18)


def test_改名的假图片被拒():
    """只看扩展名不够：把任意字节改名成 .png 一样能传上来。"""
    with pytest.raises(HTTPException) as e:
        media._validate_image(b"definitely not an image")
    assert e.value.status_code == 415


def test_空文件被拒():
    with pytest.raises(HTTPException):
        media._validate_image(b"")


# ── 扩展名白名单 ──────────────────────────────────────────────────────

def test_允许的扩展名返回小写():
    assert attachment_io.safe_ext("报告.PDF", attachment_io.FILE_EXTS) == ".pdf"
    assert attachment_io.safe_ext("截图.PNG", media.IMAGE_EXTS) == ".png"


def test_不在白名单的扩展名被拒():
    with pytest.raises(HTTPException) as e:
        attachment_io.safe_ext("evil.exe", attachment_io.FILE_EXTS)
    assert e.value.status_code == 415


def test_无扩展名被拒():
    with pytest.raises(HTTPException):
        attachment_io.safe_ext("README", attachment_io.FILE_EXTS)


# ── 路径穿越 ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["../.env", "..\\..\\main.py", "a/b.txt", ""])
def test_路径穿越一律拒绝(name):
    with pytest.raises(HTTPException):
        attachment_io.resolve_uploaded(name)


def test_正常文件名但文件不存在时返回404(tmp_path, monkeypatch):
    monkeypatch.setattr(attachment_io, "NOTE_FILE_DIR", str(tmp_path))
    with pytest.raises(HTTPException) as e:
        attachment_io.resolve_uploaded("missing.txt")
    assert e.value.status_code == 404


def test_已上传文件能解析出路径(tmp_path, monkeypatch):
    monkeypatch.setattr(attachment_io, "NOTE_FILE_DIR", str(tmp_path))
    p = tmp_path / "note.txt"
    p.write_text("内容", encoding="utf-8")
    assert os.path.samefile(attachment_io.resolve_uploaded("note.txt"), p)


# ── 向量化前的图片清洗 ────────────────────────────────────────────────

def test_markdown图片换成描述并丢掉路径():
    md = "见下图：\n\n![三层架构图：客户端→FastAPI→MySQL](/media/note/img/a1b2.png)\n\n后面还有字。"
    out = sanitize_content(md)

    assert "a1b2.png" not in out, "文件路径对检索没有信息量，必须丢掉"
    assert "[图片：三层架构图：客户端→FastAPI→MySQL]" in out
    assert "后面还有字" in out


def test_无alt的图片降级为占位():
    assert sanitize_content("![](/media/note/img/x.png)") == "[图片]"


def test_html图片也处理():
    out = sanitize_content('<p><img src="/media/note/img/x.png" alt="报错截图" /></p>')
    assert "x.png" not in out
    assert "[图片：报错截图]" in out


def test_正文没有图片时不动():
    text = "普通正文，讲的是 Redis 缓存穿透与布隆过滤器。"
    assert sanitize_content(text) == text


def test_行内代码里的图片语法也会被替换():
    """这是**有意的**取舍：清洗只作用于送进向量的副本，不改库里的正文。

    为了在处理行内代码/围栏代码块时区分上下文，得引一个 Markdown 解析器；
    而代价只是「代码示例里的 ![](...) 在检索时变成 [图片：…]」，
    对真实代码的影响远小于引入解析器的复杂度。
    """
    out = sanitize_content("写法是 `![alt](url)`，注意方括号。")
    assert "[图片：alt]" in out
