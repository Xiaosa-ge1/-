"""本地语音记录的自测：只验证写盘、脱敏与清理，不碰麦克风/网络。

跑法：backend/.venv/Scripts/python.exe -m unittest voice.tests.test_recorder -v
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from voice.metrics import format_report, load_rows, percentile, summarize  # noqa: E402
from voice.recorder import VoiceRecorder  # noqa: E402
from voice.session import wav_duration_ms  # noqa: E402


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_all_mode_writes_metrics_turn_and_audio(self):
        recorder = VoiceRecorder(self.root, mode="all")
        turn = recorder.begin(query="帮我找笔记", wav=b"\0" * 100, speech_ms=1200, asr_ms=800)
        recorder.finish(turn, answer="找到三篇", total_ms=5200)

        day = next(self.root.iterdir())
        metrics = [
            json.loads(line)
            for line in (day / "metrics.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(len(metrics), 1)
        self.assertEqual(metrics[0]["asr_ms"], 800)
        self.assertEqual(metrics[0]["total_ms"], 5200)
        # 指标行不得带文本
        self.assertNotIn("query", metrics[0])
        self.assertNotIn("answer", metrics[0])

        turn_json = json.loads(next((day / "turns").iterdir()).read_text(encoding="utf-8"))
        self.assertEqual(turn_json["query"], "帮我找笔记")
        self.assertEqual(turn_json["answer"], "找到三篇")
        self.assertEqual(next((day / "audio").iterdir()).stat().st_size, 100)

    def test_metrics_mode_keeps_numbers_only(self):
        recorder = VoiceRecorder(self.root, mode="metrics")
        turn = recorder.begin(query="不该落盘的提问", wav=b"\0" * 100)
        recorder.finish(turn, answer="不该落盘的回答", total_ms=900)

        day = next(self.root.iterdir())
        self.assertTrue((day / "metrics.jsonl").is_file())
        self.assertFalse((day / "turns").exists())
        self.assertFalse((day / "audio").exists())

    def test_off_mode_writes_nothing(self):
        recorder = VoiceRecorder(self.root, mode="off")
        turn = recorder.begin(query="x", wav=b"\0" * 10)
        recorder.finish(turn, answer="y")
        self.assertFalse(any(self.root.iterdir()))

    def test_prune_drops_days_beyond_retention(self):
        recorder = VoiceRecorder(self.root, mode="all", days=2)
        old = self.root / (date.today() - timedelta(days=5)).isoformat()
        old.mkdir()
        (old / "metrics.jsonl").write_text("{}\n", encoding="utf-8")
        keep = self.root / date.today().isoformat()
        keep.mkdir()
        (keep / "metrics.jsonl").write_text("{}\n", encoding="utf-8")

        recorder.prune()

        self.assertFalse(old.exists())
        self.assertTrue(keep.exists())


class WavDurationTests(unittest.TestCase):
    def test_one_second_of_16k_mono(self):
        self.assertEqual(wav_duration_ms(b"\0" * (44 + 32000)), 1000)

    def test_too_short_returns_none(self):
        self.assertIsNone(wav_duration_ms(b""))
        self.assertIsNone(wav_duration_ms(b"\0" * 10))


class MetricsReportTests(unittest.TestCase):
    def test_percentile_edges(self):
        self.assertEqual(percentile([], 0.5), 0)
        self.assertEqual(percentile([5], 0.9), 5)
        self.assertEqual(percentile([100, 200], 0.5), 150)
        self.assertEqual(percentile(list(range(101)), 0.9), 90)

    def test_load_and_format(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        day = root / date.today().isoformat()
        day.mkdir()
        rows = [
            {"ts": 1, "asr_ms": 500, "ack_ms": 100, "first_text_ms": 2000,
             "first_play_ms": 3000, "total_ms": 6000, "cancelled": False, "interrupted": False, "error": ""},
            {"ts": 2, "asr_ms": 900, "ack_ms": 200, "first_text_ms": 4000,
             "first_play_ms": 6000, "total_ms": 10000, "cancelled": True, "interrupted": False, "error": ""},
        ]
        (day / "metrics.jsonl").write_text(
            "\n".join(json.dumps(row) for row in rows), encoding="utf-8"
        )

        loaded = load_rows(root, days=1)
        self.assertEqual(len(loaded), 2)
        stats = summarize(loaded)
        self.assertEqual(stats["asr_ms"]["p50"], 700)

        report = format_report(loaded, days=1)
        self.assertIn("2 轮", report)
        self.assertIn("语音转写", report)
        self.assertIn("取消 1", report)

    def test_empty_report(self):
        self.assertIn("没有语音记录", format_report([], 1))


if __name__ == "__main__":
    unittest.main()
