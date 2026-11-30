"""浏览历史：只记「看过哪个页面」，不记内容。

三条边界：

1. **只存地址、标题、时间、次数**。正文留在网页自己那边，存进来既没用
   （检索已经有知识库那条路）又等于偷偷做了一份缓存。
2. **按 `url_hash` 去重**。URL 可能很长（带查询串的搜索结果动辄几百字符），
   直接给 `url` 建唯一索引会撞 InnoDB 的索引长度上限；哈希定长 40，
   唯一约束稳定，原文仍按 `Text` 存着，展示时不用还原。
3. **用户删就是真删**。没有软删除，也不进回收站 —— 历史不是资产。
"""
from sqlalchemy import Column, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from app.models.chat_history import Base


class BrowserHistory(Base):
    __tablename__ = "browser_history"
    __table_args__ = (
        UniqueConstraint("user_id", "url_hash", name="uq_browser_history_user_url"),
    )

    id = Column(String(36), primary_key=True, comment="记录ID")
    user_id = Column(String(36), nullable=False, index=True, comment="用户ID")
    # 原文，可能很长（搜索结果页）
    url = Column(Text, nullable=False, comment="完整地址")
    # sha1(url)，只用来做唯一约束，不参与展示
    url_hash = Column(String(40), nullable=False, comment="地址哈希")
    # 网页标题。拿不到时留空，前端回退显示域名
    title = Column(String(512), nullable=True, comment="页面标题")
    visit_count = Column(Integer, nullable=False, default=1, server_default="1", comment="访问次数")
    visited_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        index=True,
        comment="最后一次访问时间",
    )
