"""内置浏览器窗口的 HTTP 入口。

只做三件事：判桌面模式、把 JWT 从请求头取出来交给启动器、把结果翻译成响应。
窗口本身在启动器进程里创建（`browser_window.py`），后端不 import webview。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.core import browser_host
from app.core.logger_handler import logger
from app.core.success_response import success_response
from app.utils.auth_utils import get_current_user_id

browser_router = APIRouter(prefix="/browser", tags=["browser"])


class BrowserOpenRequest(BaseModel):
    url: str = "https://cn.bing.com"


@browser_router.post("/open")
async def open_browser(
    payload: BrowserOpenRequest,
    request: Request,
    user_id: str = Depends(get_current_user_id),
):
    """打开（或复用）内置浏览器窗口。

    `--browser` 模式返回 `unsupported`，前端把按钮置灰；
    这不是错误，所以用 200。
    """
    if not browser_host.browser_available():
        return success_response(
            message="当前是浏览器模式，内置浏览器只在桌面端可用",
            data={"mode": "unsupported"},
        )

    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token:
        raise HTTPException(status_code=401, detail="缺少登录凭证")

    try:
        mode = browser_host.open_browser(payload.url.strip(), token)
    except Exception as exc:  # noqa: BLE001 —— 窗口创建失败要给出可读原因
        logger.error(f"【浏览器】打开窗口失败：{exc}", exc_info=True)
        raise HTTPException(status_code=503, detail=f"打开浏览器窗口失败：{exc}") from exc

    logger.info(f"【浏览器】用户 {user_id} 打开窗口：{payload.url}")
    return success_response(data={"mode": mode})
