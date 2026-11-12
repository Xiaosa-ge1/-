from sqlalchemy import Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.sql import func

from app.models.chat_history import Base


class ReviewLog(Base):
    """复习流水 —— **每次**标记复习写一条，只增不改。

    🔴 为什么不能只靠 `review_records`（2026-11-12）：
    `review_records` 是**排程表**，一篇一行，每次复习覆盖 `last_reviewed_at`、
    `review_count + 1`。它只保存「最后一次」，前天做过什么当场被抹掉 ——
    日历热力图、连续天数、本周趋势这些都需要「哪天做过」，
    从排程表反推只能得到「每篇最后一次」，历史全丢。

    对错也在这里：`review_records` 没有正误字段，成果卡的对错只活在
    前端 state 里，刷新即丢，更不可能按月聚合。
    """

    __tablename__ = "review_logs"

    id = Column(String(36), primary_key=True, comment="UUID")
    note_id = Column(
        String(36),
        ForeignKey("notes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="笔记ID",
    )
    user_id = Column(String(36), index=True, nullable=False, comment="用户ID")
    reviewed_at = Column(
        DateTime(timezone=True), nullable=False, index=True, comment="这次复习发生的时刻"
    )
    question_count = Column(
        Integer, nullable=False, server_default="0", comment="这次做了几题；0 表示直接标记"
    )
    correct_count = Column(
        Integer, nullable=False, server_default="0", comment="答对几题；未做题时为 0"
    )
    source = Column(
        String(16),
        nullable=False,
        server_default="manual",
        comment="manual=直接标记 / quiz=做完题标记 / agent=Agent 调用",
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now(), comment="创建时间")
