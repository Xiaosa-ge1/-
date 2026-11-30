"""检索结果缓存的单元测试。

重点不是「能存能取」，而是四条容易写错的边界：
归一化只认字面、空结果不缓存、命中返回副本、写操作能清掉。
"""

import asyncio

import pytest

from app.rag import knowledge_search as ks
from app.rag.search_cache import SearchCache


@pytest.fixture
def cache(monkeypatch):
    monkeypatch.setenv("SEARCH_CACHE_TTL", "300")
    monkeypatch.setenv("SEARCH_CACHE_MAX", "200")
    c = SearchCache()
    now = {"t": 1000.0}
    c._now = lambda: now["t"]        # 假时钟：推进 instead of sleep
    c._clock_ref = now
    return c


ITEMS = [{"source_id": "note:1", "score": 0.9, "snippet": "缓存穿透"}]


# ── 基本命中 ─────────────────────────────────────────────────────────

def test_同參数命中(cache):
    cache.set("u1", "缓存穿透", 5, ITEMS)
    assert cache.get("u1", "缓存穿透", 5) == ITEMS


def test_未命中返回None(cache):
    assert cache.get("u1", "没存过", 5) is None


def test_过期后不命中(cache):
    cache.set("u1", "缓存穿透", 5, ITEMS)
    cache._clock_ref["t"] += 301
    assert cache.get("u1", "缓存穿透", 5) is None


def test_未过期仍然命中(cache):
    cache.set("u1", "缓存穿透", 5, ITEMS)
    cache._clock_ref["t"] += 299
    assert cache.get("u1", "缓存穿透", 5) == ITEMS


# ── 归一化 ───────────────────────────────────────────────────────────

def test_大小写与多余空格视为同一条(cache):
    cache.set("u1", "Redis Cache", 5, ITEMS)
    assert cache.get("u1", "  redis   cache  ", 5) == ITEMS


def test_不做同义归一化(cache):
    """「缓存」和「cache」是两次检索 —— 同义合并等于自己实现语义匹配。"""
    cache.set("u1", "缓存", 5, ITEMS)
    assert cache.get("u1", "cache", 5) is None


def test_不同top_k分开存(cache):
    cache.set("u1", "缓存穿透", 5, ITEMS)
    assert cache.get("u1", "缓存穿透", 10) is None


def test_不同用户互不可见(cache):
    cache.set("u1", "缓存穿透", 5, ITEMS)
    assert cache.get("u2", "缓存穿透", 5) is None


# ── 空结果与副本 ─────────────────────────────────────────────────────

def test_空结果不缓存(cache):
    """空结果可能是某个库检索异常被吞掉，缓存它等于把抖动放大成 5 分钟。"""
    cache.set("u1", "什么也没有", 5, [])
    assert cache.get("u1", "什么也没有", 5) is None


def test_命中返回深拷贝(cache):
    """调用方会往条目里塞 index/改 score，共享对象会把缓存就地污染。"""
    cache.set("u1", "缓存穿透", 5, ITEMS)
    got = cache.get("u1", "缓存穿透", 5)
    got[0]["score"] = 0.0
    got[0]["index"] = 99

    again = cache.get("u1", "缓存穿透", 5)
    assert again[0]["score"] == 0.9
    assert "index" not in again[0]


def test_写入时也拷贝(cache):
    items = [{"source_id": "note:1", "score": 0.9}]
    cache.set("u1", "缓存穿透", 5, items)
    items[0]["score"] = 0.0
    assert cache.get("u1", "缓存穿透", 5)[0]["score"] == 0.9


# ── 容量与清理 ───────────────────────────────────────────────────────

def test_超过容量淘汰最旧的(cache, monkeypatch):
    monkeypatch.setenv("SEARCH_CACHE_MAX", "2")
    cache.set("u1", "第一条", 5, ITEMS)
    cache.set("u1", "第二条", 5, ITEMS)
    cache.set("u1", "第三条", 5, ITEMS)

    assert cache.get("u1", "第一条", 5) is None, "最旧的应该被淘汰"
    assert cache.get("u1", "第三条", 5) == ITEMS


