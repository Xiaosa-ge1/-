import asyncio
import hashlib
import os
import sys

import aiofiles
from langchain_community.document_loaders import (
    PyPDFLoader,
    TextLoader,
    UnstructuredMarkdownLoader,
    UnstructuredPDFLoader,
    UnstructuredPowerPointLoader,
)
from langchain_core.documents import Document

from app.core.logger_handler import logger
from app.utils.path_tool import get_abstract_path

# ---- Office 文档解析（.docx）----
#
# 🔴 **历史 bug 与其根因**：`word_loader` 曾用 `TextLoader(encoding='utf-8')` 读 .docx。
# 但 .docx 是 **ZIP + OOXML**（可用 `zipfile.is_zipfile` 验证），不是纯文本 ——
# 于是解码必然失败，`word_loader` 返回空列表，
# 而上游 `DocumentProcessor` 把空列表当成「文件内容为空」**静默跳过**，
# 用户上传 Word 后既搜不到、也看不到任何原因。
#
# 现在改用 `python-docx`（依赖已在环境中，见 requirements 的 python-docx）。
#
#🔴 **为什么失败要抛异常而不是返回空列表**：
# 空列表无法区分「文件损坏」/「格式不支持」/「文档本身没有文字」三种完全不同的情况，
# 而上游对它们的处理是一样的（跳过 + 报一句「内容为空」）⇒ 用户拿不到任何有用信息。
# 抛异常后，`processor.py` 的 except 分支会把 `str(e)` 原样送进 `error_message`，
# 用户至少知道**为什么**失败。

#: 知识库当前**实际可用**的扩展名。由 `chroma.yaml: allow_knowledge_file_types` 驱动，
#: 两者必须一致 —— 配置说支持而实际跑不通是最难排查的一类问题。
#: ⚠️ `.doc`（Word 97-2003 二进制格式）**不在内**：`python-docx` 只支持 .docx，
#:硬塞会抛出让用户看不懂的异常，因此明确移出支持范围。
SUPPORTED_KNOWLEDGE_EXTENSIONS = frozenset({".txt", ".pdf", ".md", ".pptx", ".docx"})

#: 命中不支持格式时给用户看的提示。必须**点名具体格式**，
#: 只说「格式不支持」等于让用户自己猜。
UNSUPPORTED_EXTENSIONS_HINT = (
    "检测到 .doc（Word 97-2003）格式，暂不支持。请另存为 .docx（Word 2016 及以上默认格式）后重试。"
)


class UnsupportedKnowledgeFileTypeError(ValueError):
    """知识库文件类型不受支持。

    🔴 单独一个类型而不是直接用 ValueError，理由有二：
    1. 调用方可以只捕获这一类（文件类型问题）而放过真正的解析失败（文件损坏），
       两者对用户的建议完全不同；
    2. 测试可以精确断言「不支持格式」这一条路径，而不被其它ValueError 误命中。

    继承 ValueError 是为了保持向后兼容 —— 既有调用方若已按 ValueError 捕获也不会被打断。
    """

    def __init__(self, file_path: str):
        extension = os.path.splitext(file_path)[1].lower()
        self.file_path = file_path
        self.extension = extension
        super().__init__(
            f"【知识库】不支持的文件格式：{extension or '（无扩展名）'}"
            f"（{os.path.basename(file_path)}）。"
            f"{UNSUPPORTED_EXTENSIONS_HINT}"
            f"当前支持：{'、'.join(sorted(SUPPORTED_KNOWLEDGE_EXTENSIONS))}"
        )


class FontBBoxStreamFilter:
    def __init__(self, stream):
        self.stream = stream

    def write(self, data):
        if 'FontBBox from font descriptor' not in data:
            self.stream.write(data)

    def flush(self):
        self.stream.flush()

sys.stderr = FontBBoxStreamFilter(sys.stderr)

async def get_file_md5_hex(file_path: str) -> str:
    """获取文件的md5值"""
    # 处理路径，确保使用绝对路径
    abs_file_path = get_abstract_path(file_path) if not os.path.isabs(file_path) else file_path

    if not os.path.exists(abs_file_path):
        logger.error(f"【md5计算】文件路径 {abs_file_path} 不存在")
        return ""

    if not os.path.isfile(abs_file_path):
        logger.error(f"【md5计算】文件路径 {abs_file_path} 不是文件")
        return ""

    md5_object = hashlib.md5()
    chunk_size = 1024
    try:
        async with aiofiles.open(abs_file_path, "rb") as f:
            while chunk := await f.read(chunk_size):
                md5_object.update(chunk)
    except Exception as e:
        logger.error(f"【md5计算】读取文件 {abs_file_path} 时出错: {e}")
        return ""

    return md5_object.hexdigest()

