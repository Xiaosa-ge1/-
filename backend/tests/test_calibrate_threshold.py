"""
标定脚本的纯函数测试（离线可跑，不加载模型、不出网）

被测对象：`eval/calibrate_threshold.py` 里的
`pick_threshold` / `match_source_distance` / `min_distance` / `describe`

🔴 这些函数是标定结论的**全部**逻辑来源 ——
阈值怎么选、标准来源怎么匹配、负例取哪条距离，全在这里。
真链路（跑 Agent）只负责喂数据进来，逻辑一旦错，结论就错且看不出来。
"""

import pytest

from eval.calibrate_threshold import (
    _check_composition,
    _sample_by_kind,
    describe,
    match_source_distance,
    min_distance,
    pick_threshold,
)


class TestCheckComposition:
    """🔴 防「负例被静默丢掉」—— 那个 bug 两次都只表现为「负例组无数据」。"""

    def test_两类齐全时通过(self):
        rows = [
            {"id": "p0", "kind": "positive", "positive_distance": 0.5},
            {"id": "n0", "kind": "negative", "negative_distance": 1.2},
        ]
        _check_composition(rows)  # 不应抛异常

    def test_缺负例时报错(self):
        rows = [{"id": "p0", "kind": "positive", "positive_distance": 0.5}]
        with pytest.raises(RuntimeError, match="负例样本 0 条"):
            _check_composition(rows)

    def test_空列表时报错(self):
        with pytest.raises(RuntimeError, match="没有任何样本"):
            _check_composition([])

    def test_有失败样本不抛异常只告警(self, caplog):
        """个别样本取不到距离不该中断整轮 —— 仍可用剩下的样本标定"""
        rows = [
            {"id": "p0", "kind": "positive", "positive_distance": 0.5},
            {"id": "n0", "kind": "negative", "negative_distance": 1.2,
             "error": "no_search_attempt"},
        ]
        _check_composition(rows)  # 不抛


class TestSampleByKind:
    """🔴 防「冒烟取不到负例」—— 负例在金标数组尾部，按原顺序取前 N 条必漏。"""

    def _records(self, n_pos=5, n_neg=3):
        records = [
            {"id": f"p{i}", "should_refuse": False, "ground_truth_titles": ["t"]}
            for i in range(n_pos)
        ]
        records += [
            {"id": f"n{i}", "should_refuse": True, "ground_truth_titles": []}
            for i in range(n_neg)
        ]
        return records

    def test_正负例各取N条(self):
        out = _sample_by_kind(self._records(), 2)
        assert [r["id"] for r in out] == ["p0", "p1", "n0", "n1"]

    def test_不会只返回正例(self):
        """这正是原 bug：按前 N 条取时负例全漏 → 两组缺一 → 冒烟验不到核心逻辑"""
        out = _sample_by_kind(self._records(n_pos=50, n_neg=8), 3)
        assert any(r["should_refuse"] for r in out), "负例必须被取到"
        assert any(not r["should_refuse"] for r in out), "正例必须被取到"

    def test_保持原有相对顺序(self):
        out = _sample_by_kind(self._records(), 3)
        assert [r["id"] for r in out] == ["p0", "p1", "p2", "n0", "n1", "n2"]

    def test_无标准来源的正例被排除(self):
        records = [
            {"id": "tool1", "should_refuse": False, "ground_truth_titles": []},
            {"id": "p0", "should_refuse": False, "ground_truth_titles": ["t"]},
            {"id": "n0", "should_refuse": True, "ground_truth_titles": []},
        ]
        out = _sample_by_kind(records, 5)
        assert "tool1" not in [r["id"] for r in out]

    def test_负例不足时取现有数量(self):
        out = _sample_by_kind(self._records(n_pos=5, n_neg=1), 3)
        assert len([r for r in out if r["should_refuse"]]) == 1

    def test_空输入返回空(self):
        assert _sample_by_kind([], 3) == []


