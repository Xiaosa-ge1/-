"""记忆审计调度。

🔴 为什么不是定时任务框架：本项目是「本地启动的单进程应用」，没有服务器、
没装 APScheduler。所谓「定时审计」就是**应用连续运行到设定时长后触发一次**，
用进程内 asyncio 任务实现即可；进程退出，任务自然消失。

🔴 审计报告不落库：`runs` / `last_report` 都是**内存态**，只用于日志与健康检查。
不建审计表、不写文件快照。

两个触发点（都可配置）：
1. 启动时一次 —— `MEMORY_AUDIT_ON_STARTUP`（默认开）
2. 运行满 N 小时一次 —— `MEMORY_AUDIT_INTERVAL_HOURS`（默认 4，填 0 关闭）
"""
from __future__ import annotations

import asyncio
import time
from contextlib import suppress
from datetime import datetime

from app.core.logger_handler import logger
from app.services.memory_service import MemoryConfig, memory_service


class MemoryAuditScheduler:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._startup_task: asyncio.Task | None = None
        self._started_at: float | None = None
        # 以下三个字段都是内存态，**不落库**
        self.runs = 0
        self.last_report: dict | None = None
        self.last_run_at: datetime | None = None

    # ── 单次执行 ────────────────────────────────────────────────────

    async def run_once(self, reason: str = "manual") -> dict | None:
        """跑一轮审计。异常只记日志，绝不影响调用方。"""
        cfg = MemoryConfig.from_env()
        if not cfg.enabled:
            logger.info(f"【记忆审计】{reason} 跳过：MEMORY_ENABLED=0")
            return None

        from app.db.db_config import AsyncSessionLocal

        started = time.monotonic()
        try:
            async with AsyncSessionLocal() as db:
                report = await memory_service.audit_all(db)
        except Exception as e:
            logger.error(f"【记忆审计】{reason} 失败（不影响主流程）: {e}", exc_info=True)
            return None

        self.runs += 1
        self.last_report = report
        self.last_run_at = datetime.now()
        logger.info(f"【记忆审计】{reason} 完成，耗时 {time.monotonic() - started:.2f}s，报告 {report}")
        return report

    # ── 生命周期 ────────────────────────────────────────────────────

    async def start(self) -> None:
        cfg = MemoryConfig.from_env()
        if not cfg.enabled:
            logger.info("【记忆审计】MEMORY_ENABLED=0，调度未启动")
            return

        self._started_at = time.monotonic()

        if cfg.audit_on_startup:
            # 放后台跑：审计要查库，不能阻塞启动
            self._startup_task = asyncio.create_task(self.run_once("startup"))

        if cfg.audit_interval_hours > 0:
            interval = cfg.audit_interval_hours * 3600
            self._task = asyncio.create_task(self._loop(interval))
            logger.info(f"【记忆审计】定时审计已启动：每 {cfg.audit_interval_hours:g} 小时一次")
        else:
            logger.info("【记忆审计】MEMORY_AUDIT_INTERVAL_HOURS<=0，仅执行启动审计")

    async def _loop(self, interval: float) -> None:
        """按**启动时刻**对齐，而不是「审计完成后重新计时」。

        后者会让审计本身的耗时不断累积，跑一天就漂出去几十分钟。
        """
        base = self._started_at or time.monotonic()
        next_at = base + interval
        while True:
            delay = next_at - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)

            await self.run_once("scheduled")

            next_at += interval
            # 审计耗时超过一个周期时，不要连发补跑
            if next_at <= time.monotonic():
                next_at = time.monotonic() + interval

    async def stop(self) -> None:
        for task in (self._task, self._startup_task):
            if task and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        self._task = None
        self._startup_task = None

    # ── 只读状态（给健康检查/测试用，不落库） ───────────────────────

    def status(self) -> dict:
        cfg = MemoryConfig.from_env()
        return {
            "enabled": cfg.enabled,
            "interval_hours": cfg.audit_interval_hours,
            "audit_on_startup": cfg.audit_on_startup,
            "running": bool(self._task and not self._task.done()),
            "runs": self.runs,
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "last_report": self.last_report,
        }


memory_audit_scheduler = MemoryAuditScheduler()