async def listdir_allowed_type(path: str, allowed_types: tuple[str]) -> tuple:
    """
    获取指定目录下所有允许的文件类型
    :param path: 目录路径
    :param allowed_types: 允许的文件类型元组
    :return: 符合条件的文件路径列表
    """
    # 处理路径，确保使用绝对路径
    abs_path = get_abstract_path(path) if not os.path.isabs(path) else path

    if not os.path.exists(abs_path):
        logger.error(f"【文件列表】目录路径 {abs_path} 不存在")
        return ()

    if not os.path.isdir(abs_path):
        logger.error(f"【文件列表】目录路径 {abs_path} 不是目录")
        return ()

    file_list = []
    for f in await asyncio.to_thread(os.listdir, abs_path):
        if f.endswith(allowed_types):
            file_path = os.path.join(abs_path, f)
            file_list.append(file_path)

    return tuple(file_list)



async def pdf_loader(file_path: str, password: str = None) -> list[Document]:
    """
    加载PDF文件内容（支持包含图片和文字的混合PDF）
    :param file_path: PDF文件路径
    :param password: PDF密码（如果有）
    :return: PDF文件内容
    """
    abs_file_path = get_abstract_path(file_path) if not os.path.isabs(file_path) else file_path

    if password:
        loader = PyPDFLoader(abs_file_path, password=password)
        return await asyncio.to_thread(loader.load)

    try:
        loader = UnstructuredPDFLoader(abs_file_path)
        docs = await asyncio.to_thread(loader.load)
        if docs and any(len(doc.page_content.strip()) > 0 for doc in docs):
            return docs
    except Exception as e:
        logger.warning(f"【PDF加载】UnstructuredPDFLoader失败，尝试PyPDFLoader: {e}")

    loader = PyPDFLoader(abs_file_path)
    return await asyncio.to_thread(loader.load)


async def txt_loader(file_path: str) -> list[Document]:
    """
    加载TXT文件内容
    :param file_path: TXT文件路径
    :return: TXT文件内容
    """
    # 处理路径，确保使用绝对路径
    abs_file_path = get_abstract_path(file_path) if not os.path.isabs(file_path) else file_path

    # 使用不同的编码加载文件
    encodings = ['utf-8', 'gbk']
    for encoding in encodings:
        try:
            loader = TextLoader(abs_file_path, encoding=encoding)
            return await asyncio.to_thread(loader.load)
        except Exception as e:
            logger.error(f"【文本文件加载】使用编码 {encoding} 加载文件 {abs_file_path} 时出错: {e}")
            continue
    # 所有编码都失败，返回空列表
    return []

def parse_office_document(file_path: str) -> list[Document]:
    """解析 Office 文档（当前支持 .docx），返回单文档列表。

    合并为一个 Document（`mode='single'` 语义）—— 与同文件里的
    `markdown_loader` / `ppt_loader` 保持一致，调用方无需区分。

    🔴 **失败一律抛异常，不返回空列表**。三种失败必须能被区分开：

    ========== ==========================================================
    异常类型含义
    ========== ==========================================================
    ValueError 文件为空 / 扩展名不受支持 / 文档里没有任何文字
    RuntimeError 文件不存在
    Exception其它（文件损坏、缺依赖等），原样抛出并保留原因
    ========== ==========================================================

    :param file_path: .docx 文件路径（相对路径按项目根解析）
    :return: 长度为 1 的列表；内容为空时抛 ValueError
    """
    abs_file_path = get_abstract_path(file_path) if not os.path.isabs(file_path) else file_path

    extension = os.path.splitext(abs_file_path)[1].lower()
    if extension != ".docx":
        raise UnsupportedKnowledgeFileTypeError(abs_file_path)

    if not os.path.exists(abs_file_path):
        raise RuntimeError(f"【WORD文件加载】文件不存在：{abs_file_path}")

    try:
        import docx  # noqa: PLC0415 - 延迟导入，缺依赖时才报错
    except ImportError as e:
        raise RuntimeError(
            "【WORD文件加载】缺少 python-docx 依赖，无法解析 .docx；"
            "请在 backend 目录执行 pip install python-docx"
        ) from e

    try:
        document = docx.Document(abs_file_path)
    except Exception as e:
        # zipfile.BadZipFile / KeyError / xml 解压错误都落在这里
        raise RuntimeError(
            f"【WORD文件加载】无法打开 {os.path.basename(abs_file_path)}，"
            f"文件可能已损坏或不是真正的 .docx：{type(e).__name__}: {e}"
        ) from e

    paragraphs = [p.text.strip() for p in document.paragraphs if p.text and p.text.strip()]
    if not paragraphs:
        raise ValueError(
            f"【WORD文件加载】{os.path.basename(abs_file_path)} 里没有任何文字内容"
            f"（纯图片 / 纯表格 / 空文档都无法直接抽取文字）"
        )

    return [Document(page_content="\n".join(paragraphs), metadata={})]


async def word_loader(file_path: str) -> list[Document]:
    """加载 WORD 文件内容（.docx）

    🔴 **失败抛异常而非返回空列表**，原因见 `parse_office_document` 的说明。
    调用方（`DocumentProcessor`）的 except 分支会把原因送进 SSE 的 `error_message`。

    :param file_path: WORD文件路径
    :return: WORD文件内容；解析失败时抛异常
    """
    return await asyncio.to_thread(parse_office_document, file_path)

