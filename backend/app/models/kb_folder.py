"""知识库的文件夹树与文档归属。

两条边界都是刻意的：

1. **文档正文不进 MySQL**。切片和正文还在 Chroma，这两张表只回答
   「哪个文件归在哪个文件夹」。把正文搬进来等于重造一套存储，
   检索侧还得双向同步，改一次文件夹就要重灌向量。
2. **用 `filename` 对齐两边**。Chroma 侧的聚合键是 `original_filename`，
   `chunk_id` 是切片级 ID，不能当文档 ID 用（一个文件几十个切片）。

删文件夹**不删文档**：里面的文档退回「未分类」。一次误点丢一堆文件，
是这类树形结构最容易犯的错。
"""
from sqlalchemy import Column, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from app.models.chat_history import Base


class KBFolder(Base):
    __tablename__ = "kb_folders"

    id = Column(String(36), primary_key=True, comment="文件夹ID")
    user_id = Column(String(36), nullable=False, index=True, comment="用户ID")
    # 空 = 根目录下的文件夹；非空 = 某个文件夹的子夹
    parent_id = Column(String(36), nullable=True, index=True, comment="父文件夹ID")
    name = Column(String(60), nullable=False, comment="文件夹名")
    sort_order = Column(Integer, nullable=False, default=0, comment="同级排序")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), comment="创建时间")


class KBDocument(Base):
    __tablename__ = "kb_documents"
    __table_args__ = (
        UniqueConstraint("user_id", "filename", name="uq_kb_document_user_filename"),
    )

    id = Column(String(36), primary_key=True, comment="归属记录ID")
    user_id = Column(String(36), nullable=False, index=True, comment="用户ID")
    # 与 Chroma 侧 metadata 的 original_filename 是同一个值
    filename = Column(String(255), nullable=False, comment="原始文件名")
    # 空 = 未分类
    folder_id = Column(String(36), nullable=True, index=True, comment="所属文件夹ID")
    # 网页来源。文件为 NULL；同一 URL 再次保存时按这一列找到旧文件覆盖
    source_url = Column(String(1024), nullable=True, comment="网页来源 URL")
    # file / web。列表与详情靠它决定是否展示「网页」徽标和原链接
    source_kind = Column(
        String(16), nullable=False, server_default="file", default="file", comment="来源类型"
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now(), comment="创建时间")
