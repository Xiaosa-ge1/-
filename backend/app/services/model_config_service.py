"""自定义对话模型配置：CRUD、激活切换、连通性自检。

自检是这里的重点。整个 Agent 依赖 `tool_calls`，而「模型能连上」和
「模型能调工具」是两件完全不同的事 —— 不支持的模型不会报错，只会退化
成普通问答，用户看到的现象是「它不查笔记了」，很难归因。所以保存配置时
用一次最小的带工具请求把这件事直接测出来。
"""
from urllib.parse import urlparse

from langchain_core.tools import tool
from sqlalchemy import select, update

from app.core.logger_handler import logger
from app.models.user_model_config import UserModelConfig


@tool
def ping(text: str) -> str:
    """回声测试：把收到的文本原样返回。"""
    return text


def normalize_base_url(raw: str) -> str:
    """校验并规整网关地址。

    只接受 http/https。这个地址会被服务端主动请求，放开其它协议等于
    提供一个任意协议探针；本机自用风险有限，但拦一下没有成本。
    """
    url = (raw or "").strip().rstrip("/")
    if not url:
        raise ValueError("请填写 Base URL")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Base URL 必须以 http:// 或 https:// 开头")
    if not parsed.netloc:
        raise ValueError("Base URL 缺少主机名")
    return url


def mask_key(key: str | None) -> str:
    """接口返回用。密钥本身绝不回传。"""
    if not key:
        return ""
    if len(key) <= 10:
        return "****"
    return f"{key[:4]}****{key[-4:]}"


def _scrub(text: str, key: str) -> str:
    """少数网关会把 key 回显在报错里，落库/展示前先抹掉。

    只在密钥足够长时替换：用户可能把 key 填成一个短字符串，那时
    `"a" in text` 会把整段报错替换成星号，反而看不出原因。
    """
    if key and len(key) >= 8 and key in text:
        text = text.replace(key, "****")
    return text[:200]


def _classify_error(error: Exception, api_key: str) -> tuple[str, str]:
    text = _scrub(str(error), api_key)
    status = getattr(error, "status_code", None)
    lowered = text.lower()
    if status in (401, 403):
        return "auth_failed", f"密钥被拒绝（HTTP {status}）"
    if status == 404:
        return "bad_request", "地址或模型名不存在（HTTP 404）"
    if isinstance(status, int) and 400 <= status < 500:
        hint = "网关拒绝了请求"
        if "thinking" in lowered:
            hint = "网关不接受 enable_thinking，把「发送思考参数」关掉再试"
        return "bad_request", f"{hint}（HTTP {status}）"
    if "timed out" in lowered or "timeout" in lowered:
        return "unreachable", "连接超时，地址可能不对或网络不通"
    return "unreachable", f"连不上：{text}"


async def probe(
    *,
    base_url: str,
    api_key: str,
    model: str,
    send_thinking: bool = False,
    thinking: bool = True,
    send_sampling: bool = True,
) -> tuple[str, str]:
    """发一次最小请求，判断「能连通 / 能调工具」。

    :return: (health, detail)，health 取值 ok / no_tool_call / auth_failed /
             bad_request / unreachable
    """
    from langchain_openai import ChatOpenAI

    kwargs: dict = {
        "model": model,
        "api_key": api_key,
        "base_url": base_url,
        "streaming": False,
        "timeout": 20,
        # 自检要快：网关配错时不要静默重试三次，那会让「测试连接」转一分钟
        "max_retries": 0,
    }
    extra_body: dict = {}
    if send_thinking:
        extra_body["enable_thinking"] = thinking
    if extra_body:
        kwargs["extra_body"] = extra_body
    if send_sampling:
        kwargs["temperature"] = 0.3

    try:
        llm = ChatOpenAI(**kwargs)
        response = await llm.bind_tools([ping]).ainvoke(
            "请调用 ping 工具，参数 text 设为 ok。只调用工具，不要解释。"
        )
    except Exception as e:  # noqa: BLE001 —— 连通性检查要把所有异常翻译成可读结论
        health, detail = _classify_error(e, api_key)
        logger.warning(f"【模型自检】失败 model={model} base_url={base_url} {health}: {detail}")
        return health, detail

    if getattr(response, "tool_calls", None):
        return "ok", "连接正常，可以调用工具"
    return "no_tool_call", "能连上，但模型没有返回工具调用；Agent 会退化成普通问答"


