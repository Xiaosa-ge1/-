import asyncio
import os
import tempfile

from langchain_chroma import Chroma
from langchain_core.documents import Document

from app.core.logger_handler import logger
from app.rag.source_formatter import assign_chunk_ids
from app.rag.text_splitter import AsyncTextSplitter
from app.utils.config import chroma_config
from app.utils.file_handler import (
    UnsupportedKnowledgeFileTypeError,
    get_file_md5_hex,
    listdir_allowed_type,
    markdown_loader,
    markdown_loader_sync,
    pdf_loader,
    pdf_loader_sync,
    ppt_loader,
    ppt_loader_sync,
    txt_loader,
    txt_loader_sync,
    word_loader,
    word_loader_sync,
)
from app.utils.pdf_multimodal_loader import pdf_multimodal_loader, pdf_multimodal_loader_sync


class DocumentProcessor:
    """文档处理器"""

    def __init__(self, vectors_store: Chroma, md5_store, embed_model=None):
        self.vectors_store = vectors_store
        self.md5_store = md5_store
        self.spliter = AsyncTextSplitter(
            chunk_size=chroma_config['chunk_size'],
            chunk_overlap=chroma_config['chunk_overlap'],
            separators=chroma_config['separators'],
            embedding_model=embed_model,
            semantic_merge_threshold=chroma_config['semantic_merge_threshold'],
            max_chunk_size=chroma_config['max_chunk_size'],
        )

    async def get_file_document(self, read_path: str, md5: str = None, user_id: str = None) -> list[Document]:
        """异步加载文件

        🔴 **不支持的格式必须抛异常，不能返回空列表**（修复前是 `return []`）：
        空列表会被上层当成「文件内容为空」，用户既看不到原因、也不知道该换成什么格式。
        抛出的异常消息会一路送到 SSE 的 `error_message` 字段。
        """
        if read_path.endswith('.txt'):
            return await txt_loader(read_path)
        elif read_path.endswith('.pdf'):
            # 优先使用多模态加载器（提取图片+视觉描述），仅当提供了md5和user_id时才启用；
            # 这两个参数用于定位图片的存储路径 data/extracted_images/{user_id}/{md5}/
            if md5 and user_id:
                return await pdf_multimodal_loader(read_path, md5, user_id)
            # 回退到纯文本加载器（仅提取文字，无图片）
            return await pdf_loader(read_path)
        elif read_path.endswith('.md'):
            return await markdown_loader(read_path)
        elif read_path.endswith('.pptx'):
            return await ppt_loader(read_path)
        elif read_path.endswith('.docx'):
            return await word_loader(read_path)
        raise UnsupportedKnowledgeFileTypeError(read_path)

    def get_file_document_sync(self, read_path: str, md5: str = None, user_id: str = None) -> list[Document]:
        """同步加载文件（用于多线程场景）

        与异步版共用同一套分发逻辑与同一个异常类型 —— 两条路径行为必须一致。
        """
        if read_path.endswith('.txt'):
            return txt_loader_sync(read_path)
        elif read_path.endswith('.pdf'):
            if md5 and user_id:
                return pdf_multimodal_loader_sync(read_path, md5, user_id)
            return pdf_loader_sync(read_path)
        elif read_path.endswith('.md'):
            return markdown_loader_sync(read_path)
        elif read_path.endswith('.pptx'):
            return ppt_loader_sync(read_path)
        elif read_path.endswith('.docx'):
            return word_loader_sync(read_path)
        raise UnsupportedKnowledgeFileTypeError(read_path)

    def split_documents_sync(self, documents: list[Document]) -> list[Document]:
        """同步分割文档（用于多线程场景）"""
        return self.spliter.split_documents_sync(documents)

    async def get_document(self, files: list = None, user_id: str = None, progress_callback=None):
        """
        处理文档并将其转为向量存入向量数据库
        :param files: 上传的文件列表，如果为None则从数据文件夹读取
        :param user_id: 用户ID，用于标记文档的所有者
        :param progress_callback: 进度回调函数，用于实时返回处理进度
        """
        file_paths = []
        file_names = {}

        if files:
            for file in files:
                temp_file_path = await asyncio.to_thread(
                    tempfile.NamedTemporaryFile,
                    delete=False,
                    suffix=os.path.splitext(file.filename)[1]
                )
                content = await file.read()
                await asyncio.to_thread(temp_file_path.write, content)
                file_paths.append(temp_file_path.name)
                file_names[temp_file_path.name] = file.filename
        else:
            allowed_file_path: tuple[str] = await listdir_allowed_type(
                chroma_config['data_path'],
                tuple(chroma_config['allow_knowledge_file_types'])
            )
            file_paths = list(allowed_file_path)

        for idx, file_path in enumerate(file_paths):
            filename = file_names.get(file_path, os.path.basename(file_path))

            md5_hex = await get_file_md5_hex(file_path)
            # 🔴 查重必须「按名字 + 按内容」，不能只按 md5（2026-11-28）：
            #    只看 md5 的话，同名文件改了内容再传（md5 变、不命中）会被当成新文件写入，
            #    而旧块一条不删 ⇒ 同一文件名下两套向量共存，检索会命中已经删掉的旧内容，
            #    且全程不报错。用户以为「更新了」，实际库里新旧混着。
            previous_md5 = await self.md5_store.get_md5_by_filename(user_id, filename)
            if previous_md5 == md5_hex:
                if progress_callback:
                    await progress_callback({
                        'step': 'skipping',
                        'filename': filename,
                        'message': f'文件 {filename} 内容未变化，跳过'
                    })
                logger.info(f"【向量数据库】文件 {file_path} 内容未变化（md5 一致），跳过")
                if files:
                    try:
                        os.unlink(file_path)
                    except OSError:
                        pass
                continue

            try:
                if progress_callback:
                    await progress_callback({
                        'step': 'loading',
                        'filename': filename,
                        'message': f'正在加载文档 {filename}...'
                    })
                logger.info(f"【向量数据库】开始加载文档: {filename}")

                # 传入 md5_hex 和 user_id 以支持多模态PDF加载（图片提取和存储路径定位）
                document: list[Document] = await self.get_file_document(file_path, md5_hex, user_id)
                if not document:
                    if progress_callback:
                        await progress_callback({
                            'step': 'error',
                            'filename': filename,
                            'message': f'文件 {filename} 加载内容为空，跳过',
                            'error_message': '文件内容为空'
                        })
                    logger.error(f"【向量数据库】文件 {file_path} 加载内容为空，跳过")
                    if files:
                        try:
                            os.unlink(file_path)
                        except Exception:
                            pass
                    continue

                if progress_callback:
                    await progress_callback({
                        'step': 'splitting',
                        'filename': filename,
                        'message': f'正在切分文档 {filename}...'
                    })
                logger.info(f"【向量数据库】开始切分文档: {filename}")

                document: list[Document] = await self.spliter.split_documents(document)
                if not document:
                    if progress_callback:
                        await progress_callback({
                            'step': 'error',
                            'filename': filename,
                            'message': f'文件 {filename} 切分内容为空，跳过',
                            'error_message': '文档切分后为空'
                        })
                    logger.error(f"【向量数据库】文件 {file_path} 切分内容为空，跳过")
                    if files:
                        try:
                            os.unlink(file_path)
                        except OSError:
                            pass
                    continue

                if progress_callback:
                    await progress_callback({
                        'step': 'storing',
                        'filename': filename,
                        'message': f'正在存储向量 {filename}...'
                    })
                logger.info(f"【向量数据库】开始存储向量: {filename}，文档数量: {len(document)}")

                if user_id:
                    for doc in document:
                        doc.metadata['user_id'] = user_id

                for doc in document:
                    doc.metadata['original_filename'] = filename
                    doc.metadata['md5'] = md5_hex

                # 🔴 同名旧版本要先清掉再写（2026-11-28）。
                #    位置很关键：放在「加载 + 切分都成功之后、写库之前」——
                #    加载或切分失败时旧版本完好无损，只有真正要写入时才清理。
                if previous_md5 and previous_md5 != md5_hex:
                    where = {"md5": previous_md5}
                    if user_id:
                        where = {"$and": [{"user_id": user_id}, {"md5": previous_md5}]}
                    await asyncio.to_thread(self.vectors_store.delete, where=where)
                    await self.md5_store.delete_by_filename(user_id, filename)
                    logger.info(
                        f"【向量数据库】同名文件 {filename} 的旧版本已清除，"
                        f"{previous_md5[:8]} → {md5_hex[:8]}"
                    )

                # 写入前分配稳定 chunk_id 并作为文档 ID 落库。
                # 检索侧读的是 metadata['chunk_id']，不落库就会被 Chroma 自动生成 uuid，
                # source_id 只能退化成临时文件路径 → 二级检索取全文必然失败。
                # ⚠️ user_id 必须一起传入：ID 不含用户维度时，两个用户上传同一份文件
                # 会得到相同 ID →按 ID upsert → 后灌的覆盖先灌的。
                chunk_ids = assign_chunk_ids(document, md5_hex, user_id)
                await asyncio.to_thread(self.vectors_store.add_documents, document, ids=chunk_ids)

                original_filename = file_names.get(file_path, filename) if files else filename
                await self.md5_store.save_md5_hex(md5_hex, filename, original_filename, user_id)

                if progress_callback:
                    await progress_callback({
                        'step': 'completed',
                        'filename': filename,
                        'message': f'文件 {filename} 处理完成'
                    })
                logger.info(f"【向量数据库】文件 {file_path} 的md5值 {md5_hex} 已保存")

                if files:
                    try:
                        os.unlink(file_path)
                    except OSError:
                        pass

            except Exception as e:
                if progress_callback:
                    await progress_callback({
                        'step': 'error',
                        'filename': filename,
                        'message': f'文件 {filename} 处理失败',
                        'error_message': str(e)
                    })
                logger.error(f"【向量数据库】文件 {file_path} 处理时出错: {e}")
                if files:
                    try:
                        os.unlink(file_path)
                    except OSError:
                        pass
                continue
