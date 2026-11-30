from sqlalchemy import Boolean, Column, Date, DateTime, Integer, String, Text, Time
from sqlalchemy.sql import func

from app.models.chat_history import Base


class PlanRule(Base):
    """日常任务的重复规则：每周一开会、每天睡前反思、每月 5 号交房租。

    🔴 **为什么不塞进 `notes` 表**（2026-11-07 定）：
    - 规则和实例的生命周期完全不同：规则长期存在，实例每天一条
    - 混在一起的话 `list_plans` 要额外排除模板，`is_note_row()` 那套判据也会变复杂
    - 删规则不该连带删历史实例，独立表天然做到，也不用加外键级联

    生成出来的实例是**普通计划**（`note_type='plan'`，`plan_rule_id` 指回这里），
    所以拖动、改时间、删单条全都不用改 —— 删掉今天的实例，规则明天照常生成。
    """

    __tablename__ = "plan_rules"

    id = Column(String(36), primary_key=True, comment="UUID")
    user_id = Column(String(36), index=True, nullable=False, comment="用户ID")
    title = Column(String(200), nullable=False, comment="生成实例时用的标题")
    content = Column(Text, nullable=False, default="", comment="生成实例时的正文")

    # ---- 重复规则 ----
    repeat_type = Column(String(8), nullable=False, comment="daily / weekly / monthly")
    weekday = Column(Integer, comment="weekly 用：0=周一 … 6=周日")
    day_of_month = Column(
        Integer,
        comment="monthly 用：1-31。当月没有这一天时落到月末（31 号在 2 月生成 28/29 号）",
    )

    # ---- 生成实例时带的时段与时长 ----
    plan_start = Column(Time, comment="开始时刻；空表示不指定几点")
    plan_duration = Column(Integer, comment="预计时长（分钟）")
    plan_break = Column(Integer, nullable=False, server_default="0", comment="结束后缓冲（分钟）")
    priority = Column(String(8), nullable=False, server_default="normal")

    active = Column(Boolean, nullable=False, server_default="1", comment="停用后不再生成新实例")
    last_generated = Column(Date, comment="最后生成到哪一天；用于回补起点，也防止重复扫")

    created_at = Column(DateTime(timezone=True), server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