class ModelConfigService:
    """用户级模型配置。所有方法都以 user_id 为边界，不跨用户。"""

    async def list_configs(self, db, user_id: str) -> list[dict]:
        rows = (
            await db.execute(
                select(UserModelConfig)
                .where(UserModelConfig.user_id == user_id)
                .order_by(UserModelConfig.created_at)
            )
        ).scalars().all()
        return [self._to_dict(row) for row in rows]

    async def get_active(self, db, user_id: str) -> dict | None:
        """内部使用：返回**明文密钥**，只进模型构造函数，绝不回给前端。"""
        row = (
            await db.execute(
                select(UserModelConfig)
                .where(
                    UserModelConfig.user_id == user_id,
                    UserModelConfig.is_active.is_(True),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        return self._to_plain(row) if row else None

    async def get_plain(self, db, user_id: str, config_id: int) -> dict | None:
        """按 id 取明文配置（仅服务端内部：自检要用真实密钥）。"""
        row = await self._get(db, user_id, config_id)
        return self._to_plain(row) if row else None

    async def create(self, db, user_id: str, payload: dict) -> dict:
        base_url = normalize_base_url(payload["base_url"])
        existing = (
            await db.execute(
                select(UserModelConfig.id).where(UserModelConfig.user_id == user_id)
            )
        ).first()

        config = UserModelConfig(
            user_id=user_id,
            name=(payload.get("name") or payload["model"]).strip()[:64],
            base_url=base_url,
            api_key=payload["api_key"].strip(),
            model=payload["model"].strip(),
            # 第一条自动启用：建完却忘了点「使用」，用户会以为没生效
            is_active=existing is None,
            send_thinking=payload.get("send_thinking", False),
            thinking=payload.get("thinking", True),
            send_sampling=payload.get("send_sampling", True),
            health=payload.get("health", "unknown"),
            health_detail=payload.get("health_detail") or "",
        )
        db.add(config)
        await db.commit()
        await db.refresh(config)
        logger.info(f"【模型配置】已创建 {config.name} model={config.model} user={user_id}")
        return self._to_dict(config)

    async def update(self, db, user_id: str, config_id: int, payload: dict) -> dict | None:
        row = await self._get(db, user_id, config_id)
        if row is None:
            return None

        if "base_url" in payload and payload["base_url"]:
            row.base_url = normalize_base_url(payload["base_url"])
        if "model" in payload and payload["model"]:
            row.model = payload["model"].strip()
        if "name" in payload and payload["name"] is not None:
            row.name = (payload["name"] or row.model).strip()[:64]
        # 空字符串表示「不改密钥」——表单里密钥是打码回显的，用户不重填就是空
        if payload.get("api_key"):
            row.api_key = payload["api_key"].strip()
        for key in ("send_thinking", "thinking", "send_sampling"):
            if key in payload and payload[key] is not None:
                setattr(row, key, payload[key])
        if payload.get("health"):
            row.health = payload["health"]
            row.health_detail = payload.get("health_detail") or ""

        await db.commit()
        await db.refresh(row)
        return self._to_dict(row)

    async def delete(self, db, user_id: str, config_id: int) -> bool:
        row = await self._get(db, user_id, config_id)
        if row is None:
            return False
        was_active = bool(row.is_active)
        await db.delete(row)
        await db.commit()

        # 删掉正在用的那条：自动接管最新的一条，否则用户会突然「没有模型」
        if was_active:
            fallback = (
                await db.execute(
                    select(UserModelConfig)
                    .where(UserModelConfig.user_id == user_id)
                    .order_by(UserModelConfig.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if fallback:
                fallback.is_active = True
                await db.commit()
        return True

    async def activate(self, db, user_id: str, config_id: int) -> dict | None:
        row = await self._get(db, user_id, config_id)
        if row is None:
            return None
        # 先全置 0 再置 1：同用户只允许一条 active，靠代码保证而不是唯一索引
        # （MySQL 不支持「条件唯一」，加生成列代价更大）
        await db.execute(
            update(UserModelConfig)
            .where(UserModelConfig.user_id == user_id)
            .values(is_active=False)
        )
        row.is_active = True
        await db.commit()
        await db.refresh(row)
        logger.info(f"【模型配置】已切换到 {row.name} model={row.model} user={user_id}")
        return self._to_dict(row)

    async def save_health(
        self, db, user_id: str, config_id: int, health: str, detail: str
    ) -> None:
        row = await self._get(db, user_id, config_id)
        if row is None:
            return
        row.health = health
        row.health_detail = _scrub(detail, row.api_key)
        await db.commit()

    async def _get(self, db, user_id: str, config_id: int) -> UserModelConfig | None:
        return (
            await db.execute(
                select(UserModelConfig).where(
                    UserModelConfig.id == config_id,
                    UserModelConfig.user_id == user_id,
                )
            )
        ).scalar_one_or_none()

    def _to_dict(self, row: UserModelConfig) -> dict:
        """前端视图：密钥打码，其余字段照给。"""
        return {
            "id": row.id,
            "name": row.name,
            "base_url": row.base_url,
            "api_key_masked": mask_key(row.api_key),
            "model": row.model,
            "is_active": bool(row.is_active),
            "send_thinking": bool(row.send_thinking),
            "thinking": bool(row.thinking),
            "send_sampling": bool(row.send_sampling),
            "health": row.health or "unknown",
            "health_detail": row.health_detail or "",
        }

    def _to_plain(self, row: UserModelConfig) -> dict:
        """内部视图：带明文密钥，只用于构造模型。"""
        return {
            "id": row.id,
            "name": row.name,
            "base_url": row.base_url,
            "api_key": row.api_key,
            "model": row.model,
            "send_thinking": bool(row.send_thinking),
            "thinking": bool(row.thinking),
            "send_sampling": bool(row.send_sampling),
        }


model_config_service = ModelConfigService()