def test_命中会把条目移到队尾(cache, monkeypatch):
    monkeypatch.setenv("SEARCH_CACHE_MAX", "2")
    cache.set("u1", "第一条", 5, ITEMS)
    cache.set("u1", "第二条", 5, ITEMS)
    cache.get("u1", "第一条", 5)          # 命中 → 变成最新
    cache.set("u1", "第三条", 5, ITEMS)   # 应淘汰「第二条」

    assert cache.get("u1", "第一条", 5) == ITEMS
    assert cache.get("u1", "第二条", 5) is None


def test_按用户清理不影响别人(cache):
    cache.set("u1", "缓存穿透", 5, ITEMS)
    cache.set("u2", "缓存穿透", 5, ITEMS)

    assert cache.clear("u1") == 1
    assert cache.get("u1", "缓存穿透", 5) is None
    assert cache.get("u2", "缓存穿透", 5) == ITEMS


def test_全量清理(cache):
    cache.set("u1", "a", 5, ITEMS)
    cache.set("u2", "b", 5, ITEMS)
    assert cache.clear() == 2
    assert cache.get("u1", "a", 5) is None


def test_关闭时既不存也不取(cache, monkeypatch):
    monkeypatch.setenv("SEARCH_CACHE_TTL", "0")
    cache.set("u1", "缓存穿透", 5, ITEMS)
    assert cache.get("u1", "缓存穿透", 5) is None


def test_统计能看到命中率(cache):
    cache.set("u1", "缓存穿透", 5, ITEMS)
    cache.get("u1", "缓存穿透", 5)
    cache.get("u1", "没有的", 5)

    stats = cache.stats()
    assert stats["hits"] == 1 and stats["misses"] == 1
    assert stats["hit_rate"] == 0.5


# ── 与 search_unified 的接线 ─────────────────────────────────────────

def _patch_search(monkeypatch, items):
    calls = {"notes": 0, "kb": 0}

    async def fake_notes(user_id, query, top_k):
        calls["notes"] += 1
        return items

    async def fake_kb(user_id, query, top_k):
        calls["kb"] += 1
        return []

    monkeypatch.setattr(ks, "_search_notes", fake_notes)
    monkeypatch.setattr(ks, "_search_knowledge_base", fake_kb)
    monkeypatch.setattr(ks, "merge_sources", lambda n, k: list(n))
    monkeypatch.setattr(ks, "_rerank_enabled", lambda: False)
    # 走真实的 search_cache 单例，测完清掉
    ks.search_cache.clear()
    return calls


def test_同一query只检索一次(monkeypatch):
    monkeypatch.setenv("SEARCH_CACHE_TTL", "300")
    calls = _patch_search(monkeypatch, ITEMS)

    first = asyncio.run(ks.search_unified("u1", "缓存穿透", 5))
    second = asyncio.run(ks.search_unified("u1", "缓存穿透", 5))

    assert first == second == ITEMS
    assert calls["notes"] == 1, "第二次应该走缓存"

    ks.search_cache.clear()


def test_空结果不复用(monkeypatch):
    monkeypatch.setenv("SEARCH_CACHE_TTL", "300")
    calls = _patch_search(monkeypatch, [])

    asyncio.run(ks.search_unified("u1", "查不到", 5))
    asyncio.run(ks.search_unified("u1", "查不到", 5))

    assert calls["notes"] == 2, "空结果必须重新查，否则一次抖动会被记 5 分钟"

    ks.search_cache.clear()


