"""浏览器服务进程管理的规则。

不真的拉起进程：只锁「命令怎么拼」「端口从哪来」「默认开还是关」这几条 ——
它们每一条都对应一个踩过的坑，删掉任意一条都会让功能在某些机器上静默失效。
"""
import os

from app.services import mcp_server_manager as mod
from app.services.mcp_server_manager import MCPServerManager


def test_默认启用_打开应用就能读网页():
    old = os.environ.pop("MCP_BROWSER_ENABLED", None)
    try:
        assert mod._enabled() is True
    finally:
        if old is not None:
            os.environ["MCP_BROWSER_ENABLED"] = old


def test_可以关掉():
    old = os.environ.get("MCP_BROWSER_ENABLED")
    os.environ["MCP_BROWSER_ENABLED"] = "0"
    try:
        assert mod._enabled() is False
    finally:
        if old is None:
            os.environ.pop("MCP_BROWSER_ENABLED", None)
        else:
            os.environ["MCP_BROWSER_ENABLED"] = old


def test_端口从地址里解析():
    old = os.environ.get("MCP_BROWSER_URL")
    os.environ["MCP_BROWSER_URL"] = "http://localhost:9999/mcp"
    try:
        assert mod._port() == 9999
    finally:
        if old is None:
            os.environ.pop("MCP_BROWSER_URL", None)
        else:
            os.environ["MCP_BROWSER_URL"] = old


def test_地址里没写端口时用默认值():
    old = os.environ.get("MCP_BROWSER_URL")
    os.environ["MCP_BROWSER_URL"] = "http://localhost/mcp"
    try:
        assert mod._port() == 8931
    finally:
        if old is None:
            os.environ.pop("MCP_BROWSER_URL", None)
        else:
            os.environ["MCP_BROWSER_URL"] = old


def test_命令必须带_isolated():
    """不带会写持久化 profile，第二次启动直接撞 Browser is already in use。"""
    cmd = MCPServerManager._build_cmd()
    assert cmd is not None
    assert "--isolated" in cmd
    assert "--headless" in cmd
    assert "--port" in cmd


def test_找不到_npx_时返回_none_而不是抛异常(monkeypatch):
    monkeypatch.setattr(mod.shutil, "which", lambda _: None)
    assert MCPServerManager._build_cmd() is None


def test_没就绪时_is_ready_为假():
    """工具和提示词都看这个开关，默认必须是假 —— 否则会给模型一个调不通的工具。"""
    assert MCPServerManager().is_ready is False
