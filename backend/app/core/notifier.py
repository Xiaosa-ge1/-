"""跨层通知总线（2026-11-27）。

后端调度器（计划闹钟、回顾提醒）不知道页面在哪，也不该 import launcher。
启动器把「怎么弹」注册进来，后端只管发。

🔴 同进程直接调用，不走 HTTP：`launcher.py` 和 uvicorn 在同一个 Python 进程里，
走本地接口还要处理鉴权与端口，纯属自找麻烦。

出口有两个，各自注册：
- 桌面壳：托盘气泡 + `evaluate_js` 推页面（`launcher.attach_voice_window` 里注册）
- 浏览器：没有 sink，前端每 60 秒拉 `/note/plans/reminders` 兜底
"""
from __future__ import annotations

from collections.abc import Callable

from app.core.logger_handler import logger

#: 一个 sink = 一个出口。签名固定为 `(payload: dict) -> None`，
#: payload 至少含 `kind`（plan / review）、`id`、`title`、`detail`。
_sinks: list[Callable[[dict], None]] = []


def register_sink(sink: Callable[[dict], None]) -> None:
    """注册一个出口。重复注册同一个函数会被忽略。"""
    if sink not in _sinks:
        _sinks.append(sink)


def unregister_sink(sink: Callable[[dict], None]) -> None:
    if sink in _sinks:
        _sinks.remove(sink)


def notify(payload: dict) -> None:
    """广播给所有出口。

    🔴 单个出口失败不能影响其他出口，更不能把调度循环打挂 ——
    托盘图标在某些 Windows 环境下会拒绝 NIF_INFO，那不该导致闹钟彻底不响。
    """
    if not _sinks:
        logger.debug(f"【通知】无出口，丢弃 {payload.get('kind')} {payload.get('title')}")
        return
    for sink in list(_sinks):
        try:
            sink(payload)
        except Exception as e:  # noqa: BLE001 - 通知失败必须吞掉
            logger.warning(f"【通知】出口执行失败: {e}")


def sink_count() -> int:
    """给测试与自检用：当前注册了几个出口。"""
    return len(_sinks)
