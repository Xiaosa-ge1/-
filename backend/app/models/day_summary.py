from sqlalchemy import JSON, Column, Date, DateTime, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from app.models.chat_history import Base


class DaySummary(Base):
    """AI 写的「今日小结」缓存 —— 一天一条，落库。

    🔴 为什么必须落库（2026-11-12）：
    `build_daily_summary` 原来只生成不保存，前端一刷新就没了，
    想看今天干了什么只能再点一次「生成」，等于每次打开都烧一次模型调用。
    现在：当天第一次生成后写库，之后再读直接命中缓存，
    想换一版由用户显式点「重新生成」。

    `counts` 存 JSON 而不是拆成四个列：它是随生成逻辑走的附属信息
    （新增笔记数/计划数/完成数/碎片数），字段会变，拆列就得改表结构。
    """

    __tablename__ = "day_summaries"
    __table_args__ = (
        UniqueConstraint("user_id", "day", name="uq_day_summary_user_day"),
    )

    id = Column(String(36), primary_key=True, comment="UUID")
    user_id = Column(String(36), index=True, nullable=False, comment="用户ID")
    day = Column(Date, nullable=False, comment="归属日期")
    # 🔴 同 day_notes.content：TEXT 列不能带 DEFAULT，MySQL 会报 1101。
    content = Column(Text, nullable=False, comment="AI 生成的总结正文")
    counts = Column(JSON, comment="生成时的计数快照：notes/plans/plans_done/fragments")
    generated_at = Column(
        DateTime(timezone=True), server_default=func.now(), comment="生成时刻"
    )
