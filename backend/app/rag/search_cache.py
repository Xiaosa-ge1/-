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

## 语义命中（2026-11-14）

模型每次会把用户的问题**改写成自己的检索词**，同一句话能改出三种写法：
`下单超时与库存MQ合并` / `下单超时 库存MQ 合并笔记` / `下单超时 库存 MQ 合并笔记`。
字面 key 永远对不上，缓存形同虚设（实测三次全 miss）。

所以在字面命中之外补一层语义命中，两条约束：

1. **零成本预筛**：先用字符 bigram Jaccard 比一遍，低于 `SEMANTIC_PREFILTER`
   直接放弃 —— 绝大多数「换了个话题」的提问不该为缓存多付一次 embedding。
2. **高阈值**：余弦 ≥ `SEARCH_SEMANTIC_THRESHOLD`（默认 0.92）才算同一需求。
   实测同义改写 0.949~0.990，不相关问题 0.26~0.45，阈值落在中间很干净。

向量的来源：写入缓存时**后台补算**（不阻塞本次回答），等用户换个说法再问时，
向量已经就绪。已经为了语义比对算过向量的，直接复用，不重复付钱。

⚠️ 复用的是**检索结果**，不是回答：文档集合相同，但模型仍会重新生成，
`score` 也保留第一次查询的重排分（只影响展示排序，不参与准入判断）。
"""

from __future__ import annotations

import math
import os
import re
import time
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass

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


def _semantic_enabled() -> bool:
    """`SEARCH_SEMANTIC_CACHE`，默认开。"""
    return os.getenv("SEARCH_SEMANTIC_CACHE", "1").strip().lower() not in {"0", "false", "off"}


def _semantic_threshold() -> float:
    try:
        value = float(os.getenv("SEARCH_SEMANTIC_THRESHOLD", "0.92"))
    except ValueError:
        return 0.92
    return min(1.0, max(0.0, value))


def _normalize(query: str) -> str:
    """检索词归一化：大小写、首尾空白、连续空格。

    字面命中只负责「字面完全相同」这一种最确定的情况；同义改写交给语义层，
    两边阈值不同、职责也不同，不能混在一起。
    """
    return " ".join((query or "").strip().lower().split())


# 预筛阈值：低于它连 embedding 都不算。
# 实测：同义改写 bigram 相似度约 0.55~0.85，不相关约 0.0~0.2。
SEMANTIC_PREFILTER = 0.25


def _bigrams(text: str) -> set[str]:
    """中文按字符二元组切；英文/数字同样适用，够用且零依赖。"""
    s = re.sub(r"\s+", "", (text or "").lower())
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _lexical_similarity(a: str, b: str) -> float:
    left, right = _bigrams(a), _bigrams(b)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _cosine(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(x * x for x in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


@dataclass
class _Entry:
    expires_at: float
    items: list[dict]
    query: str
    # None = 还没算向量（后台补算中，或语义缓存关闭）
    vector: list[float] | None = None


class SearchCache:
    def __init__(self) -> None:
        self._data: OrderedDict[str, _Entry] = OrderedDict()
        self._hits = 0
        self._semantic_hits = 0
        self._misses = 0
        self._semantic_misses = 0
        self._evictions = 0

    @staticmethod
    def _key(user_id: str, query: str, top_k: int) -> str:
        return f"{user_id}|{top_k}|{_normalize(query)}"

    @staticmethod
    def _now() -> float:
        """单独抽出来，测试里替成可推进的假时钟，不用 sleep。"""
        return time.monotonic()

    def _live_entries(self, user_id: str, top_k: int) -> list[tuple[str, _Entry]]:
        """这个用户、这个 top_k 下还没过期的条目（顺手清掉过期的）。"""
        now = self._now()
        prefix = f"{user_id}|{top_k}|"
        alive: list[tuple[str, _Entry]] = []
        for key, entry in list(self._data.items()):
            if not key.startswith(prefix):
                continue
            if entry.expires_at <= now:
                self._data.pop(key, None)
                continue
            alive.append((key, entry))
        return alive

    def get(self, user_id: str, query: str, top_k: int) -> list[dict] | None:
        if _ttl_seconds() <= 0:
            return None

        key = self._key(user_id, query, top_k)
        entry = self._data.get(key)
        if entry is None:
            self._misses += 1
            return None

        if entry.expires_at <= self._now():
            self._data.pop(key, None)
            self._misses += 1
            return None

        self._data.move_to_end(key)
        self._hits += 1
        return deepcopy(entry.items)

    def set(
        self,
        user_id: str,
        query: str,
        top_k: int,
        items: list[dict],
        embedding: list[float] | None = None,
    ) -> None:
        ttl = _ttl_seconds()
        if ttl <= 0 or not items:
            return

        key = self._key(user_id, query, top_k)
        self._data[key] = _Entry(
            expires_at=self._now() + ttl,
            items=deepcopy(items),
            query=query,
            vector=list(embedding) if embedding else None,
        )
        self._data.move_to_end(key)

        limit = _max_entries()
        while len(self._data) > limit:
            self._data.popitem(last=False)
            self._evictions += 1

    def attach_embedding(
        self, user_id: str, query: str, top_k: int, embedding: list[float]
    ) -> None:
        """后台补算完成后把向量挂到已存在的条目上。

        条目可能已经被清掉/覆盖（写笔记会清缓存）—— 找不到就静默跳过，
        这不是错误，只是这次补算白算了。
        """
        if not embedding:
            return
        entry = self._data.get(self._key(user_id, query, top_k))
        if entry is not None and entry.expires_at > self._now():
            entry.vector = list(embedding)

    def needs_embedding(self, user_id: str, query: str, top_k: int) -> bool:
        """这条缓存是否还缺向量（用于后台补算，避免重复计算）。"""
        entry = self._data.get(self._key(user_id, query, top_k))
        return bool(entry and entry.expires_at > self._now() and not entry.vector)

    def has_semantic_candidate(self, user_id: str, query: str, top_k: int) -> bool:
        """零成本预筛：缓存里有没有「字面就像」的条目值得再算一次向量。

        没有这条，每个新问题都要为语义比对多付一次 embedding（~0.4s），
        而绝大多数提问彼此无关 —— 等于给所有人加延迟。
        """
        if _ttl_seconds() <= 0 or not _semantic_enabled():
            return False
        return any(
            entry.vector
            and _lexical_similarity(query, entry.query) >= SEMANTIC_PREFILTER
            for _, entry in self._live_entries(user_id, top_k)
        )

    def get_semantic(
        self, user_id: str, embedding: list[float], top_k: int
    ) -> tuple[list[dict], float] | None:
        """按向量找最像的一条；返回 (items, 相似度)。"""
        if _ttl_seconds() <= 0 or not _semantic_enabled():
            return None

        best: tuple[float, str, _Entry] | None = None
        for key, entry in self._live_entries(user_id, top_k):
            if not entry.vector:
                continue
            score = _cosine(embedding, entry.vector)
            if best is None or score > best[0]:
                best = (score, key, entry)

        if best is None or best[0] < _semantic_threshold():
            self._semantic_misses += 1
            return None

        score, key, entry = best
        self._data.move_to_end(key)
        self._semantic_hits += 1
        return deepcopy(entry.items), score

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
            "semantic_hits": self._semantic_hits,
            "misses": self._misses,
            "semantic_misses": self._semantic_misses,
            "evictions": self._evictions,
            "hit_rate": round(self._hits / total, 3) if total else 0.0,
            "ttl_seconds": _ttl_seconds(),
            "semantic_enabled": _semantic_enabled(),
            "semantic_threshold": _semantic_threshold(),
        }


search_cache = SearchCache()


def semantic_cache_enabled() -> bool:
    """语义缓存是否生效（TTL 与开关都满足）。"""
    return _ttl_seconds() > 0 and _semantic_enabled()


def invalidate(user_id: str, reason: str = "") -> None:
    """写操作后调用。`reason` 只进日志，方便事后解释「为什么这次没命中」。"""
    n = search_cache.clear(user_id)
    if n:
        logger.info(f"【检索缓存】清理 {n} 条 user={user_id[:8]} 原因={reason or '写操作'}")
