"""最小 MCP 客户端（Streamable HTTP）。

**为什么手写而不是用 `mcp` SDK**：只需要三个方法（initialize / tools/list /
tools/call），SDK 带来的是一整套服务端实现和多种传输的抽象。对一个只连单个
server、只读一个网页的场景，那是净负担；而且探针阶段已经用 httpx 把全流程
跑通了，行为完全确定，出问题也好定位。

**三个坑都是实测踩出来的**（见 §MCP 验证记录）：

1. 端点必须是 `/mcp`。`/sse` 是旧版兼容层 —— 它能连上、`initialize` 也成功，
   但发 `notifications/initialized` 时会 400 `Server not initialized`。
   前两步全对、第三步才炸，最容易误判成 client 写错了。
2. POST 必须同时声明 `Accept: application/json, text/event-stream`，否则 406。
3. 服务端可能只监听 IPv6（`[::1]`），配置里要写 `localhost` 而不是 `127.0.0.1`，
   否则报「连接被拒绝」，看起来像服务没起。
"""
from __future__ import annotations

import json
import os
from typing import Any

import httpx

from app.core.logger_handler import logger

_ACCEPT = "application/json, text/event-stream"

#: 浏览器首次启动要拉 Chromium，30 秒不够；连接本身可以短
_DEFAULT_TIMEOUT = 90.0

#: 默认端点。写 localhost 不写 127.0.0.1 —— 见模块开头第 3 条
_DEFAULT_URL = "http://localhost:8931/mcp"


class MCPError(RuntimeError):
    """协议层错误：server 收到了请求，但回了 JSON-RPC error。"""


class MCPUnavailable(MCPError):
    """根本没连上。单独分一类，是为了给用户一句能看懂的话而不是堆栈。"""


def _parse_body(resp: httpx.Response) -> dict | None:
    """Streamable HTTP 的响应可能是纯 JSON，也可能是一条 SSE 帧。"""
    ctype = resp.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        found: dict | None = None
        for line in resp.text.splitlines():
            if not line.startswith("data: "):
                continue
            try:
                found = json.loads(line[6:])
            except json.JSONDecodeError:
                continue
        return found
    if not (resp.text or "").strip():
        return None
    try:
        return resp.json()
    except json.JSONDecodeError:
        return None


class MCPClient:
    """一个 server 一个 client。会话靠 `Mcp-Session-Id` 头维持。"""

    def __init__(self, url: str | None = None, timeout: float = _DEFAULT_TIMEOUT) -> None:
        self.url = (url or os.getenv("MCP_BROWSER_URL") or _DEFAULT_URL).rstrip("/")
        self._timeout = timeout
        self._http: httpx.AsyncClient | None = None
        self._session: str | None = None
        self._ready = False
        self._next_id = 1

    async def _client(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout, connect=8.0),
                # 🔴 本地 server 必须绕开系统代理。开了代理的机器上，HTTP_PROXY
                # 会把 localhost 的请求也劫持走，结果是 502「upstream connect failed」
                # 而不是「连接被拒绝」——排查时会一直以为是 server 没起。
                trust_env=False,
            )
        return self._http

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": _ACCEPT, "Content-Type": "application/json"}
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        return headers

    async def _post(self, payload: dict) -> httpx.Response:
        client = await self._client()
        try:
            return await client.post(self.url, json=payload, headers=self._headers())
        except httpx.ConnectError as e:
            raise MCPUnavailable(
                f"连不上浏览器服务（{self.url}）。它需要单独启动，不是随应用一起起的。"
            ) from e
        except httpx.TimeoutException as e:
            raise MCPUnavailable("浏览器服务响应超时") from e

    @staticmethod
    def _raise_for(body: dict | None, resp: httpx.Response, what: str) -> None:
        if resp.status_code >= 400 or (body and "error" in body):
            err = (body or {}).get("error") or {}
            detail = err.get("message") or f"HTTP {resp.status_code}"
            raise MCPError(f"{what} 失败：{detail}")

    async def initialize(self) -> dict:
        """握手 + 发 initialized 通知。重复调用会重新建会话。"""
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "ragnotebook", "version": "0.1"},
            },
        }
        self._next_id += 1

        resp = await self._post(payload)
        # session 只在 initialize 的响应头里出现一次，后面全靠它
        self._session = resp.headers.get("mcp-session-id") or self._session
        body = _parse_body(resp)
        self._raise_for(body, resp, "initialize")
        if not body or "result" not in body:
            raise MCPError(f"initialize 没有返回结果（HTTP {resp.status_code}）")

        # 规范要求握手后立刻发这个通知，且不带 id；多数 server 回 202
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._ready = True
        info = body["result"]
        logger.info(
            f"【MCP】已连接 {self.url} · 协议 {info.get('protocolVersion')} · "
            f"服务端 {(info.get('serverInfo') or {}).get('name')}"
        )
        return info

    async def _rpc(self, method: str, params: dict | None = None) -> Any:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": self._next_id, "method": method}
        self._next_id += 1
        if params is not None:
            payload["params"] = params

        resp = await self._post(payload)
        body = _parse_body(resp)
        self._raise_for(body, resp, method)
        return (body or {}).get("result")

    async def list_tools(self) -> list[dict]:
        result = await self._rpc("tools/list", {})
        return (result or {}).get("tools") or []

    async def call_tool(self, name: str, arguments: dict) -> str:
        """把 content 数组里的文本拼起来。图片等其它类型暂时丢弃。"""
        result = await self._rpc("tools/call", {"name": name, "arguments": arguments})
        content = (result or {}).get("content") or []
        parts = [c.get("text", "") for c in content if c.get("type") == "text"]
        return "\n".join(p for p in parts if p)

    async def close(self) -> None:
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()
        self._http = None
        self._session = None
        self._ready = False


_client: MCPClient | None = None


def _get_client() -> MCPClient:
    global _client
    if _client is None:
        _client = MCPClient()
    return _client


async def call_mcp_tool(name: str, arguments: dict) -> str:
    """调用一个 MCP 工具。

    server 重启后旧 session 会失效，此时所有调用都报错。所以失败时重置一次
    再试 —— 这是唯一值得自动重试的情况（连不上不重试，重试只会多等几秒）。
    """
    client = _get_client()

    if not client._ready:  # noqa: SLF001 —— 同一个模块内，不额外包一层属性
        await client.initialize()

    try:
        return await client.call_tool(name, arguments)
    except MCPUnavailable:
        raise
    except MCPError as e:
        logger.info(f"【MCP】调用 {name} 失败，重建会话后重试一次：{e}")
        await client.close()
        await client.initialize()
        return await client.call_tool(name, arguments)
