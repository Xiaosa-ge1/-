"""
切分内核测试（批次 A）

锁定 `app/rag/chunking.py` 三个函数的契约：
1. `build_char_splitter` —— 构造切分器，参数显式化
2. `merge_short_chunks` —— 短块合并（从 note_chunker 原样搬迁，行为不变）
3. `semantic_merge` —— 相邻块余弦超阈值则粘回，带长度上限

**本文件不碰真模型**：`embed_fn` 由测试注入假实现，因此可离线跑。

对应方案：`docs/decision-tracking/chunking-unify-plan.md` §3 / §8.2
"""

import math

import pytest

from app.rag.chunking import (
    build_char_splitter,
    cosine_similarity,
    merge_short_chunks,
    semantic_merge,
)

SEP = ["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""]
LONG = "。".join(f"第{i}句是一段相对完整的话，长度适中用于测试切块" for i in range(1, 61))


def _norm(text: str) -> str:
    """归一化空白，用于「内容不丢」断言"""
    import re

    return re.sub(r"\s+", "", text)


# ---------------------------------------------------------------- build_char_splitter


class TestBuildCharSplitter:
    def test_参数被显式传入(self):
        """构造器必须真的用上传入的参数，不能有隐藏默认值"""
        sp = build_char_splitter(
            size=123, overlap=7, separators=["。"], keep_separator=True
        )
        assert sp._chunk_size == 123
        assert sp._chunk_overlap == 7
        assert sp._keep_separator is True
        assert sp._separators == ["。"]

    def test_keep_separator_false_时参数也生效(self):
        sp = build_char_splitter(
            size=50, overlap=0, separators=["。"], keep_separator=False
        )
        assert sp._keep_separator is False

    def test_每次调用返回新实例(self):
        """避免多线程共享同一个切分器实例"""
        a = build_char_splitter(400, 0, SEP, True)
        b = build_char_splitter(400, 0, SEP, True)
        assert a is not b


# ---------------------------------------------------------------- merge_short_chunks
# 这些断言与 note_chunker.py 现有 18 条测试的语义一致 —— 搬迁后行为必须不变


class TestMergeShortChunks:
    def test_短块并入前一块(self):
        assert merge_short_chunks(["长块内容" * 10, "短"], 150) == ["长块内容" * 10 + "短"]

    def test_首块过短并入后一块(self):
        chunks = ["短", "长块内容" * 10]
        assert merge_short_chunks(chunks, 150) == ["短" + "长块内容" * 10]

    def test_全部足够长则原样返回(self):
        a, b = "甲" * 200, "乙" * 200
        assert merge_short_chunks([a, b], 150) == [a, b]

    def test_单块不合并(self):
        a = "甲" * 200
        assert merge_short_chunks([a], 150) == [a]

    def test_空列表返回空(self):
        assert merge_short_chunks([], 150) == []

    def test_顺序不变(self):
        a, b, c = "甲" * 200, "短", "丙" * 200
        assert merge_short_chunks([a, b, c], 150) == [a + b, c]


# ---------------------------------------------------------------- cosine_similarity


class TestCosineSimilarity:
    def test_完全相同为1(self):
        assert cosine_similarity([1.0, 2.0, 3.0], [1.0, 2.0, 3.0]) == pytest.approx(1.0)

    def test_正交为0(self):
        assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)

    def test__维度不等返回0而非静默截断(self):
        """原实现用 zip 累加，长度不同时会静默算出错误但合法的分数。

        这是必修 bug 之一（换 embedding 模型后维度不同必然踩到）。
        """
        assert cosine_similarity([1.0, 2.0, 3.0], [1.0, 2.0]) == 0.0

    def test_零向量返回0(self):
        assert cosine_similarity([0.0, 0.0], [1.0, 1.0]) == 0.0

    def test_空向量返回0(self):
        assert cosine_similarity([], [1.0]) == 0.0

    def test_反向向量为负(self):
        assert cosine_similarity([1.0, 0.0], [-1.0, 0.0]) == pytest.approx(-1.0)


# ---------------------------------------------------------------- semantic_merge


def _vec(pairs: dict[int, float]) -> list[float]:
    """构造**固定维度**（5 维）的稀疏向量：给定维度映射，其余为 0。

    🔴 固定维度是刻意的 —— 真实 embedding 模型的输出维度恒定。
    若测试里各块维度不同，`cosine_similarity` 会正确地判为「不相似」，
    那样就测不到「相似则粘回」这条路径了。
    """
    v = [0.0] * 5
    for i, val in pairs.items():
        assert i < len(v), f"测试向量索引 {i} 超出固定维度 {len(v)}"
        v[i] = val
    return v


def _make_fake_embed():
    """构造一个假 embed_fn 工厂：给定「文本 → 向量」映射。

    对**拼接后的新文本**（如 "甲"+"乙"），按「映射里所有是它的子串的文本的向量取平均」
    来合成 —— 这近似真实 embedding 的行为（整段文本的向量 ≈ 各部分向量的平均），
    否则累积合并时会因为查不到新文本而误判为不相似。
    """
    default = [0.0, 1.0, 0.0, 0.0, 0.0]

    def _make(mapping: dict[str, list[float]]):
        cache: dict[str, list[float]] = {}

        def _embed(texts):
            out = []
            for t in texts:
                if t not in cache:
                    parts = [v for k, v in mapping.items() if k in t]
                    if parts:
                        n = len(parts)
                        cache[t] = [sum(v[i] for v in parts) / n for i in range(len(parts[0]))]
                    else:
                        cache[t] = list(default)
                out.append(list(cache[t]))
            return out

        return _embed

    return _make


