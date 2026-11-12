"""Agent 记忆条目（`user_memories`）。

🔴 这张表**不是第二个数据库**，边界比字段更重要（见 docs/decision-tracking/memory-system-plan.md §1）：

- 能用工具实时查到的（系统配置 / 库存 / 余额 / 队列深度）**一律不入库**；
- 能用脚本 100% 提取的（表结构 / 调用图 / 工具清单）**一律不入库**；
- 只存「付出过试错成本才得到的知识」：故障根因、被证伪的假设、隐性陷阱、决策逻辑。

🔴 `derived_from` 与 `evidence_refs` 不是可选项：
前者是血缘删除的依据（删笔记 → 连带处理衍生结论），
后者是审计的唯一凭据（没有它，这条记忆永远无法被核验）。

🔴 `content` 是 `Text` 且**不带 `server_default`** ——
MySQL 的 TEXT 列不允许有默认值（error 1101），本项目已踩过一次。
"""
from sqlalchemy import JSON, Column, DateTime, Index, Integer, String, Text
from sqlalchemy.sql import func

from app.models.chat_history import Base


class UserMemory(Base):
    __tablename__ = "user_memories"

    id = Column(String(36), primary_key=True)
    user_id = Column(String(36), nullable=False, index=True, comment="用户ID")

    # l1 = 常驻（拼进 system prompt）；l2 = 经验库（按需检索）
    scope = Column(String(8), nullable=False, server_default="l2", comment="l1 常驻 / l2 检索")
    # root_cause / refuted_hypothesis / trap / decision / preference / fact
    kind = Column(String(32), nullable=False, server_default="trap", comment="记忆类型")

    # 「这条用来避免什么」——写用途，**不要写触发条件与步骤**。
    # 写成 how 会把模型锁死在当初想到的那条路径上。
    purpose = Column(String(255), nullable=False, comment="用途")
    content = Column(Text, nullable=False, comment="结论本身")

    evidence_refs = Column(JSON, comment='证据：[{"type":"note","id":"..."}]')
    trust_level = Column(String(4), nullable=False, server_default="T2", comment="T0-T3 信任等级")
    volatility = Column(String(8), nullable=False, server_default="medium", comment="high/medium/low")
    status = Column(String(12), nullable=False, server_default="active", comment="active/stale/superseded/deleted")

    system_version = Column(String(64), comment="写入时的系统版本；为空则不参与版本校验")
    valid_from = Column(DateTime(timezone=True), comment="现实世界中开始为真的时间")
    valid_to = Column(DateTime(timezone=True), comment="现实世界中失效的时间")
    recorded_at = Column(DateTime(timezone=True), server_default=func.now(), comment="写入时间")

    last_verified_at = Column(DateTime(timezone=True), comment="最后一次核验通过的时间")
    read_count = Column(Integer, nullable=False, server_default="0", comment="被召回次数（晋升依据）")
    last_used_at = Column(DateTime(timezone=True), comment="最后一次被召回的时间")
    derived_from = Column(JSON, comment="血缘来源，用于删除时连带清理")

    __table_args__ = (
        Index("ix_user_memories_user_scope_status", "user_id", "scope", "status"),
    )
