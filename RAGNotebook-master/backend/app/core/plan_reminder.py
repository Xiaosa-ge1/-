"""计划闹钟与回顾提醒的调度器（2026-11-27）。

形态照抄 `memory_audit.py`：本地单进程应用，没有服务器、没装 APScheduler。
「定时」就是一个 asyncio 循环，进程退出任务自然消失。

🔴 为什么不做系统级计划任务：桌面壳关掉就没有常驻进程，注册到 Windows
任务计划反而会出现「应用没开却弹提醒」的怪状态。用户开着应用才提醒，
下次启动补推 12 小时内的（更早的丢弃）。

两件事共用一个循环：
1. 计划闹钟：30 秒扫一次，到点即推；
2. 回顾提醒：24 小时检查一次（启动时也检查），每次最多 3 条。
"""
from __future__ import annotations

import asyncio
import time

from app.core.logger_handler import logger
from app.core.notifier import notify

#: 闹钟扫描间隔。30 秒是可感知延迟的上限，再短只是白烧 CPU。
PLAN_SCAN_SECONDS = 30
#: 回顾检查间隔。🔴 24 小时而不是 6 小时：用户拍板「每天最多推 3 条」，
#: `due_review_nudges` 一次取 3 条，6 小时一次会变成一天 12 条。
REVIEW_SCAN_SECONDS = 24 * 3600


class ReminderScheduler:
    def __init__(
        self,
        plan_interval: float = PLAN_SCAN_SECONDS,
        review_interval: float = REVIEW_SCAN_SECONDS,
        window_hours: int = 12,
    ) -> None:
        self._plan_interval = plan_interval
        self._review_interval = review_interval
        self._window_hours = window_hours
        self._tasks: list[asyncio.Task] = []
        self._started_at: float | None = None

    async def start(self) -> None:
        if self._tasks:
            return
        self._started_at = time.monotonic()
        self._tasks.append(asyncio.create_task(self._plan_loop(), name="plan-reminder"))
        self._tasks.append(asyncio.create_task(self._review_loop(), name="review-nudge"))
        logger.info("计划闹钟与回顾提醒调度已启动")

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - 停机不等结果
                pass
        self._tasks.clear()

    async def _plan_loop(self) -> None:
        # 启动后先等 10 秒：让 note_service 初始化完，别在启动瞬间抢数据库
        await asyncio.sleep(10)
        while True:
            try:
                await self.scan_plans_once()
            except Exception as e:  # noqa: BLE001 - 循环不能死
                logger.warning(f"【闹钟】扫描失败: {e}")
            await asyncio.sleep(self._plan_interval)

    async def _review_loop(self) -> None:
        # 启动时先跑一次（用户可能早上刚开机），之后每 24 小时一次。
        # 一次只取 3 条，所以间隔必须按天算，不能按小时。
        await asyncio.sleep(20)
        while True:
            try:
                await self.scan_reviews_once()
            except Exception as e:  # noqa: BLE001
                logger.warning(f"【回顾提醒】检查失败: {e}")
            await asyncio.sleep(self._review_interval)

    async def scan_plans_once(self) -> int:
        """扫一次到点闹钟。返回推出条数。"""
        from app.core.background_init import init_manager
        from app.db.db_config import AsyncSessionLocal

        await init_manager.note_service_ready.wait()
        async with AsyncSessionLocal() as db:
            items = await init_manager.note_service.due_plan_reminders(
                db, None, window_hours=self._window_hours
            )
            if not items:
                return 0
            # 先标已提醒再发：宁可丢一条，也不要在通知出口报错时每 30 秒重弹一次
            await init_manager.note_service.mark_plan_reminded(
                db, [item["id"] for item in items]
            )
        for item in items:
            notify(item)
        logger.info(f"【闹钟】推出 {len(items)} 条计划提醒")
        return len(items)

    async def scan_reviews_once(self) -> int:
        """扫一次「长期未打开」的笔记与碎片。返回推出条数。"""
        from app.core.background_init import init_manager
        from app.db.db_config import AsyncSessionLocal

        await init_manager.note_service_ready.wait()
        async with AsyncSessionLocal() as db:
            items = await init_manager.note_service.due_review_nudges(db)
            if not items:
                return 0
            await init_manager.note_service.mark_review_nudged(
                db, [item["id"] for item in items]
            )
        for item in items:
            notify(item)
        logger.info(f"【回顾提醒】推出 {len(items)} 条")
        return len(items)


reminder_scheduler = ReminderScheduler()
