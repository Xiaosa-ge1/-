"""自定义模型配置：地址校验、密钥打码、自检分类、切换语义。

不依赖数据库：DB 用轻量桩（项目不引 aiosqlite，见 test_stats_service.py 的约定）。
真实网关的连通性由人工「测试连接」验证，单测只管规则。
"""
import asyncio
import re
from types import SimpleNamespace

import pytest

from app.models.user_model_config import UserModelConfig
from app.services import model_config_service as mcs
from app.services.model_config_service import (
    ModelConfigService,
    _classify_error,
    _scrub,
    mask_key,
    normalize_base_url,
)

# ── 纯函数 ────────────────────────────────────────────────────────────

def test_base_url_只接受_http_或_https():
    with pytest.raises(ValueError):
        normalize_base_url("ftp://example.com")
    with pytest.raises(ValueError):
        normalize_base_url("example.com/v1")
    with pytest.raises(ValueError):
        normalize_base_url("")


def test_base_url_去掉尾部斜杠():
    assert normalize_base_url("https://api.example.com/v1/") == "https://api.example.com/v1"


def test_密钥打码不留原文():
    masked = mask_key("sk-1234567890abcdef")
    assert masked == "sk-1****cdef"
    assert "567890" not in masked


def test_短密钥整体打码():
    assert mask_key("abc") == "****"


def test_错误信息里的密钥被抹掉():
    text = _scrub("Invalid api key: sk-secret-123456", "sk-secret-123456")
    assert "sk-secret-123456" not in text
    assert "****" in text


def test_401_归为密钥被拒():
    error = Exception("Unauthorized")
    error.status_code = 401
    health, detail = _classify_error(error, "k")
    assert health == "auth_failed"
    assert "401" in detail


def test_400_含_thinking_时提示关掉开关():
    error = Exception("unknown field enable_thinking")
    error.status_code = 400
    health, detail = _classify_error(error, "k")
    assert health == "bad_request"
    assert "thinking" in detail


def test_超时归为连不上():
    health, _ = _classify_error(Exception("Request timed out."), "k")
    assert health == "unreachable"


# ── 自检 ──────────────────────────────────────────────────────────────

def _patch_llm(monkeypatch, *, tool_calls=None, raises: Exception | None = None):
    class _Fake:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def bind_tools(self, tools):
            return self

        async def ainvoke(self, _message):
            if raises:
                raise raises
            return SimpleNamespace(tool_calls=tool_calls or [])

    monkeypatch.setattr("langchain_openai.ChatOpenAI", _Fake)


def test_返回工具调用即通过(monkeypatch):
    _patch_llm(monkeypatch, tool_calls=[{"name": "ping", "args": {"text": "ok"}}])
    health, detail = asyncio.run(
        mcs.probe(base_url="https://x/v1", api_key="k", model="m")
    )
    assert health == "ok"
    assert "工具" in detail


def test_没有工具调用要明确说出来(monkeypatch):
    """「能连上」不等于「能当 Agent 用」，这是最容易踩的坑。"""
    _patch_llm(monkeypatch, tool_calls=[])
    health, detail = asyncio.run(
        mcs.probe(base_url="https://x/v1", api_key="k", model="m")
    )
    assert health == "no_tool_call"
    assert "退化成普通问答" in detail


def test_自检不重试(monkeypatch):
    captured = {}

    class _Fake:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def bind_tools(self, tools):
            return self

        async def ainvoke(self, _message):
            return SimpleNamespace(tool_calls=[{"name": "ping", "args": {}}])

    monkeypatch.setattr("langchain_openai.ChatOpenAI", _Fake)
    asyncio.run(mcs.probe(base_url="https://x/v1", api_key="k", model="m"))
    assert captured["max_retries"] == 0, "网关配错时会重试三次，测试连接会转一分钟"
    assert "extra_body" not in captured, "默认不发 enable_thinking，第三方网关会 400"


