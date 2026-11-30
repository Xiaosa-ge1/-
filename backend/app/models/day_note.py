from sqlalchemy import Column, Date, DateTime, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from app.models.chat_history import Base


class DayNote(Base):
    """每天一段「我自己的想法」—— 用户手写，AI 不代笔。

    🔴 为什么不复用 `notes` 表加第四种 `note_type`（2026-11-12）：
    检索、复习、笔记列表、计划列表、碎片区每一处过滤都要跟着改，
    而这个字段以前就因为口径不一致踩过坑。这里只需要「一天一条文本」，
    独立一张两列的小表，任何既有查询都不用动。

    与 AI 生成的「今日小结」是两件事，不要合并：
    - 小结 = 今天新增了哪些笔记、复习了几篇（事实，AI 能读到）
    - 想法 = 计划为什么没做完、思路要不要改（判断，只有用户有）
    """

    __tablename__ = "day_notes"
    __table_args__ = (
        UniqueConstraint("user_id", "day", name="uq_day_note_user_day"),
    )

    id = Column(String(36), primary_key=True, comment="UUID")
    user_id = Column(String(36), index=True, nullable=False, comment="用户ID")
    day = Column(Date, nullable=False, comment="归属日期")
    # 🔴 不要给 TEXT 加 server_default：MySQL 明确禁止 BLOB/TEXT 列有默认值
    # （error 1101），建表会直接失败。空值由业务层保证（`save_note` 空内容不建行）。
    content = Column(Text, nullable=False, comment="用户手写的想法")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), comment="创建时间")
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), comment="更新时间"
    )
