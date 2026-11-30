"""抽样模块的测试：锁住「负例不会被静默丢掉」"""

import pytest

from eval.sampling import assert_both_kinds, is_negative, sample_by_kind


def _rec(qid: str, refuse: bool = False, titles: bool = True) -> dict:
    return {
        "id": qid,
        "should_refuse": refuse,
        "ground_truth_titles": [f"标题-{qid}"] if titles else [],
    }


class TestIsNegative:
    def test_标志为真(self):
        assert is_negative(_rec("q_1", refuse=True)) is True

    def test_标志缺失默认正例(self):
        assert is_negative({"id": "q_1"}) is False


class TestSampleByKind:
    def test_正负各取N条(self):
        recs = [_rec(f"p{i}") for i in range(10)] + [_rec(f"n{i}", refuse=True) for i in range(5)]
        out = sample_by_kind(recs, 3)
        assert len(out) == 6
        assert sum(1 for r in out if is_negative(r)) == 3

    def test_负例在尾部也能取到(self):
        """🔴 核心回归：负例集中在数组尾部时，「取前 N 条」会全丢"""
        recs = [_rec(f"p{i}") for i in range(91)] + [
            _rec(f"q_{74 + i}", refuse=True) for i in range(8)
        ]
        out = sample_by_kind(recs, 3)
        assert sum(1 for r in out if is_negative(r)) == 3
        # 对照组：直接切前 N 条会一条负例都拿不到
        assert sum(1 for r in recs[:6] if is_negative(r)) == 0

    def test_负例不足时只给现有的(self):
        recs = [_rec(f"p{i}") for i in range(5)] + [_rec("n0", refuse=True)]
        out = sample_by_kind(recs, 3)
        assert sum(1 for r in out if is_negative(r)) == 1

    def test_无标准来源的正例被排除(self):
        """正例口径要和检索指标的分母一致（没有 ground_truth_titles 的不算）"""
        recs = [_rec("p0"), _rec("p1", titles=False), _rec("n0", refuse=True)]
        out = sample_by_kind(recs, 5)
        assert [r["id"] for r in out] == ["p0", "n0"]

    def test_空输入返回空(self):
        assert sample_by_kind([], 3) == []

    def test_保持原顺序(self):
        recs = [_rec("p0"), _rec("p1"), _rec("n0", refuse=True), _rec("n1", refuse=True)]
        out = sample_by_kind(recs, 2)
        assert [r["id"] for r in out] == ["p0", "p1", "n0", "n1"]


class TestAssertBothKinds:
    def test_两类都有则不抛(self):
        assert_both_kinds([_rec("p0"), _rec("n0", refuse=True)])  # noqa: B018

    def test_缺负例必须抛(self):
        """🔴 静默失败是这类 bug 最坏的表现形式——宁可早点炸"""
        with pytest.raises(RuntimeError, match="缺一类样本"):
            assert_both_kinds([_rec("p0"), _rec("p1")], "冒烟")

    def test_缺正例也要抛(self):
        with pytest.raises(RuntimeError, match="缺一类样本"):
            assert_both_kinds([_rec("n0", refuse=True)])

    def test_空列表抛(self):
        with pytest.raises(RuntimeError):
            assert_both_kinds([])

    def test_异常信息带上下文(self):
        with pytest.raises(RuntimeError, match="冒烟"):
            assert_both_kinds([_rec("p0")], "冒烟")
