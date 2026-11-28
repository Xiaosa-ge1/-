"""内置浏览器的 HTTP 入口。

后端不认识窗口，只做四件事：
1. 判桌面模式（`--browser` 下返回 `unsupported`，不是错误，用 200）；
2. 把 JWT 交给启动器里的浏览器视图（它用这个 token 回写笔记/知识库/历史）；
3. 把 React 上报的矩形转成窗口位置；
4. 读写浏览历史。

真正的窗口在 `browser_window.py`（启动器进程），后端不 import webview。
所有窗口操作都是同步阻塞调用，统一 `asyncio.to_thread` 丢到线程里，
别让一次 `Invoke` 把事件循环卡住。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import browser_host
from app.core.logger_handler import logger
from app.core.success_response import success_response
from app.db.db_config import get_db
from app.services.browser_service import browser_service
from app.utils.auth_utils import get_current_user_id

browser_router = APIRouter(prefix="/browser", tags=["browser"])


class BrowserOpenRequest(BaseModel):
    url: str


class BrowserBounds(BaseModel):
    """React 上报的视口矩形，单位 CSS px。

    `dpr` 用 `window.devicePixelRatio`：WebView2 的控件 Bounds 是设备像素，
    125% 缩放下 1 CSS px = 1.25 设备像素，直接用 CSS 值会让视图偏小一圈。
    """

    x: float = 0
    y: float = 0
    width: float = 0
    height: float = 0
    dpr: float = 1
    visible: bool = True


class VisitPayload(BaseModel):
    url: str
    title: str = ""


def _token_of(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token:
        raise HTTPException(status_code=401, detail="缺少登录凭证")
    return token


async def _call(method: str, *args):
    """把窗口操作丢到线程里执行；控制器不存在时统一 503。"""
    if not browser_host.browser_available():
        raise HTTPException(status_code=503, detail="内置浏览器不可用")
    controller = browser_host.require_controller()
    try:
        return await asyncio.to_thread(getattr(controller, method), *args)
    except Exception as exc:  # noqa: BLE001 —— 窗口层异常要给出可读原因
        logger.error(f"【浏览器】{method} 失败：{exc}", exc_info=True)
        raise HTTPException(status_code=503, detail=f"浏览器操作失败：{exc}") from exc


@browser_router.post("/open")
async def open_browser(
    payload: BrowserOpenRequest,
    request: Request,
    user_id: str = Depends(get_current_user_id),
):
    """确保视图存在并加载地址。`--browser` 模式返回 unsupported。"""
    if not browser_host.browser_available():
        return success_response(
            message="当前是浏览器模式，内置浏览器只在桌面端可用",
            data={"mode": "unsupported"},
        )
    url = (payload.url or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="缺少网址")
    mode = await _call("open", url, _token_of(request))
    logger.info(f"【浏览器】用户 {user_id} 打开：{url}")
    return success_response(data={"mode": mode})


@browser_router.post("/bounds")
async def set_bounds(payload: BrowserBounds, _: str = Depends(get_current_user_id)):
    """React 每次布局变化都上报一次，包含「隐藏」。"""
    await _call(
        "set_bounds",
        payload.x,
        payload.y,
        payload.width,
        payload.height,
        payload.dpr,
        payload.visible,
    )
    return success_response(data={"ok": True})


@browser_router.post("/navigate")
async def navigate(payload: BrowserOpenRequest, _: str = Depends(get_current_user_id)):
    await _call("navigate", payload.url.strip())
    return success_response(data={"ok": True})


@browser_router.post("/back")
async def go_back(_: str = Depends(get_current_user_id)):
    await _call("back")
    return success_response(data={"ok": True})


@browser_router.post("/forward")
async def go_forward(_: str = Depends(get_current_user_id)):
    await _call("forward")
    return success_response(data={"ok": True})


@browser_router.post("/reload")
async def reload_page(_: str = Depends(get_current_user_id)):
    await _call("reload")
    return success_response(data={"ok": True})


@browser_router.post("/home")
async def go_home(_: str = Depends(get_current_user_id)):
    """回首页 = 隐藏视图，网页本身不销毁（回来还在那一页）。"""
    await _call("hide")
    return success_response(data={"ok": True})


@browser_router.get("/state")
async def browser_state(_: str = Depends(get_current_user_id)):
    if not browser_host.browser_available():
        return success_response(data={"mode": "unsupported"})
    return success_response(data=await _call("state"))


# ── 浏览历史 ────────────────────────────────────────────────────────────

@browser_router.get("/history")
async def list_history(
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    items = await browser_service.list_recent(db, user_id)
    return success_response(data={"items": items})


@browser_router.post("/history")
async def record_history(
    payload: VisitPayload,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    """浏览器视图在每次页面加载完成后回写一条。

    鉴权走正常 JWT：视图手里有用户的 token，和它写笔记/知识库是同一条通道。
    """
    _token_of(request)
    url = (payload.url or "").strip()
    if not url:
        return success_response(data={"recorded": False})
    await browser_service.record(db, user_id, url, payload.title)
    return success_response(data={"recorded": True})


@browser_router.delete("/history/{history_id}")
async def delete_history(
    history_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    ok = await browser_service.delete_one(db, user_id, history_id)
    return success_response(data={"deleted": ok})


@browser_router.delete("/history")
async def clear_history(
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_current_user_id),
):
    count = await browser_service.clear(db, user_id)
    logger.info(f"【浏览器】用户 {user_id} 清空历史 {count} 条")
    return success_response(data={"deleted": count})
