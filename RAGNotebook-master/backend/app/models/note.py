from sqlalchemy import JSON, Boolean, Column, Date, DateTime, String, Text, Time, or_
from sqlalchemy.sql import func

from app.models.chat_history import Base


class Note(Base):
    __tablename__ = "notes"

    id = Column(String(36), primary_key=True, comment="UUID")
    user_id = Column(String(36), index=True, nullable=False, comment="用户ID")
    title = Column(String(200), nullable=False, comment="笔记标题")
    content = Column(Text, nullable=False, comment="Markdown原文")
    tags = Column(JSON, comment='标签列表 ["AI", "FastAPI"]')
    category = Column(String(50), comment="分类 work/study/life/project")
    is_pinned = Column(Boolean, default=False, nullable=False, comment="是否置顶")

    # ---- 计划与笔记共用一张表（2026-11-06）----
    # 🔴 判据一律用 `note_type`，**不要**用 `plan_date IS NOT NULL` 隐式判断：
    #    将来加周计划/月计划时，plan_date 的语义会变，隐式判断会把笔记误判成计划。
    note_type = Column(
        String(16), nullable=False, default="note", server_default="note",
        comment="note=笔记 / plan=计划",
    )
    plan_date = Column(Date, comment="计划归属日期，仅 note_type=plan 时有值")
    plan_done = Column(
        Boolean, nullable=False, server_default="0", comment="计划是否完成，仅对计划有意义"
    )
    # ---- 计划的时段与紧急度（2026-11-06 第二批）----
    # 为什么不把「九点到十点半」写进 title/正文：
    #   写正文就只能靠字符串比较排序，没法按时间排、没法筛「今天没做完的紧急项」，
    #   Agent 工具也没法按时间过滤 —— 和当初「完成状态用独立字段而不是正文 checkbox」
    #   是同一条理由。
    plan_start = Column(Time, comment="开始时刻（HH:MM:SS），仅对计划有意义")
    plan_end = Column(Time, comment="结束时刻；可空表示只有开始时间")
    plan_priority = Column(
        String(8), nullable=False, server_default="normal",
        comment="normal=普通 / urgent=紧急",
    )

    created_at = Column(DateTime(timezone=True), server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), comment="更新时间")


def is_note_row():
    """SQL 条件：这一行是**笔记**，不是计划。

    🔴 对 NULL 容错：历史行若因迁移细节没拿到默认值，严格等值 `== "note"`
    会让笔记列表**整页空白**。计划侧反过来只认显式 `== "plan"` ——
    宁可漏掉脏数据，也不要把笔记当计划。

    🔴 每一条面向「笔记」的查询都要带上它（列表 / find_notes / 分类统计 / 回顾补建），
    漏一处的后果是计划混进笔记的统计或复习队列。
    """
    return or_(Note.note_type.is_(None), Note.note_type == "note")
