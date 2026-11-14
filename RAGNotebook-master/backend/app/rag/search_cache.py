"""检索结果缓存 —— 同一句话问两遍，第二次不再付 embedding + rerank 的钱。

## 为什么需要

`search_unified` 每次都要：embedding（~0.4s）+ Chroma 两库查询 + rerank API，
合起来 1~3 秒，而这是**回答的必经之路** —— 只要模型决定检索，用户就要等这么久。
但「同一句问两遍」「换个说法问同一件事」在日常使用里非常常见。

## 为什么是进程内，而不是 Redis

这个应用是单进程桌面包（`launcher.py` 起一个 uvicorn），没有多 worker。
进程内 dict 命中是纳秒级，Redis 还要走一次网络 —— 对 1~3 秒的检索来说，
缓存本身的成本必须接近零才有意义。重启丢缓存完全可以接受。

## 三条硬规则

1. **只缓存非空结果**。空结果可能是「确实没有」，也可能是某个库检索异常被
   `search_unified` 吞掉了 —— 后者缓存 5 分钟等于把一次抖动放大成 5 分钟的哑巴。
   而空结果本来也快（没有 rerank），不值得为它冒这个风险。
2. **命中时返回深拷贝**。调用方（`format_for_model` / `_assign_source_indexes`）
   会往 dict 里塞 `index`、改 `score`，共享同一个对象会让缓存被就地污染。
3. **写操作必须清缓存**。用户刚写完一篇笔记就追问「我记的那篇」，
   如果还命中 5 分钟前的旧结果，就是「明明写了却搜不到」。
"""

from __future__ import annotations

import os
import time
from collections import OrderedDict
from copy import deepcopy

from app.core.logger_handler import logger


def _ttl_seconds() -> int:
    """`SEARCH_CACHE_TTL`，0 = 关闭缓存。"""
    try:
        return int(os.getenv("SEARCH_CACHE_TTL", "300"))
    except ValueError:
        return 300


def _max_entries() -> int:
    try:
        return max(1, int(os.getenv("SEARCH_CACHE_MAX", "200")))
    except ValueError:
        return 200


def _normalize(query: str) -> str:
    """检索词归一化：大小写、首尾空白、连续空格。

    🔴 不做同义词/分词归一化 —— 那等于自己实现一遍语义匹配，
    缓存只负责「字面完全相同」这一种最确定的情况。
    """
    return " ".join((query or "").strip().lower().split())


class SearchCache:
    def __init__(self) -> None:
        # key → (expires_at, items)。OrderedDict 用来做 LRU：命中/写入都挪到队尾
        self._data: OrderedDict[str, tuple[float, list[dict]]] = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._evictions = 0

    @staticmethod
    def _key(user_id: str, query: str, top_k: int) -> str:
        return f"{user_id}|{top_k}|{_normalize(query)}"

    @staticmethod
    def _now() -> float:
        """单独抽出来，测试里替成可推进的假时钟，不用 sleep。"""
        return time.monotonic()

    def get(self, user_id: str, query: str, top_k: int) -> list[dict] | None:
        if _ttl_seconds() <= 0:
            return None

        key = self._key(user_id, query, top_k)
        entry = self._data.get(key)
        if entry is None:
            self._misses += 1
            return None

        expires_at, items = entry
        if expires_at <= self._now():
            self._data.pop(key, None)
            self._misses += 1
            return None

        self._data.move_to_end(key)
        self._hits += 1
        return deepcopy(items)

    def set(self, user_id: str, query: str, top_k: int, items: list[dict]) -> None:
        ttl = _ttl_seconds()
        if ttl <= 0 or not items:
            return

        key = self._key(user_id, query, top_k)
        self._data[key] = (self._now() + ttl, deepcopy(items))
        self._data.move_to_end(key)

        limit = _max_entries()
        while len(self._data) > limit:
            self._data.popitem(last=False)
            self._evictions += 1

    def clear(self, user_id: str | None = None) -> int:
        """清缓存。传 user_id 只清这个用户的（写笔记时用），不传清全部（传知识库时用）。"""
        if user_id is None:
            n = len(self._data)
            self._data.clear()
            return n

        prefix = f"{user_id}|"
        keys = [k for k in self._data if k.startswith(prefix)]
        for k in keys:
            self._data.pop(k, None)
        return len(keys)

    def stats(self) -> dict:
        total = self._hits + self._misses
        return {
            "entries": len(self._data),
            "hits": self._hits,
            "misses": self._misses,
            "evictions": self._evictions,
            "hit_rate": round(self._hits / total, 3) if total else 0.0,
            "ttl_seconds": _ttl_seconds(),
        }


search_cache = SearchCache()


def invalidate(user_id: str, reason: str = "") -> None:
    """写操作后调用。`reason` 只进日志，方便事后解释「为什么这次没命中」。"""
    n = search_cache.clear(user_id)
    if n:
        logger.info(f"【检索缓存】清理 {n} 条 user={user_id[:8]} 原因={reason or '写操作'}")
