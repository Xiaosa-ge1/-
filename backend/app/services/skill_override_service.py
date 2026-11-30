"""技能覆盖层的读写。

`skill_service` 刻意保持「纯逻辑、不碰数据库」，这样它能被单测直接构造；
本模块负责把 `user_skill_overrides` 表读成它认识的 `dict[str, SkillOverride]`。

**只允许覆盖内置技能**：`name` 必须是 `app/skills/*.md` 里已经存在的技能。
不校验的话，用户能造出一个只有自己看得到、正文没人维护的「幽灵技能」，
而且它的触发词会一直参与匹配。
"""
from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger_handler import logger
from app.models.user_skill import UserSkillOverride
from app.services.skill_service import (
    SkillOverride,
    parse_triggers,
    skill_service,
    template_hash,
)


def _join(triggers: list[str] | tuple[str, ...] | str) -> str:
    """统一存成逗号分隔的字符串 —— 读的时候能按同一套规则切回来。"""
    if isinstance(triggers, str):
        return ",".join(parse_triggers(triggers))
    return ",".join(t.strip() for t in triggers if t and t.strip())


async def as_map(db: AsyncSession, user_id: str | None) -> dict[str, SkillOverride]:
    """某个用户的覆盖表。没有 user_id（评测 / 内部调用）就返回空，行为退回内置。"""
    if not user_id:
        return {}

    rows = (await db.execute(
        select(UserSkillOverride).where(UserSkillOverride.user_id == user_id)
    )).scalars().all()

    return {
        row.name: SkillOverride(
            description=row.description or "",
            triggers=parse_triggers(row.triggers),
            body=row.body,
            enabled=bool(row.enabled),
            template_hash=row.template_hash or "",
        )
        for row in rows
    }


async def get_row(db: AsyncSession, user_id: str, name: str) -> UserSkillOverride | None:
    return (await db.execute(
        select(UserSkillOverride).where(
            UserSkillOverride.user_id == user_id,
            UserSkillOverride.name == name,
        )
    )).scalar_one_or_none()


async def save(
    db: AsyncSession,
    user_id: str,
    name: str,
    *,
    description: str,
    triggers: list[str] | tuple[str, ...] | str,
    body: str,
    enabled: bool = True,
) -> UserSkillOverride | None:
    """保存一份覆盖。`name` 不是内置技能时返回 None（调用方据此回 400）。"""
    base = skill_service.get(name)
    if base is None:
        return None

    text = (body or "").strip()
    if not text:
        return None

    row = await get_row(db, user_id, name)
    if row is None:
        row = UserSkillOverride(user_id=user_id, name=name)
        db.add(row)

    row.description = (description or "").strip()[:255]
    row.triggers = _join(triggers)[:500]
    row.body = text
    row.enabled = enabled
    # 记下这次改造是基于哪一版内置正文 —— 现在不用，留给以后提示模板更新
    row.template_hash = template_hash(base.body)

    await db.commit()
    await db.refresh(row)
    logger.info(f"【技能】用户 {user_id[:8]} 保存了 {name} 的个性化版本")
    return row


async def set_enabled(
    db: AsyncSession, user_id: str, name: str, enabled: bool
) -> bool:
    """只切开关。没有覆盖行时基于内置建一份，正文原样带过来。

    这样「关掉」不需要用户先点「改成我的」，否则开关会变成一个隐藏的入门条件。
    """
    row = await get_row(db, user_id, name)
    if row is None:
        base = skill_service.get(name)
        if base is None:
            return False
        row = UserSkillOverride(
            user_id=user_id,
            name=name,
            description=base.description,
            triggers=",".join(base.triggers),
            body=base.body,
            template_hash=template_hash(base.body),
        )
        db.add(row)

    row.enabled = enabled
    await db.commit()
    return True


async def reset(db: AsyncSession, user_id: str, name: str) -> bool:
    """恢复默认 = 删掉覆盖行。没有这行也算成功（幂等）。"""
    result = await db.execute(
        delete(UserSkillOverride).where(
            UserSkillOverride.user_id == user_id,
            UserSkillOverride.name == name,
        )
    )
    await db.commit()
    logger.info(f"【技能】用户 {user_id[:8]} 恢复了 {name} 的默认版本")
    return result.rowcount > 0
