"""浏览历史的读写。

只有一件事需要小心：**同一个地址要合并成一行**。
用户一天点开同一篇博客五遍，历史里应该是一条「访问 5 次」，
不是五条同名条目 —— 列表是用来「点回去」的，不是访问日志。
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.browser_history import BrowserHistory

#: 列表最多返回多少条。侧栏就那么大，超过这个数用户只会用过滤而不是滚。
HISTORY_LIMIT = 300
#: 标题截断长度。有些站点的 <title> 会把整段正文塞进来。
TITLE_MAX = 200
#: 地址截断长度，防超长 URL 撑爆行。
URL_MAX = 2000


def url_digest(url: str) -> str:
    return hashlib.sha1(url.strip().encode("utf-8")).hexdigest()


def normalize(url: str) -> str:
    return (url or "").strip()[:URL_MAX]


class BrowserService:
    async def record(
        self,
        db: AsyncSession,
        user_id: str,
        url: str,
        title: str | None = None,
    ) -> None:
        """记一次访问。同地址只更新时间与次数。"""
        target = normalize(url)
        if not target or target.startswith(("about:", "data:", "chrome://", "edge://")):
            return
        digest = url_digest(target)
        row = (await db.execute(
            select(BrowserHistory).where(
                BrowserHistory.user_id == user_id,
                BrowserHistory.url_hash == digest,
            )
        )).scalar_one_or_none()

        if row is None:
            db.add(BrowserHistory(
                id=uuid.uuid4().hex,
                user_id=user_id,
                url=target,
                url_hash=digest,
                title=(title or "").strip()[:TITLE_MAX] or None,
                visit_count=1,
                visited_at=datetime.now(),
            ))
        else:
            row.visited_at = datetime.now()
            row.visit_count = int(row.visit_count or 1) + 1
            # 标题可能这次才拿到（首屏是骨架屏），空值不要覆盖已有的
            fresh = (title or "").strip()[:TITLE_MAX]
            if fresh:
                row.title = fresh
        await db.commit()

    async def list_recent(
        self, db: AsyncSession, user_id: str, limit: int = HISTORY_LIMIT
    ) -> list[dict]:
        rows = (await db.execute(
            select(BrowserHistory)
            .where(BrowserHistory.user_id == user_id)
            .order_by(BrowserHistory.visited_at.desc())
            .limit(min(limit, HISTORY_LIMIT))
        )).scalars().all()
        return [
            {
                "id": row.id,
                "url": row.url,
                "title": row.title or "",
                "visit_count": int(row.visit_count or 1),
                "visited_at": row.visited_at.isoformat() if row.visited_at else None,
            }
            for row in rows
        ]

    async def delete_one(self, db: AsyncSession, user_id: str, history_id: str) -> bool:
        result = await db.execute(
            delete(BrowserHistory).where(
                BrowserHistory.id == history_id,
                BrowserHistory.user_id == user_id,
            )
        )
        await db.commit()
        return bool(result.rowcount)

    async def clear(self, db: AsyncSession, user_id: str) -> int:
        result = await db.execute(
            delete(BrowserHistory).where(BrowserHistory.user_id == user_id)
        )
        await db.commit()
        return int(result.rowcount or 0)


browser_service = BrowserService()
