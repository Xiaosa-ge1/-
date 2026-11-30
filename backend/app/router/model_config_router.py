"""自定义对话模型配置 API。

三条原则：
1. **密钥不回传**：任何响应里只有 `api_key_masked`；
2. **切换不重启**：`activate` 只改一条记录，下一轮对话自然生效；
3. **保存前先自检**：工具调用能力必须当场验，不能等用户发现「它不查笔记了」。
"""
from fastapi import Depends
from fastapi.routing import APIRouter
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.success_response import success_response
from app.db.db_config import get_db
from app.services.model_config_service import (
    model_config_service,
    normalize_base_url,
    probe,
)
from app.utils.auth_utils import get_current_user_id

model_config_router = APIRouter(prefix="/model-config", tags=["model-config"])


class ConfigBody(BaseModel):
    """创建/更新共用。更新时 api_key 留空表示不改。"""

    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    send_thinking: bool | None = None
    thinking: bool | None = None
    send_sampling: bool | None = None


class ProbeBody(BaseModel):
    base_url: str
    api_key: str
    model: str
    send_thinking: bool = False
    thinking: bool = True
    send_sampling: bool = True


@model_config_router.get("/list")
async def list_configs(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    items = await model_config_service.list_configs(db, user_id)
    return success_response(data={
        "items": items,
        "active_id": next((i["id"] for i in items if i["is_active"]), None),
    })


@model_config_router.post("")
async def create_config(
    body: ConfigBody,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    if not body.base_url or not body.api_key or not body.model:
        return success_response(message="Base URL、密钥、模型名都必填")
    try:
        normalize_base_url(body.base_url)
    except ValueError as e:
        return success_response(message=str(e))

    item = await model_config_service.create(db, user_id, body.model_dump(exclude_none=True))
    return success_response(data=item, message="已添加")


@model_config_router.patch("/{config_id}")
async def update_config(
    config_id: int,
    body: ConfigBody,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    payload = body.model_dump(exclude_none=True)
    try:
        item = await model_config_service.update(db, user_id, config_id, payload)
    except ValueError as e:
        return success_response(message=str(e))
    if item is None:
        return success_response(message="配置不存在")
    return success_response(data=item, message="已保存")


@model_config_router.delete("/{config_id}")
async def delete_config(
    config_id: int,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    ok = await model_config_service.delete(db, user_id, config_id)
    if not ok:
        return success_response(message="配置不存在")
    return success_response(message="已删除")


@model_config_router.post("/{config_id}/activate")
async def activate_config(
    config_id: int,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    item = await model_config_service.activate(db, user_id, config_id)
    if item is None:
        return success_response(message="配置不存在")
    return success_response(data=item, message="已切换，下一句话生效")


@model_config_router.post("/{config_id}/test")
async def test_saved_config(
    config_id: int,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """用已存的密钥自检：前端不需要为了测试再让用户填一次密钥。"""
    cfg = await model_config_service.get_plain(db, user_id, config_id)
    if cfg is None:
        return success_response(message="配置不存在")

    health, detail = await probe(
        base_url=cfg["base_url"],
        api_key=cfg["api_key"],
        model=cfg["model"],
        send_thinking=cfg["send_thinking"],
        thinking=cfg["thinking"],
        send_sampling=cfg["send_sampling"],
    )
    await model_config_service.save_health(db, user_id, config_id, health, detail)
    return success_response(
        data={"health": health, "detail": detail},
        message="连接正常" if health == "ok" else detail,
    )


@model_config_router.post("/test")
async def test_draft_config(
    body: ProbeBody,
    user_id: str = Depends(get_current_user_id),
):
    """新建前先测：此时还没入库，密钥由表单直接带上来。"""
    try:
        base_url = normalize_base_url(body.base_url)
    except ValueError as e:
        return success_response(message=str(e))

    health, detail = await probe(
        base_url=base_url,
        api_key=body.api_key,
        model=body.model,
        send_thinking=body.send_thinking,
        thinking=body.thinking,
        send_sampling=body.send_sampling,
    )
    return success_response(
        data={"health": health, "detail": detail},
        message="连接正常" if health == "ok" else detail,
    )
