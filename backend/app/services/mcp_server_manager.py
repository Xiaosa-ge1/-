"""浏览器 MCP 服务的进程管理：应用启动时拉起，退出时清理。

**为什么要有这一层**：`playwright-mcp` 是个 Node 进程，不是我们的一部分。
没有它，用户就得先开一个命令行窗口跑 `npx ...`，再回来用应用 —— 那不算产品。

**三个设计取舍**：

1. **不阻塞启动**。`npx` 首次要下载包（几十 MB），可能几十秒。所以 `start()`
   只起一个后台任务，就绪与否由 `is_ready` 反映，工具按就绪状态动态注入。
2. **能复用就复用**。如果 8931 上已经有一个（用户自己起的、或上次没杀干净的），
   先探测，能用就直接用 —— 绝不去抢或杀掉不是自己拉起的进程。
3. **失败就降级**。没装 Node、下载失败、超时，都只记日志，应用照常运行，
   只是网页工具不出现。一个增强功能不该让主应用起不来。
"""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from app.core.logger_handler import logger
from app.services.mcp_client import MCPClient

#: 等就绪的上限。首次 npx 下载 + 启动 Chromium 可能接近一分钟
_BOOT_TIMEOUT = 75

#: 探测间隔
_POLL_INTERVAL = 1.0

#: 子进程的工作目录。浏览器服务会在 cwd 里写页面快照（`.playwright-mcp/*.yml`），
#: 留在项目目录会变成一堆没人管、也没被 gitignore 的运行时垃圾。
_WORKDIR = Path(tempfile.gettempdir()) / "ragnotebook-mcp"


def _enabled() -> bool:
    return os.getenv("MCP_BROWSER_ENABLED", "1").lower() in ("1", "true", "yes")


def _port() -> int:
    url = os.getenv("MCP_BROWSER_URL") or "http://localhost:8931/mcp"
    try:
        return urlparse(url).port or 8931
    except ValueError:
        return 8931


class MCPServerManager:
    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._ready = False
        self._task: asyncio.Task | None = None

    @property
    def is_ready(self) -> bool:
        """工具和提示词都看这个 —— 没就绪就当它不存在，不给模型半残的能力。"""
        return self._ready

    # ── 生命周期 ──────────────────────────────────────────────────────

    async def start(self) -> None:
        """只排一个后台任务，立刻返回。启动流程不等它。"""
        if not _enabled():
            logger.info("【MCP】MCP_BROWSER_ENABLED=0，不启动浏览器服务")
            return
        self._task = asyncio.create_task(self._boot(), name="mcp-browser-boot")

    async def _boot(self) -> None:
        try:
            if await self._probe():
                # 用户自己起的、或上次残留的：直接复用，绝不抢端口
                self._ready = True
                logger.info("【MCP】检测到已在运行的浏览器服务，直接复用")
                return

            cmd = self._build_cmd()
            if cmd is None:
                logger.warning("【MCP】没找到 npx（需要 Node.js），网页读取不可用")
                return

            logger.info(f"【MCP】正在启动浏览器服务：{' '.join(cmd)}")
            _WORKDIR.mkdir(parents=True, exist_ok=True)
            self._proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                # 快照写到临时目录，别弄脏项目
                cwd=str(_WORKDIR),
                # Windows 上不加这个会闪一个黑窗口
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )

            for _ in range(_BOOT_TIMEOUT):
                if self._proc.returncode is not None:
                    logger.warning(f"【MCP】浏览器服务启动后退出（code={self._proc.returncode}）")
                    return
                if await self._probe():
                    self._ready = True
                    logger.info("【MCP】浏览器服务已就绪，网页读取可用")
                    return
                await asyncio.sleep(_POLL_INTERVAL)

            logger.warning(f"【MCP】等了 {_BOOT_TIMEOUT} 秒仍未就绪，本次不启用网页读取")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # 任何意外都只降级，不能把应用启动拖down
            logger.warning(f"【MCP】启动浏览器服务失败，已跳过：{e}")

    async def stop(self) -> None:
        self._ready = False
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

        proc, self._proc = self._proc, None
        if proc is None or proc.returncode is not None:
            return

        try:
            if sys.platform == "win32":
                # npx → node → chromium 三层，只 terminate 最外层会留下孤儿浏览器
                # 🔴 必须 to_thread：subprocess.run 是同步阻塞的，taskkill 要等整棵
                #    进程树退出（最长 10s）。直接调会把事件循环占住 —— 观感就是
                #    「点了关闭没反应」，而这正好发生在关应用的路径上。
                await asyncio.to_thread(
                    subprocess.run,
                    ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=10,
                )
            else:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=5)
            logger.info("【MCP】浏览器服务已停止")
        except Exception as e:
            logger.warning(f"【MCP】停止浏览器服务时出错（忽略）：{e}")

    # ── 内部 ──────────────────────────────────────────────────────────

    @staticmethod
    def _build_cmd() -> list[str] | None:
        npx = shutil.which("npx") or shutil.which("npx.cmd")
        if not npx:
            return None
        return [
            npx, "-y", "@playwright/mcp@latest",
            "--port", str(_port()),
            "--headless",
            # 不带 --isolated 会写持久化 profile，第二次启动直接撞
            # 「Browser is already in use」
            "--isolated",
        ]

    @staticmethod
    async def _probe() -> bool:
        """真的握手一次。端口通不代表协议通，这一步比 netstat 可靠。"""
        client = MCPClient()
        try:
            await client.initialize()
            return True
        except Exception:
            return False
        finally:
            await client.close()


mcp_server_manager = MCPServerManager()
