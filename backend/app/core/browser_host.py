"""内置浏览器视图的进程内注册表（2026-11-27 改为内嵌版）。

后端接口不能直接 `import webview`：浏览器模式（`--browser`）下根本没有 GUI，
而且后端不该知道窗口长什么样。启动器把窗口对象注册进来，接口只转调。

和上一版的区别：不再是「开一个独立窗口」，而是**把浏览器视图嵌进主窗口**，
所以除了 open，还需要 set_bounds（React 上报位置）、navigate/back/reload
和 state。注册表为空时接口返回 `unsupported`，前端据此降级到系统浏览器。
"""
from __future__ import annotations

#: 由启动器注册：一个带 open / set_bounds / navigate / state 方法的对象
_controller: object | None = None


def set_browser_controller(controller: object | None) -> None:
    global _controller
    _controller = controller


def browser_available() -> bool:
    return _controller is not None


def require_controller():
    if _controller is None:
        raise RuntimeError("当前不是桌面壳，无法使用内置浏览器")
    return _controller
