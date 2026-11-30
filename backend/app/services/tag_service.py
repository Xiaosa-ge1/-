"""笔记标签：常用词聚合与归一化。

标签在本项目的定位（2026-11-15 定）：
- **分类**回答「属于哪摊事」，单值、封闭；
- **标签**回答「还和什么有关」，多值、开放，判断标准是**能跨分类出现**。
  「余额」「快照」这类只能落在一类的词不该是标签，那是分类或正文的事。

生成侧的问题不是模型笨，而是**从来没给它看过已有标签**。
实测：116 篇有标签，共 40 个不同词，绝大多数只出现 1 次；
「RAG / 检索增强 / 向量检索」指同一件事却互不相认。
所以这里做两块：聚合常用词 → 生成时注入 + 生成后归一化。
"""
import unicodedata
from collections import Counter

from sqlalchemy import select

from app.models.note import Note, not_deleted


def _fold(text: str) -> str:
    """大小写与全半角都抹平，再比。`ＲＡＧ` 与 `rag` 是同一个标签。"""
    return unicodedata.normalize("NFKC", text or "").casefold().strip()


def _distance(a: str, b: str) -> int:
    """编辑距离。标签都很短，标准 DP 足够。"""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def match_known(name: str, known: list[str]) -> str:
    """把生成出来的词映射到用户已有的规范名；对不上就保留原词。"""
    key = _fold(name)
    if not key:
        return name

    for item in known:
        if _fold(item) == key:
            return item

    # 互相包含只在长度差 ≥2 时认：否则「RAG」会被「RAG 检索」整个吃掉，
    # 反过来「Redis」也会吞掉「Redis 集群」这种确实不同的标签
    for item in known:
        folded = _fold(item)
        if abs(len(folded) - len(key)) >= 2 and (folded in key or key in folded):
            return item

    # 错别字级别（差一个字符），且只在词够长时启用，避免两个三字词被并错
    if len(key) >= 4:
        for item in known:
            folded = _fold(item)
            if abs(len(folded) - len(key)) <= 1 and _distance(key, folded) <= 1:
                return item
    return name


def normalize_tags(candidates: list, known: list[str], max_tags: int = 5) -> list[str]:
    """清洗 + 归一化 + 去重。

    超过 12 字的直接丢：那是句子，不是标签。这是「标签变成正文碎片」
    最直接的遏制手段 —— 库里出现过的「时间点快照」「账户余额快照」都是这么来的。
    """
    result: list[str] = []
    for raw in candidates or []:
        name = str(raw or "").strip().lstrip("#").strip()
        if not name or len(name) > 12:
            continue
        canonical = match_known(name, known)
        if canonical not in result:
            result.append(canonical)
    return result[:max_tags]


def merge_unique(existing: list, incoming: list) -> list[str]:
    """并集、保序、去重（忽略大小写）。

    用户在自动打标签完成前手动加的标签不能被冲掉 —— 此前是直接
    `values(tags=tags)` 覆盖，手填的词一保存就没了。
    """
    merged: list[str] = []
    seen: set[str] = set()
    for raw in list(existing or []) + list(incoming or []):
        name = str(raw or "").strip()
        key = _fold(name)
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append(name)
    return merged


async def count_tags(db, user_id: str) -> Counter:
    """该用户所有未删除笔记的标签计数。"""
    rows = (
        await db.execute(
            select(Note.tags).where(Note.user_id == user_id, not_deleted())
        )
    ).scalars().all()
    counter: Counter = Counter()
    for tags in rows:
        for raw in tags or []:
            name = str(raw or "").strip()
            if name:
                counter[name] += 1
    return counter


async def list_tags(db, user_id: str) -> list[dict]:
    """给筛选器与设置页用：按使用次数倒序。"""
    counter = await count_tags(db, user_id)
    return [{"name": name, "count": count} for name, count in counter.most_common()]


async def known_names(db, user_id: str, limit: int = 30) -> list[str]:
    """生成时注入的「优先复用」清单，只取最常用的若干个。"""
    counter = await count_tags(db, user_id)
    return [name for name, _ in counter.most_common(limit)]
