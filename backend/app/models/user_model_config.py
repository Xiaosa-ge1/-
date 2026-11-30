"""用户自定义对话模型配置。

为什么存库而不是写 `.env`：换模型要改文件 + 重启，多用户还会互相覆盖。
每轮对话在请求开始时读一次 active 配置，**下一轮即生效，不需要重启**。

字段里的三个开关是给「其它 OpenAI 兼容网关」留的活口：
`enable_thinking` 是通义网关的私有字段，`seed` / `top_p` 也不是所有网关都认，
硬发过去轻则被忽略，重则 400。
"""
from sqlalchemy import Boolean, Column, DateTime, Integer, String
from sqlalchemy.sql import func

from app.models.chat_history import Base


class UserModelConfig(Base):
    __tablename__ = "user_model_configs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(36), index=True, nullable=False, comment="用户ID")
    name = Column(String(64), nullable=False, comment="配置名，给用户自己认的")
    base_url = Column(String(500), nullable=False, comment="OpenAI 兼容网关地址")
    api_key = Column(String(500), nullable=False, comment="密钥（接口返回时打码）")
    model = Column(String(128), nullable=False, comment="模型名")
    is_active = Column(Boolean, nullable=False, server_default="0", default=False)

    # 是否把 enable_thinking 放进 extra_body（通义系网关要，其它网关可能报 400）
    send_thinking = Column(Boolean, nullable=False, server_default="0", default=False)
    thinking = Column(Boolean, nullable=False, server_default="1", default=True)
    # 是否发 temperature / top_p / seed（推理类模型常拒绝 temperature != 1）
    send_sampling = Column(Boolean, nullable=False, server_default="1", default=True)

    # 自检结果：ok / no_tool_call / auth_failed / bad_request / unreachable / error / unknown
    health = Column(String(20), nullable=False, server_default="unknown", default="unknown")
    health_detail = Column(String(255), comment="自检说明，给用户看的")

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
