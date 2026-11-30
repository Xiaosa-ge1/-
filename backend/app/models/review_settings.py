"""用户级「复习默认规则」。

规则只决定**新建笔记**的复习初始值，绝不隐式重算已有笔记 ——
否则用户改一次规则，之前逐篇挑出来的开关会被一起打回去。
已有笔记的重算走 `POST /review/settings/recompute`，必须由用户显式点。
"""
from sqlalchemy import JSON, Column, DateTime, Integer, String
from sqlalchemy.sql import func

from app.models.chat_history import Base


class ReviewSettings(Base):
    __tablename__ = "review_settings"

    user_id = Column(String(36), primary_key=True, comment="用户ID")
    # 命中即默认加入复习的分类。UI 上「技术」对应的值是 project。
    enabled_categories = Column(JSON, comment="默认加入复习的分类列表")
    # 命中即默认加入复习的标签（精确匹配，忽略大小写）
    enabled_tags = Column(JSON, comment="默认加入复习的标签列表")
    # 关键词兜底：库里 project 只有 1 篇，大量技术内容被打成 work/study，
    # 只靠分类会漏掉绝大多数。对标题+标签做包含匹配。
    enabled_keywords = Column(JSON, comment="技术类关键词兜底")
    # 每篇笔记的默认目标题数；笔记自己的 review_question_count 可覆盖
    default_question_count = Column(
        Integer, nullable=False, server_default="3", default=3,
        comment="每篇默认生成几道回顾题",
    )
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
        comment="最后修改时间",
    )