def test_打开开关才发_thinking(monkeypatch):
    captured = {}

    class _Fake:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def bind_tools(self, tools):
            return self

        async def ainvoke(self, _message):
            return SimpleNamespace(tool_calls=[])

    monkeypatch.setattr("langchain_openai.ChatOpenAI", _Fake)
    asyncio.run(
        mcs.probe(
            base_url="https://x/v1", api_key="k", model="m",
            send_thinking=True, thinking=False,
        )
    )
    assert captured["extra_body"] == {"enable_thinking": False}


# ── 服务层（DB 桩）──────────────────────────────────────────────────

class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None


class _DB:
    """够用的桩：只支持本服务用到的 select / update / add / delete。"""

    def __init__(self, rows=None):
        self.rows: list[UserModelConfig] = list(rows or [])
        self.commits = 0
        self._next_id = 1

    async def execute(self, stmt):
        sql = str(stmt)
        if sql.lstrip().upper().startswith("UPDATE"):
            for row in self.rows:
                row.is_active = False
            return _Result([])
        # create 里的「是否已有配置」只选 id 一列：全选语句也含 id，必须看紧跟 FROM
        if re.match(r"\s*SELECT\s+user_model_configs\.id\s+FROM", sql, re.I):
            return _Result([(row.id,) for row in self.rows])
        return _Result(self._filter(stmt))

    def _filter(self, stmt):
        """按 where 里的 id 过滤：桩不解析 SQL，只从绑定参数取 id。"""
        try:
            params = stmt.compile().params
        except Exception:
            params = {}
        wanted = next((v for k, v in params.items() if k.startswith("id_")), None)
        if isinstance(wanted, int):
            return [row for row in self.rows if row.id == wanted]
        return self.rows

    def add(self, obj):
        obj.id = self._next_id
        self._next_id += 1
        self.rows.append(obj)

    async def commit(self):
        self.commits += 1

    async def refresh(self, obj):
        return None

    async def delete(self, obj):
        self.rows.remove(obj)


def _payload(**kw):
    base = dict(base_url="https://api.example.com/v1", api_key="sk-1234567890abcd", model="m1")
    base.update(kw)
    return base


def test_第一条配置自动启用():
    """建完却忘了点「使用」，用户会以为没生效。"""
    db = _DB()
    item = asyncio.run(ModelConfigService().create(db, "u1", _payload()))
    assert item["is_active"] is True


def test_第二条配置不自动启用():
    db = _DB()
    service = ModelConfigService()
    asyncio.run(service.create(db, "u1", _payload()))
    second = asyncio.run(service.create(db, "u1", _payload(model="m2")))
    assert second["is_active"] is False


def test_切换只保留一条_active():
    db = _DB()
    service = ModelConfigService()
    first = asyncio.run(service.create(db, "u1", _payload()))
    second = asyncio.run(service.create(db, "u1", _payload(model="m2")))

    asyncio.run(service.activate(db, "u1", second["id"]))

    active = [row for row in db.rows if row.is_active]
    assert len(active) == 1
    assert active[0].id == second["id"]
    assert first["id"] != second["id"]


def test_列表不返回明文密钥():
    db = _DB()
    service = ModelConfigService()
    asyncio.run(service.create(db, "u1", _payload()))
    items = asyncio.run(service.list_configs(db, "u1"))
    assert items[0]["api_key_masked"] == "sk-1****abcd"
    assert "api_key" not in items[0]


def test_删除正在用的配置后自动接管最新一条():
    db = _DB()
    service = ModelConfigService()
    asyncio.run(service.create(db, "u1", _payload()))
    second = asyncio.run(service.create(db, "u1", _payload(model="m2")))
    asyncio.run(service.activate(db, "u1", second["id"]))

    asyncio.run(service.delete(db, "u1", second["id"]))

    assert len(db.rows) == 1
    assert db.rows[0].is_active is True
