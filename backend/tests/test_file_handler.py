"""文档解析层测试（S1）

🔴 **为什么要有这个文件**：修复前`word_loader` 用 `TextLoader` 读 `.docx`
（那是ZIP 二进制），实测**返回空列表**，而上游 `processor.py` 会把它当成
「内容为空」静默跳过，用户传Word 得不到任何结果也看不到原因。

锁死的三条：
  1. 真实 .docx（python-docx 造）能读出正文；
  2. 解析失败时**抛异常并带上原因**，而不是静默返回空列表；
  3. 空正文 / 损坏文件 / 非 docx 三种情况的报错文案必须能区分。
"""

import asyncio
import zipfile

import pytest

from app.utils.file_handler import (
    SUPPORTED_KNOWLEDGE_EXTENSIONS,
    UNSUPPORTED_EXTENSIONS_HINT,
    parse_office_document,
    word_loader,
    word_loader_sync,
)


def _write_docx(path, paragraphs):
    """用 python-docx 造一个真实 .docx（ZIP + OOXML，不是假文件）"""
    import docx

    d = docx.Document()
    for text in paragraphs:
        d.add_paragraph(text)
    d.save(path)
    return path


def _write_broken_docx(path):
    """造一个扩展名对、内容彻底坏掉的文件"""
    with open(path, "wb") as f:
        f.write(b"this is definitely not a zip archive")
    return path


# ---------- 正常路径 ----------

def test_word_loader_reads_real_docx(tmp_path):
    """真实 docx 必须能读出正文 —— 这是修复前完全失效的场景"""
    path = _write_docx(tmp_path / "a.docx", ["第一段：CDN 缓存策略", "第二段：max-age 配置"])

    docs = word_loader_sync(str(path))

    assert len(docs) == 1
    assert "CDN 缓存策略" in docs[0].page_content
    assert "max-age 配置" in docs[0].page_content


def test_word_loader_is_async_equivalent(tmp_path):
    """异步入口与同步入口行为必须一致（两条路径都在生产链路上被调用）"""
    path = _write_docx(tmp_path / "b.docx", ["异步与同步结果必须相同"])

    sync_docs = word_loader_sync(str(path))
    async_docs = asyncio.run(word_loader(str(path)))

    assert len(async_docs) == len(sync_docs) == 1
    assert async_docs[0].page_content == sync_docs[0].page_content


def test_word_loader_accepts_plain_string_path(tmp_path):
    """传 str 与传 Path 都应工作 —— 调用方在两处用了不同类型"""
    path = _write_docx(tmp_path / "c.docx", ["路径类型无关"])

    assert len(word_loader_sync(str(path))) == 1


# ---------- 失败路径：必须抛异常，不能静默返回空 ----------

def test_broken_docx_raises_instead_of_returning_empty(tmp_path):
    """
    🔴 核心回归：损坏文件**必须抛异常**。
    修复前返回空列表 → 上游当成「内容为空」静默跳过 → 用户完全无感知。
    """
    path = _write_broken_docx(tmp_path / "bad.docx")

    with pytest.raises(Exception) as exc:
        word_loader_sync(str(path))

    assert "bad.docx" in str(exc.value) or "docx" in str(exc.value).lower()


def test_empty_docx_raises_with_distinct_message(tmp_path):
    """空文档（能打开但没内容）要与「文件损坏」区分开，否则无法定位问题"""
    path = _write_docx(tmp_path / "empty.docx", [])

    with pytest.raises(ValueError) as exc:
        word_loader_sync(str(path))

    assert "空" in str(exc.value)


def test_missing_file_raises_runtime_error(tmp_path):
    """文件不存在必须是 RuntimeError，且消息带上路径 —— 便于定位是哪份上传"""
    missing = str(tmp_path / "nope.docx")

    with pytest.raises(RuntimeError) as exc:
        word_loader_sync(missing)

    assert "nope.docx" in str(exc.value)


def test_non_docx_extension_rejected_before_parsing(tmp_path):
    """
    🔴 .doc（老格式）必须在**解析前**就被明确拒绝。
    python-docx 不支持二进制 .doc，若放进去会抛一个用户看不懂的异常。
    """
    fake_doc = tmp_path / "legacy.doc"
    fake_doc.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")

    with pytest.raises(ValueError) as exc:
        word_loader_sync(str(fake_doc))

    assert ".doc" in str(exc.value)
    assert UNSUPPORTED_EXTENSIONS_HINT in str(exc.value)


# ---------- 扩展名清单与提示文案 ----------

def test_docx_is_supported():
    """.docx 必须在支持清单里"""
    assert ".docx" in SUPPORTED_KNOWLEDGE_EXTENSIONS


