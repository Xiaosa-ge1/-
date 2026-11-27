"""浏览器窗口的进程内注册表（2026-11-27）。

后端接口不能直接 `import webview`：浏览器模式（`--browser`）下根本没有 GUI，
而且后端不应该知道窗口长什么样。启动器在 GUI 就绪后把「开门函数」注册进来，
接口只问两件事：能不能开、开。

注册表为空时接口返回 `unsupported`，前端据此置灰，不报错。
"""
from __future__ import annotations

from collections.abc import Callable

#: (url, token) -> 模式字符串（"desktop"）
_opener: Callable[[str, str], str] | None = None


def set_browser_opener(opener: Callable[[str, str], str] | None) -> None:
    global _opener
    _opener = opener


def browser_available() -> bool:
    return _opener is not None


def open_browser(url: str, token: str) -> str:
    if _opener is None:
        raise RuntimeError("当前不是桌面壳，无法打开内置浏览器")
    return _opener(url, token)
