"""用户级提示词覆盖。

为什么单独一张表而不是写进 `review_settings` / `user_memory`：
- 提示词是按 key 覆盖的（现在只有每日小结，将来可能有周报、复习出题），
  塞进别人表里要么加一堆前缀列，要么以后拆表；
- 内容是大段文本，和布尔/枚举配置混在一行里，读写都别扭。

读不到行就回落 `app/prompt/<key>_prompt.txt`，这条回落是**唯一**的默认来源 ——
不在代码里再复制一份，否则改了文件、库里旧版本还在，两边永远不一致。
"""
from sqlalchemy import Column, DateTime, String, Text
from sqlalchemy.sql import func

from app.models.chat_history import Base


class UserPromptOverride(Base):
    __tablename__ = "user_prompt_overrides"

    user_id = Column(String(36), primary_key=True, comment="用户ID")
    # 模板键，与 app/prompt 下的文件名对应，如 daily_summary
    prompt_key = Column(String(50), primary_key=True, comment="提示词键")
    content = Column(Text, nullable=False, comment="用户改写的提示词正文")
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
        comment="最后修改时间",
    )
