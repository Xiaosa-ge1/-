"""裁判健康度判定（L3 是否可信）的测试

背景：2026-10-05 裁判额度耗尽（111 次 402），脚本仍照常输出支持率数字，
没有任何告警。这批测试锁住「失败率超阈值必须标不可信」。
"""

from eval.run_eval import JUDGE_FAILURE_ALERT_RATIO, judge_health


def _summary(judged: int, unjudged: int) -> dict:
    return {"judged_records": judged, "unjudged_records": unjudged}


class TestJudgeHealth:
    def test_全部成功则不告警(self):
        h = judge_health(_summary(99, 0), _summary(99, 0))
        assert h["untrusted"] is False
        assert "message" not in h

    def test_2026_10_05_实测数据必须告警(self):
        """片段 49/99、全文 38/99 未判 → 当时就是这么把废数据当真结果输出的"""
        h = judge_health(_summary(49, 50), _summary(38, 61))
        assert h["untrusted"] is True
        assert "L3" in h["message"]

    def test_只看片段口径也可能触发(self):
        """两个口径取「或」——任一不可信，L3 就不可信"""
        h = judge_health(_summary(10, 90), _summary(99, 0))
        assert h["untrusted"] is True

    def test_超阈值才告警_恰好在阈值上不算(self):
        """判据是 `> alert_ratio`，边界不告警"""
        total = 100
        unjudged = int(total * JUDGE_FAILURE_ALERT_RATIO)  # 恰好 20%
        h = judge_health(_summary(total - unjudged, unjudged), _summary(99, 0))
        assert h["untrusted"] is False

    def test_刚过阈值就告警(self):
        h = judge_health(_summary(79, 21), _summary(99, 0))
        assert h["untrusted"] is True

    def test_两口径都空时不崩(self):
        """total=0 时不能除零"""
        h = judge_health({}, {})
        assert h["untrusted"] is False
        assert h["detail"]["snippet"]["failure_ratio"] == 0.0

    def test_明细里带可核对的条数(self):
        h = judge_health(_summary(49, 50), _summary(38, 61))
        assert h["detail"]["snippet"] == {"judged": 49, "unjudged": 50, "failure_ratio": 0.5051}
        assert h["detail"]["full"]["judged"] == 38