class TestPickThreshold:
    def test_完全分离时取空隙中点(self):
        r = pick_threshold([0.40, 0.55, 0.70], [1.20, 1.35])
        assert r["verdict"] == "完全分离"
        assert r["threshold"] == round((0.70 + 1.20) / 2, 3)
        assert r["gap"] == (0.70, 1.20)
        assert r["margin"] == round(0.50, 3)

    def test_完全分离时两侧余量相等(self):
        """阈值居中 → 正例漏判与负例误判的余量一样"""
        r = pick_threshold([0.50, 0.80], [1.10, 1.90])
        mid = (0.80 + 1.10) / 2
        assert r["threshold"] == pytest.approx(mid, abs=1e-3)
        # 距正例最大值与负例最小值都应为余量的一半
        assert r["threshold"] - 0.80 == pytest.approx(1.10 - r["threshold"], abs=1e-3)

    def test_重叠时取正例最大值(self):
        r = pick_threshold([0.50, 1.05], [0.95, 1.30])
        assert r["verdict"] == "存在重叠"
        assert r["threshold"] == 1.05
        assert r["gap"] is None
        assert r["missed_positives"] == 1

    def test_重叠时统计负例误判数(self):
        """阈值 = p_max 时，负例里 ≤ p_max 的那些会被误判为「有结果」"""
        r = pick_threshold([0.90], [0.80, 0.85, 1.20])
        assert r["false_pass_at_p_max"] == 2

    def test_正例为空时不给结论(self):
        r = pick_threshold([], [1.2])
        assert r["verdict"] == "数据不足"
        assert r["threshold"] is None

    def test_负例为空时不给结论(self):
        r = pick_threshold([0.5], [])
        assert r["verdict"] == "数据不足"
        assert r["threshold"] is None

    def test_单条也能算(self):
        r = pick_threshold([0.6], [1.2])
        assert r["threshold"] == 0.9
        assert r["verdict"] == "完全分离"

    def test_恰好相等算重叠(self):
        """p_max == n_min 时没有空隙，按重叠处理（否则会误判为可分）"""
        r = pick_threshold([0.90], [0.90])
        assert r["verdict"] == "存在重叠"

    def test_输出统计字段齐全(self):
        r = pick_threshold([0.4, 0.5, 0.6], [1.2, 1.3, 1.4])
        for key in ("positive_count", "negative_count", "positive_min",
                    "positive_median", "positive_max",
                    "negative_min", "negative_median", "negative_max"):
            assert key in r, f"缺字段 {key}"


class TestMatchSourceDistance:
    def test_命中标准来源取其距离(self):
        items = [
            {"title": "A", "score": 0.9},
            {"title": "标准来源", "score": 0.42},
        ]
        assert match_source_distance(items, ["标准来源"]) == 0.42

    def test_多来源取命中的最小距离(self):
        items = [
            {"title": "来源1", "score": 0.55},
            {"title": "来源2", "score": 0.31},
        ]
        assert match_source_distance(items, ["来源1", "来源2"]) == 0.31

    def test_知识库标题带md后缀仍能命中(self):
        """🔴 回归：知识库来源 title 带 `.md`，金标不带。
        不归一化会把**全部知识库样本**误判成「未召回」（golden_quality.py:67-71）。"""
        items = [{"title": "HTTP 缓存机制详解.md", "score": 0.40}]
        assert match_source_distance(items, ["HTTP 缓存机制详解"]) == 0.40

    def test_未命中返回None(self):
        items = [{"title": "别的笔记", "score": 0.4}]
        assert match_source_distance(items, ["标准来源"]) is None

    def test_期望标题为空返回None(self):
        assert match_source_distance([{"title": "A", "score": 0.4}], []) is None

    def test_多个同名来源块取最小(self):
        """笔记侧同 note_id 多块会重复出现，标题相同但距离不同"""
        items = [
            {"title": "标准来源", "score": 0.62},
            {"title": "标准来源", "score": 0.38},
        ]
        assert match_source_distance(items, ["标准来源"]) == 0.38

    def test_空结果返回None(self):
        assert match_source_distance([], ["x"]) is None


class TestMinDistance:
    def test_取最小(self):
        assert min_distance([{"score": 0.9}, {"score": 1.2}, {"score": 0.6}]) == 0.6

    def test_空返回None(self):
        assert min_distance([]) is None

    def test_忽略缺score的条目(self):
        assert min_distance([{"score": 0.7}, {"title": "无 score"}]) == 0.7

    def test_全部缺score返回None(self):
        assert min_distance([{"title": "a"}]) is None


class TestDescribe:
    def test_空返回空dict(self):
        assert describe([]) == {}

    def test_奇数条的中位取正中(self):
        d = describe([0.3, 0.5, 0.7])
        assert d["n"] == 3
        assert d["median"] == 0.5
        assert d["min"] == 0.3
        assert d["max"] == 0.7

    def test_偶数条的中位取中间两个的均值(self):
        """与 `eval/corpus_utils.py` 的 `statistics.median` 同口径"""
        d = describe([0.3, 0.5, 0.7, 0.9])
        assert d["median"] == 0.6

    def test_单条(self):
        d = describe([0.5])
        assert d["n"] == 1
        assert d["min"] == d["max"] == d["median"] == 0.5

    def test_不修改入参顺序(self):
        d = describe([0.9, 0.1, 0.5])
        assert d["min"] == 0.1
        assert d["max"] == 0.9

    def test_样本少于4条时不给分位(self):
        """样本太少时分位是噪声，宁可不给"""
        for values in ([0.5], [0.4, 0.6], [0.3, 0.5, 0.7]):
            d = describe(values)
            assert "p25" not in d and "p75" not in d
            assert "min" in d and "max" in d and "median" in d

    def test_样本足够时给分位且单调(self):
        d = describe([0.1 * i for i in range(1, 21)])
        assert d["n"] == 20
        assert d["min"] <= d["p25"] <= d["median"] <= d["p75"] <= d["max"]