def test_legacy_doc_is_not_in_supported_list():
    """
    🔴 .doc 已被 python-docx 方案**明确移出**支持范围，
    因此必须不在清单里 —— 否则会再次出现「配置说支持、实际跑不通」。
    """
    assert ".doc" not in SUPPORTED_KNOWLEDGE_EXTENSIONS


def test_unsupported_hint_mentions_doc():
    """给用户的提示必须点明 .doc 这个具体格式，不能只说「格式不支持」"""
    assert ".doc" in UNSUPPORTED_EXTENSIONS_HINT


# ---------- 纯函数：解析核心 ----------

def test_parse_office_document_returns_single_joined_doc(tmp_path):
    """多段应合并为一个 Document（保持 mode='single' 语义，与 md/ppt 侧一致）"""
    path = _write_docx(tmp_path / "d.docx", ["段一", "段二", "段三"])

    docs = parse_office_document(str(path))

    assert len(docs) == 1
    for expected in ("段一", "段二", "段三"):
        assert expected in docs[0].page_content


def test_parse_office_document_drops_empty_paragraphs(tmp_path):
    """空段不应在正文里留下连续空行（否则会污染切分的分隔符判断）"""
    path = _write_docx(tmp_path / "e.docx", ["有内容", "", "  ", "也有内容"])

    text = parse_office_document(str(path))[0].page_content

    assert "\n\n\n" not in text
    assert "有内容" in text


def test_docx_is_zip_container(tmp_path):
    """
    说明性测试：确认 .docx 确实是 ZIP —— 这正是TextLoader 必然失败的根因。
    若哪天这个断言失败，说明测试样本不再是合法 docx，上面的测试都失去意义。
    """
    path = _write_docx(tmp_path / "f.docx", ["x"])

    assert zipfile.is_zipfile(path)


# ---------- 调用方：DocumentProcessor 必须把原因传出去 ----------

def _bare_processor():
    """
    造一个不做任何初始化的 DocumentProcessor。

    `get_file_document_sync` 只调用模块级 loader 函数、不碰实例状态，
    因此绕过 __init__（它会去建 AsyncTextSplitter 与 Chroma 连接）既安全又精准。
    """
    from app.rag.document_handler.processor import DocumentProcessor

    return DocumentProcessor.__new__(DocumentProcessor)


def test_processor_rejects_unsupported_extension_with_reason(tmp_path):
    """
    🔴 修复前：未知扩展名走 else 分支 `return []`
    ⇒ 上游 `knowledge_service` 只能报「文件加载为空」，用户拿不到任何原因。
    现在必须抛出带具体格式说明的异常。
    """
    target = tmp_path / "legacy.doc"
    target.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")

    with pytest.raises(ValueError) as exc:
        _bare_processor().get_file_document_sync(str(target))

    assert UNSUPPORTED_EXTENSIONS_HINT in str(exc.value)


def test_processor_propagates_docx_parse_error(tmp_path):
    """
    损坏的 .docx 必须**原样把异常抛给上层**，不能就地吞掉。
    上层 `_sync_slice_file` 的 except 会把 str(e) 写进 SSE 的 error_message，
    这是用户能看到的唯一原因来源。
    """
    path = _write_broken_docx(tmp_path / "broken.docx")

    with pytest.raises(RuntimeError) as exc:
        _bare_processor().get_file_document_sync(str(path))

    assert "broken.docx" in str(exc.value)


def test_processor_returns_content_for_valid_docx(tmp_path):
    """端到端：真实 docx 经 processor 出口后仍带正文（不是只有 loader 层通）"""
    path = _write_docx(tmp_path / "ok.docx", ["处理器出口也要能读到正文"])

    docs = _bare_processor().get_file_document_sync(str(path))

    assert len(docs) == 1
    assert "处理器出口" in docs[0].page_content


def test_processor_keeps_working_for_other_formats(tmp_path):
    """
    🔴 防回归：本次只动 Office 分支，**其他格式的行为必须一字不变**。
    md 是纯文本，任何改动都不能影响它。
    """
    md = tmp_path / "note.md"
    md.write_text("# 标题\n\n正文内容", encoding="utf-8")

    docs = _bare_processor().get_file_document_sync(str(md))

    assert len(docs) >= 1
    assert "正文内容" in docs[0].page_content


def test_processor_txt_still_works(tmp_path):
    """txt 同样必须不受影响（它走 TextLoader，我们没动它）"""
    txt = tmp_path / "a.txt"
    txt.write_text("纯文本内容", encoding="utf-8")

    docs = _bare_processor().get_file_document_sync(str(txt))

    assert len(docs) >= 1
    assert "纯文本内容" in docs[0].page_content