async def markdown_loader(file_path: str) -> list[Document]:
    """
    加载Markdown文件内容
    :param file_path: Markdown文件路径
    :return: Markdown文件内容
    """
    abs_file_path = get_abstract_path(file_path) if not os.path.isabs(file_path) else file_path
    try:
        loader = UnstructuredMarkdownLoader(abs_file_path, mode="single")
        return await asyncio.to_thread(loader.load)
    except Exception as e:
        logger.error(f"【Markdown文件加载】加载文件 {abs_file_path} 时出错: {e}")
        return []


async def ppt_loader(file_path: str) -> list[Document]:
    """
    加载PPT/PPTX文件内容
    :param file_path: PPT文件路径
    :return: PPT文件内容
    """
    abs_file_path = get_abstract_path(file_path) if not os.path.isabs(file_path) else file_path
    try:
        loader = UnstructuredPowerPointLoader(abs_file_path, mode="single")
        return await asyncio.to_thread(loader.load)
    except Exception as e:
        logger.error(f"【PPT文件加载】加载文件 {abs_file_path} 时出错: {e}")
        return []


def get_file_md5_hex_sync(file_path: str) -> str:
    """同步获取文件的md5值（用于多线程场景）"""
    abs_file_path = get_abstract_path(file_path) if not os.path.isabs(file_path) else file_path

    if not os.path.exists(abs_file_path):
        logger.error(f"【md5计算】文件路径 {abs_file_path} 不存在")
        return ""

    if not os.path.isfile(abs_file_path):
        logger.error(f"【md5计算】文件路径 {abs_file_path} 不是文件")
        return ""

    md5_object = hashlib.md5()
    chunk_size = 1024
    try:
        with open(abs_file_path, "rb") as f:
            while chunk := f.read(chunk_size):
                md5_object.update(chunk)
    except Exception as e:
        logger.error(f"【md5计算】读取文件 {abs_file_path} 时出错: {e}")
        return ""

    return md5_object.hexdigest()


def pdf_loader_sync(file_path: str, password: str = None) -> list[Document]:
    """
    同步加载PDF文件内容（用于多线程场景，支持包含图片和文字的混合PDF）
    :param file_path: PDF文件路径
    :param password: PDF密码（如果有）
    :return: PDF文件内容
    """
    abs_file_path = get_abstract_path(file_path) if not os.path.isabs(file_path) else file_path

    if password:
        loader = PyPDFLoader(abs_file_path, password=password)
        return loader.load()

    try:
        loader = UnstructuredPDFLoader(abs_file_path)
        docs = loader.load()
        if docs and any(len(doc.page_content.strip()) > 0 for doc in docs):
            return docs
    except Exception as e:
        logger.warning(f"【PDF加载】UnstructuredPDFLoader失败，尝试PyPDFLoader: {e}")

    loader = PyPDFLoader(abs_file_path)
    return loader.load()


def txt_loader_sync(file_path: str) -> list[Document]:
    """
    同步加载TXT文件内容（用于多线程场景）
    :param file_path: TXT文件路径
    :return: TXT文件内容
    """
    abs_file_path = get_abstract_path(file_path) if not os.path.isabs(file_path) else file_path

    encodings = ['utf-8', 'gbk']
    for encoding in encodings:
        try:
            loader = TextLoader(abs_file_path, encoding=encoding)
            return loader.load()
        except Exception as e:
            logger.error(f"【文本文件加载】使用编码 {encoding} 加载文件 {abs_file_path} 时出错: {e}")
            continue
    return []


def word_loader_sync(file_path: str) -> list[Document]:
    """
    同步加载WORD文件内容（用于多线程场景）

    与 `word_loader` 共用同一个实现 —— 两条路径都必须一致，
    否则会出现「同步走通、异步挂掉」这类极难定位的问题。
    """
    return parse_office_document(file_path)


def markdown_loader_sync(file_path: str) -> list[Document]:
    """
    同步加载Markdown文件内容（用于多线程场景）
    :param file_path: Markdown文件路径
    :return: Markdown文件内容
    """
    abs_file_path = get_abstract_path(file_path) if not os.path.isabs(file_path) else file_path
    try:
        loader = UnstructuredMarkdownLoader(abs_file_path, mode="single")
        return loader.load()
    except Exception as e:
        logger.error(f"【Markdown文件加载】加载文件 {abs_file_path} 时出错: {e}")
        return []


def ppt_loader_sync(file_path: str) -> list[Document]:
    """
    同步加载PPT/PPTX文件内容（用于多线程场景）
    :param file_path: PPT文件路径
    :return: PPT文件内容
    """
    abs_file_path = get_abstract_path(file_path) if not os.path.isabs(file_path) else file_path
    try:
        loader = UnstructuredPowerPointLoader(abs_file_path, mode="single")
        return loader.load()
    except Exception as e:
        logger.error(f"【PPT文件加载】加载文件 {abs_file_path} 时出错: {e}")
        return []
