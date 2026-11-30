"""MCP 客户端与网页工具的解析规则。

不连真实 server：这里只锁「返回值怎么解」「连不上怎么说」这两类容易回退的行为。
真实链路由人工起 server 验证（见 §MCP 验证记录）。
"""
import asyncio
import os

import httpx
import pytest

from app.agent.web_tools import _unwrap
from app.services.mcp_client import MCPClient, MCPUnavailable, _parse_body

# ── evaluate 返回值解析 ───────────────────────────────────────────────

def test_只取_result_段落丢掉后面的调试信息():
    """服务端会在结果后面跟两段调试信息，混进正文会毁掉整篇笔记。"""
    raw = (
        '### Result\n"标题\\n\\n正文第一段"\n'
        "### Ran Playwright code\n```js\nawait page.evaluate('x');\n```\n"
        "### Page\n- Page URL: https://example.com/"
    )
    assert _unwrap(raw) == "标题\n\n正文第一段"


def test_result_里的转义换行被还原():
    """不解码就会拿到字面的反斜杠 n，整篇笔记变成一行。"""
    assert _unwrap('### Result\n"A\\nB"') == "A\nB"


def test_没有_result_前缀时原样返回():
    assert _unwrap("纯文本") == "纯文本"


def test_结果为空时返回空串():
    assert _unwrap("") == ""


def test_只有_result_没有后续段落():
    assert _unwrap('### Result\n"内容"') == "内容"


# ── 响应体解析 ────────────────────────────────────────────────────────

def test_解析普通_json_响应():
    resp = httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})
    assert _parse_body(resp) == {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}


def test_解析_sse_帧响应():
    """Streamable HTTP 可能用 SSE 回一条帧，不处理就会当空响应。"""
    body = 'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n\n'
    resp = httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
    assert _parse_body(resp)["result"] == {"ok": True}


def test_空响应体返回_none():
    resp = httpx.Response(202, text="")
    assert _parse_body(resp) is None


def test_非_json_响应返回_none():
    resp = httpx.Response(500, text="<html>oops</html>", headers={"content-type": "text/html"})
    assert _parse_body(resp) is None


# ── 连接参数 ──────────────────────────────────────────────────────────

def test_默认端点用_localhost_而不是_ipv4():
    """server 可能只监听 [::1]；写 127.0.0.1 会「连接被拒绝」，像服务没起。"""
    old = os.environ.pop("MCP_BROWSER_URL", None)
    try:
        assert MCPClient().url == "http://localhost:8931/mcp"
    finally:
        if old is not None:
            os.environ["MCP_BROWSER_URL"] = old


def test_环境变量可覆盖端点且去掉尾部斜杠():
    old = os.environ.get("MCP_BROWSER_URL")
    os.environ["MCP_BROWSER_URL"] = "http://localhost:9999/mcp/"
    try:
        assert MCPClient().url == "http://localhost:9999/mcp"
    finally:
        if old is None:
            os.environ.pop("MCP_BROWSER_URL", None)
        else:
            os.environ["MCP_BROWSER_URL"] = old


def test_请求头必须同时接受_json_和_sse():
    """少写一半会 406，而且报错信息看起来像 server 不兼容。"""
    headers = MCPClient()._headers()
    assert headers["Accept"] == "application/json, text/event-stream"


def test_拿到会话后才附加会话头():
    client = MCPClient()
    assert "Mcp-Session-Id" not in client._headers()
    client._session = "abc"
    assert client._headers()["Mcp-Session-Id"] == "abc"


def test_连不上抛_unavailable_而不是普通异常():
    """这类错误要给用户一句能懂的话，不能漏成堆栈。"""
    client = MCPClient("http://localhost:59999/mcp", timeout=3)

    async def run():
        await client.initialize()

    with pytest.raises(MCPUnavailable):
        asyncio.run(run())
    asyncio.run(client.close())