@pytest.fixture
def fake_embed():
    return _make_fake_embed()


class TestSemanticMerge:
    def test__空列表不报错(self, fake_embed):
        """原实现直接取 chunks[0]，空列表会 IndexError。这是必修 bug 之一。"""
        assert semantic_merge([], fake_embed, 0.65, 400) == []

    def test_单块原样返回(self, fake_embed):
        a = "只有一块"
        assert semantic_merge([a], fake_embed, 0.65, 400) == [a]

    def test_相似则粘回(self, fake_embed):
        """A、B 方向相同 → 粘成一块"""
        a, b = "骑行路线今天", "骑行路线明天"
        out = semantic_merge([a, b], fake_embed({"骑行路线今天": _vec({0: 1.0}),
                                              "骑行路线明天": _vec({0: 0.9, 1: 0.1})}),
                            0.65, 400)
        assert len(out) == 1
        assert out[0] == a + b

    def test_不相似则断开(self, fake_embed):
        """A、B 正交 → 保持两块"""
        a, b = "骑行路线", "收纳整理"
        out = semantic_merge([a, b], fake_embed({"骑行路线": _vec({0: 1.0}),
                                              "收纳整理": _vec({1: 1.0})}),
                            0.65, 400)
        assert out == [a, b]

    def test__超上限则停止合并(self, fake_embed):
        """原实现累积合并无上限，5 块能粘成 2000 字。这是必修 bug 之一。"""
        # 每块 100 字，相邻都相似，但上限 250 → 只能粘到 2 块
        chunks = [f"第{i}块内容" + "填" * 90 for i in range(5)]
        vecs = {c: _vec({0: 1.0}) for c in chunks}  # 全部相同方向
        out = semantic_merge(chunks, fake_embed(vecs), 0.65, 250)
        assert len(out) > 1
        assert all(len(c) <= 250 for c in out)

    def test_恰好等于上限允许合并(self, fake_embed):
        a, b = "甲" * 100, "乙" * 100
        vecs = {a: _vec({0: 1.0}), b: _vec({0: 0.99})}
        out = semantic_merge([a, b], fake_embed(vecs), 0.65, 200)
        assert out == [a + b]

    def test_超过上限一丁点也不合并(self, fake_embed):
        a, b = "甲" * 100, "乙" * 101
        vecs = {a: _vec({0: 1.0}), b: _vec({0: 0.99})}
        out = semantic_merge([a, b], fake_embed(vecs), 0.65, 200)
        assert out == [a, b]

    def test__维度不同时视为不相似(self, fake_embed):
        """不同维度的向量不该被误判为相似（原 zip bug 的直接后果）"""
        a, b = "骑行", "收纳"
        # 「骑行」给 5 维、「收纳」给 3 维 —— 真实模型不会这样，但正是 bug 场景
        out = semantic_merge([a, b], fake_embed({"骑行": [1.0, 0.0, 0.0, 0.0, 0.0],
                                              "收纳": [1.0, 0.0, 0.0]}),
                            0.65, 400)
        assert out == [a, b]

    def test_三块链式合并(self, fake_embed):
        """A~B 相似、B~C 相似 → 应全部粘成一块"""
        a, b, c = "骑行一", "骑行二", "骑行三"
        vecs = {a: _vec({0: 1.0}), b: _vec({0: 0.95, 1: 0.05}), c: _vec({0: 0.9, 1: 0.1})}
        out = semantic_merge([a, b, c], fake_embed(vecs), 0.65, 400)
        assert out == [a + b + c]

    def test_部分相似只粘前两块(self, fake_embed):
        a, b, c = "骑行一", "骑行二", "收纳"
        vecs = {a: _vec({0: 1.0}), b: _vec({0: 0.95}), c: _vec({1: 1.0})}
        out = semantic_merge([a, b, c], fake_embed(vecs), 0.65, 400)
        assert out == [a + b, c]

    def test_顺序保持(self, fake_embed):
        a, b, c = "甲主题", "乙主题", "丙主题"
        vecs = {a: _vec({0: 1.0}), b: _vec({1: 1.0}), c: _vec({2: 1.0})}
        out = semantic_merge([a, b, c], fake_embed(vecs), 0.65, 400)
        assert out == [a, b, c]

    def test_全部内容不丢(self, fake_embed):
        chunks = [f"主题{i}" + "补" * 50 for i in range(4)]
        vecs = {c: _vec({i: 1.0}) for i, c in enumerate(chunks)}  # 互不相似
        out = semantic_merge(chunks, fake_embed(vecs), 0.65, 400)
        assert _norm("".join(out)) == _norm("".join(chunks))

    def test_确定性(self, fake_embed):
        """同一输入跑两次结果必须一致"""
        chunks = ["甲" * 80, "乙" * 80, "丙" * 80]
        vecs = {c: _vec({i: 1.0}) for i, c in enumerate(chunks)}
        f = fake_embed(vecs)
        assert semantic_merge(chunks, f, 0.65, 400) == semantic_merge(chunks, f, 0.65, 400)


def test_数学一致性_假实现确实走的是余弦公式():
    """防止 cosine_similarity 写错却因假实现而全绿"""
    v1, v2 = [1.0, 0.0], [0.0, 1.0]
    expected = 0.0
    assert cosine_similarity(v1, v2) == pytest.approx(expected)
    assert cosine_similarity([3.0, 4.0], [3.0, 4.0]) == pytest.approx(1.0)
    assert math.isclose(cosine_similarity([1.0, 1.0], [1.0, 0.0]), 0.70710678, rel_tol=1e-6)