def test_缓存结果不被格式化污染(monkeypatch):
    monkeypatch.setenv("SEARCH_CACHE_TTL", "300")
    _patch_search(monkeypatch, ITEMS)

    asyncio.run(ks.search_unified("u1", "缓存穿透", 5))
    cached = asyncio.run(ks.search_unified("u1", "缓存穿透", 5))
    cached[0]["score"] = 0.0

    again = asyncio.run(ks.search_unified("u1", "缓存穿透", 5))
    assert again[0]["score"] == 0.9

    ks.search_cache.clear()


# ── 语义命中（2026-11-14）────────────────────────────────────────────

from types import SimpleNamespace  # noqa: E402

from app.core.background_init import init_manager  # noqa: E402


def test_同义改写按向量命中(cache):
    """同一需求换个说法：字面 key 对不上，但向量足够近就该复用。"""
    cache.set("u1", "下单超时与库存MQ合并", 5, ITEMS, embedding=[1.0, 0.0])
    hit = cache.get_semantic("u1", [0.98, 0.2], 5)
    assert hit is not None
    items, score = hit
    assert items == ITEMS
    assert score > 0.9


def test_不相关向量不命中(cache):
    cache.set("u1", "下单超时", 5, ITEMS, embedding=[1.0, 0.0])
    assert cache.get_semantic("u1", [0.0, 1.0], 5) is None


def test_语义命中不跨用户也不跨top_k(cache):
    cache.set("u1", "下单超时", 5, ITEMS, embedding=[1.0, 0.0])
    assert cache.get_semantic("u2", [1.0, 0.0], 5) is None
    assert cache.get_semantic("u1", [1.0, 0.0], 10) is None


def test_过期条目不参与语义命中(cache):
    cache.set("u1", "下单超时", 5, ITEMS, embedding=[1.0, 0.0])
    cache._clock_ref["t"] += 301
    assert cache.get_semantic("u1", [1.0, 0.0], 5) is None


def test_没有向量的条目不参与语义命中(cache):
    """向量是后台补算的：还没算好之前，只允许字面命中。"""
    cache.set("u1", "下单超时", 5, ITEMS)
    assert cache.get_semantic("u1", [1.0, 0.0], 5) is None
    assert cache.has_semantic_candidate("u1", "下单超时", 5) is False


def test_预筛只放行字面相近的(cache):
    """不相关的问题不该为缓存多付一次 embedding（~0.4s）。"""
    cache.set("u1", "下单超时与库存MQ合并", 5, ITEMS, embedding=[1.0, 0.0])
    assert cache.has_semantic_candidate("u1", "下单超时 库存 MQ 合并笔记", 5)
    assert not cache.has_semantic_candidate("u1", "今天天气怎么样", 5)


def test_关闭语义开关后不命中(cache, monkeypatch):
    monkeypatch.setenv("SEARCH_SEMANTIC_CACHE", "0")
    cache.set("u1", "下单超时", 5, ITEMS, embedding=[1.0, 0.0])
    assert cache.get_semantic("u1", [1.0, 0.0], 5) is None
    assert cache.has_semantic_candidate("u1", "下单超时", 5) is False


def test_换种说法不再重新检索(monkeypatch):
    """端到端：第一条写入缓存并带向量，第二条换个说法应直接复用。"""
    monkeypatch.setenv("SEARCH_CACHE_TTL", "300")
    monkeypatch.setenv("SEARCH_SEMANTIC_CACHE", "1")
    calls = _patch_search(monkeypatch, ITEMS)

    ks.search_cache.set(
        "u1", "下单超时与库存MQ合并", 5, ITEMS, embedding=[1.0, 0.0]
    )
    fake = SimpleNamespace(embed_query=lambda text: [0.99, 0.05])
    monkeypatch.setattr(init_manager, "embed_model", fake, raising=False)

    got = asyncio.run(ks.search_unified("u1", "下单超时 库存 MQ 合并笔记", 5))

    assert got == ITEMS
    assert calls["notes"] == 0, "语义命中后不应再走向量检索"

    ks.search_cache.clear()
