"""用户对内置技能的个性化改造（覆盖层）。

**为什么是覆盖而不是自建**：让用户新建技能会与内置技能抢触发词。
`skill_service.match()` 只做「最长匹配」，同长同词时结果取决于遍历顺序，
同一句「写个周报」会时好时坏。所以 `name` 固定为被改造的内置技能名，
用户只在描述 / 触发词 / 正文上覆盖。

**内置 md 永远只读**：`app/skills/*.md` 随代码走，这里只存差异，
点「恢复默认」就是删掉这一行，没有任何不可逆操作。

`template_hash` 是用户改造时那一版内置正文的指纹。当前只存不用 ——
以后内置模板更新时可以据此提示「你改的那份落后了」，不需要现在做合并逻辑。
"""
from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from app.models.chat_history import Base


class UserSkillOverride(Base):
    __tablename__ = "user_skill_overrides"
    __table_args__ = (
        # 一个用户对一个技能只能有一份覆盖；重复保存走 UPDATE
        UniqueConstraint("user_id", "name", name="uq_user_skill_override"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(36), index=True, nullable=False, comment="用户ID")
    name = Column(String(64), nullable=False, comment="被改造的内置技能名（不可改）")

    description = Column(String(255), nullable=False, server_default="", comment="一句话说明")
    triggers = Column(String(500), nullable=False, server_default="", comment="触发词，逗号分隔")
    body = Column(Text, nullable=False, comment="给模型看的正文（覆盖内置 md）")

    # 用户级开关：关掉后不注入、不参与触发词匹配，但仍可从对话框手动选
    enabled = Column(Boolean, nullable=False, server_default="1", default=True)

    template_hash = Column(String(16), nullable=False, server_default="", comment="改造时内置正文的指纹")

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
