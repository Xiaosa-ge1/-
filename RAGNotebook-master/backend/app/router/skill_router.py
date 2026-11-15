"""技能管理 API —— 列表 / 详情 / 个性化保存 / 开关 / 恢复默认。

**为什么只允许「改造」不允许「新建」**：自建技能会与内置技能抢触发词，
而 `match()` 只做最长匹配，同长同词时结果取决于遍历顺序 —— 同一句话会时好时坏。
所以这里的 `name` 永远是内置技能名，只覆盖它的描述 / 触发词 / 正文。

**为什么详情要同时返回内置原文和生效版**：编辑器是并排对照的。
只给生效版，用户改到第三版就记不住原来说什么了，「恢复默认」也就成了赌博。
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.success_response import success_response
from app.db.db_config import get_db
from app.services import skill_override_service
from app.services.skill_service import skill_service, template_hash
from app.utils.auth_utils import get_current_user_id

skill_router = APIRouter(prefix="/skill", tags=["skill"])

# 上限都是防呆，不是产品规则：技能正文会随每一轮注入，写太长等于每轮多付费
_MAX_BODY = 8000
_MAX_DESC = 60
_MAX_TRIGGERS = 20
_MAX_TRIGGER_LEN = 20


class SkillSaveBody(BaseModel):
    description: str = ""
    triggers: list[str] = Field(default_factory=list)
    body: str
    enabled: bool = True


class SkillToggleBody(BaseModel):
    enabled: bool


def _clean_triggers(raw: list[str]) -> list[str]:
    """去空、去重、控长。

    单字触发词直接拒绝：它会在任意句子里命中（「乱」命中「打乱」），
    而用户几乎不可能自己归因到「是那个单字触发词干的」。
    """
    seen: list[str] = []
    for item in raw:
        word = (item or "").strip()
        if not word or word in seen:
            continue
        if len(word) < 2:
            raise HTTPException(400, f"触发词「{word}」太短，至少两个字，否则几乎每句话都会命中")
        if len(word) > _MAX_TRIGGER_LEN:
            raise HTTPException(400, f"触发词「{word}」超过 {_MAX_TRIGGER_LEN} 字")
        seen.append(word)

    if len(seen) > _MAX_TRIGGERS:
        raise HTTPException(400, f"触发词最多 {_MAX_TRIGGERS} 个")
    return seen


def _brief(name: str, base, ov) -> dict:
    return {
        "name": name,
        # 界面显示这个；name 是模型和工具用的英文键，两者别混
        "title": base.title,
        "description": (ov.description or base.description) if ov else base.description,
        "triggers": list(ov.triggers) if ov else list(base.triggers),
        "enabled": ov.enabled if ov else True,
        "customized": ov is not None,
        # 用户改的那份是基于旧版正文 → 提示「模板有更新」，但不自动覆盖他的版本
        "template_outdated": bool(
            ov and ov.template_hash and ov.template_hash != template_hash(base.body)
        ),
    }


@skill_router.get("/list")
async def list_skills(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """三个内置技能 + 当前用户改过什么。前端的「AI 能力」卡片就吃这份数据。"""
    overrides = await skill_override_service.as_map(db, user_id)
    items = [_brief(s.name, s, overrides.get(s.name)) for s in skill_service.list_skills()]
    return success_response(data={"items": items})


@skill_router.get("/{name}")
async def get_skill(
    name: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """编辑器要的两份正文：内置原文（对照）+ 当前生效版（可编辑）。"""
    base = skill_service.get(name)
    if base is None:
        raise HTTPException(404, f"没有这个技能：{name}")

    overrides = await skill_override_service.as_map(db, user_id)
    ov = overrides.get(name)

    return success_response(data={
        **_brief(name, base, ov),
        "body": ov.body if ov else base.body,
        "builtin": {
            "description": base.description,
            "triggers": list(base.triggers),
            "body": base.body,
        },
    })


@skill_router.put("/{name}")
async def save_skill(
    name: str,
    payload: SkillSaveBody,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    body = (payload.body or "").strip()
    if not body:
        raise HTTPException(400, "正文不能为空")
    if len(body) > _MAX_BODY:
        raise HTTPException(400, f"正文超过 {_MAX_BODY} 字，这段内容会随每轮对话一起发给模型")
    if len(payload.description or "") > _MAX_DESC:
        raise HTTPException(400, f"一句话说明最多 {_MAX_DESC} 字")

    row = await skill_override_service.save(
        db, user_id, name,
        description=payload.description,
        triggers=_clean_triggers(payload.triggers),
        body=body,
        enabled=payload.enabled,
    )
    if row is None:
        raise HTTPException(404, f"没有这个技能：{name}")

    return success_response(message="已保存", data={"name": name})


@skill_router.post("/{name}/enabled")
async def toggle_skill(
    name: str,
    payload: SkillToggleBody,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """关掉 = 不再自动注入、不再被触发词唤起；对话框里仍然可以手动选它。"""
    ok = await skill_override_service.set_enabled(db, user_id, name, payload.enabled)
    if not ok:
        raise HTTPException(404, f"没有这个技能：{name}")
    return success_response(message="已更新", data={"name": name, "enabled": payload.enabled})


@skill_router.delete("/{name}")
async def reset_skill(
    name: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """恢复默认：删掉覆盖行，回到随代码走的那份。重复调用不报错。"""
    await skill_override_service.reset(db, user_id, name)
    return success_response(message="已恢复默认", data={"name": name})
