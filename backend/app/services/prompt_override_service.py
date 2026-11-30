"""提示词覆盖的读写 + 安全填充。

🔴 为什么不用 `str.format`：用户改写的提示词里可能带 `{`（举例、JSON 片段），
`format` 遇到未知占位符会抛 KeyError，整次生成直接失败，而用户完全看不出
是自己多打了一个大括号。这里只替换**已知占位符**，其余原样保留。
"""
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user_prompt_override import UserPromptOverride

#: 允许用户覆盖的模板。白名单而不是任意 key：这张表若被塞进不存在的 key，
#: 排查时会误以为是配置问题。
#:
#: `write_assist_instruction` 存的不是整段模板，而是「润色要求」这一段话 ——
#: 复用这张表是为了避免为一个 200 字的设置项再建一张表。
ALLOWED_PROMPT_KEYS = {"daily_summary", "write_assist_instruction"}

#: 单条提示词上限。4000 字足够写清口径，再长多半是把整篇示例贴进来了。
MAX_PROMPT_CHARS = 4000


def render_prompt_template(template: str, **values: str) -> str:
    """只替换已知的 `{key}` 占位符，其余原样保留（纯函数，便于单测）。"""
    rendered = template or ""
    for key, value in values.items():
        rendered = rendered.replace("{" + key + "}", value or "")
    return rendered


class PromptOverrideService:
    async def get(self, db: AsyncSession, user_id: str, key: str) -> str | None:
        if key not in ALLOWED_PROMPT_KEYS:
            return None
        row = (await db.execute(
            select(UserPromptOverride).where(
                UserPromptOverride.user_id == user_id,
                UserPromptOverride.prompt_key == key,
            )
        )).scalar_one_or_none()
        return row.content if row and (row.content or "").strip() else None

    async def save(
        self, db: AsyncSession, user_id: str, key: str, content: str
    ) -> dict:
        if key not in ALLOWED_PROMPT_KEYS:
            return {"saved": False, "message": "这个提示词不支持自定义"}
        text = (content or "").strip()
        if not text:
            return {"saved": False, "message": "内容不能为空，清空请用「恢复默认」"}
        text = text[:MAX_PROMPT_CHARS]

        row = (await db.execute(
            select(UserPromptOverride).where(
                UserPromptOverride.user_id == user_id,
                UserPromptOverride.prompt_key == key,
            )
        )).scalar_one_or_none()
        if row is None:
            db.add(UserPromptOverride(user_id=user_id, prompt_key=key, content=text))
        else:
            row.content = text
        await db.commit()
        return {"saved": True, "content": text, "is_custom": True}

    async def reset(self, db: AsyncSession, user_id: str, key: str) -> bool:
        if key not in ALLOWED_PROMPT_KEYS:
            return False
        await db.execute(delete(UserPromptOverride).where(
            UserPromptOverride.user_id == user_id,
            UserPromptOverride.prompt_key == key,
        ))
        await db.commit()
        return True


prompt_override_service = PromptOverrideService()
