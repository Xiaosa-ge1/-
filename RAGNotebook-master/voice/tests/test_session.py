"""批次 2 会话链路自测（全打桩，不碰麦克风 / 网络 / 扬声器）。

跑法：backend/.venv/Scripts/python.exe -m unittest discover -s voice/tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from voice.audio import VADSegmenter  # noqa: E402
from voice.backend_client import BackendClient  # noqa: E402
from voice.config import VoiceConfig  # noqa: E402
from voice.session import VoiceSession  # noqa: E402
from voice.tts import clean_for_speech  # noqa: E402
from voice.wake_listener import IDLE, LISTENING, WakeListener  # noqa: E402


class SpeechCleanTests(unittest.TestCase):
    def test_strips_markdown_and_citations(self):
        raw = "## 今天的安排\n- **09:00** 写周报 [1]\n| 时段 | 事项 |\n见 [详情](https://example.com)"
        speech = clean_for_speech(raw)
        self.assertNotIn("##", speech)
        self.assertNotIn("**", speech)
        self.assertNotIn("[1]", speech)
        self.assertNotIn("|", speech)
        self.assertNotIn("https://", speech)
        self.assertIn("详情", speech)
        self.assertIn("写周报", speech)

    def test_long_answer_is_truncated_with_hint(self):
        speech = clean_for_speech("啊" * 900)
        self.assertLess(len(speech), 450)
        self.assertTrue(speech.endswith("就不念了。"))

    def test_empty_input(self):
        self.assertEqual(clean_for_speech(""), "")
        self.assertEqual(clean_for_speech("   "), "")


class CollectAnswerTests(unittest.TestCase):
    def test_concatenates_incremental_response_chunks(self):
        client = BackendClient("http://127.0.0.1:1", VoiceConfig())
        events = [
            {"type": "response", "content": "", "session_id": "s1"},
            {"type": "thinking", "stage": "检索"},
            {"type": "response", "content": "今天有"},
            {"type": "tool_call", "tool_name": "list_plans"},
            {"type": "response", "content": "两条计划。"},
            {"type": "sources", "items": []},
            {"type": "done"},
        ]
        client.agent_stream = MagicMock(return_value=iter(events))
        self.assertEqual(client.collect_answer("今天有什么计划", "s1"), "今天有两条计划。")

    def test_error_without_answer_raises(self):
        client = BackendClient("http://127.0.0.1:1", VoiceConfig())
        client.agent_stream = MagicMock(return_value=iter([{"type": "error", "content": "模型超时"}, {"type": "done"}]))
        with self.assertRaises(RuntimeError):
            client.collect_answer("在吗", "s1")

    def test_progress_events_are_forwarded_for_latency_observation(self):
        client = BackendClient("http://127.0.0.1:1", VoiceConfig())
        events = [
            {"type": "thinking", "stage": "检索"},
            {"type": "tool_call", "tool_name": "find_notes_tool"},
            {"type": "response", "content": "查到"},
            {"type": "response", "content": "三本书。"},
            {"type": "done"},
        ]
        client.agent_stream = MagicMock(return_value=iter(events))
        seen: list[tuple[str, str]] = []
        answer = client.collect_answer("最近看了什么书", "s1", on_progress=lambda k, d: seen.append((k, d)))
        self.assertEqual(answer, "查到三本书。")
        self.assertEqual(
            seen,
            [("thinking", "检索"), ("tool_call", "find_notes_tool"), ("first_token", "")],
        )

    def test_progress_callback_exception_does_not_break_answer(self):
        client = BackendClient("http://127.0.0.1:1", VoiceConfig())
        client.agent_stream = MagicMock(return_value=iter([{"type": "response", "content": "好的"}, {"type": "done"}]))
        answer = client.collect_answer("在吗", "s1", on_progress=lambda k, d: 1 / 0)
        self.assertEqual(answer, "好的")


class CueTests(unittest.TestCase):
    def test_prepare_cue_caches_audio_and_play_is_async(self):
        from voice.tts import TTSSpeaker

        client = MagicMock()
        client.synthesize.return_value = b"fake-mp3"
        speaker = TTSSpeaker(client)
        speaker.prepare_cue("我在查")
        self.assertTrue(speaker._cue_ready.is_set())
        self.assertEqual(speaker._cue, b"fake-mp3")
        with patch.object(speaker, "_play", return_value=True):
            self.assertTrue(speaker.play_cue_async())  # 不阻塞，立刻返回

    def test_cache_not_ready_falls_back_to_system_beep(self):
        from voice.tts import TTSSpeaker

        speaker = TTSSpeaker(MagicMock())
        with patch.object(speaker, "_beep", return_value=True) as beep:
            self.assertTrue(speaker.play_cue_async())
            beep.assert_called_once()

    def test_prepare_cue_failure_still_marks_ready(self):
        from voice.tts import TTSSpeaker

        client = MagicMock()
        client.synthesize.side_effect = RuntimeError("TTS 挂了")
        speaker = TTSSpeaker(client)
        with patch("voice.tts.logger"):
            speaker.prepare_cue("我在查")
        self.assertTrue(speaker._cue_ready.is_set())
        self.assertIsNone(speaker._cue)
        with patch.object(speaker, "_beep", return_value=True) as beep:
            speaker.play_cue_async()
            beep.assert_called_once()


class VADResetTests(unittest.TestCase):
    def test_reset_drops_half_spoken_sentence(self):
        vad = VADSegmenter(rms_threshold=300, min_voice_ms=150, silence_ms=400)
        voice = (np.sin(np.arange(480, dtype=np.float64) / 16000 * 2 * np.pi * 220) * 3000).astype(np.int16)
        silent = np.zeros(480, dtype=np.int16)
        for _ in range(10):
            vad.push(voice)
        vad.reset()
        for _ in range(20):
            self.assertEqual(vad.push(silent), [])


class SessionFlowTests(unittest.TestCase):
    def setUp(self):
        self.listener = WakeListener("http://127.0.0.1:1", VoiceConfig())
        self.listener.client.set_token("fake")
        self.client = self.listener.client

        self.client.collect_answer = MagicMock(return_value="今天有两条计划，九点写周报，三点看牙医。")
        self.client.transcribe = MagicMock(side_effect=["帮我查一下明天的安排", "结束对话"])

        self.paused_during_speech: list[bool] = []
        self.speaker = MagicMock()

        def record_pause(_text):
            self.paused_during_speech.append(self.listener.is_capture_paused)
            return True

        self.speaker.speak.side_effect = record_pause
        self.session = VoiceSession(self.listener, speaker=self.speaker)
        self.listener.set_callbacks(self.session.on_wake, self.session.handle_utterance)

    def test_full_two_round_session_then_explicit_end(self):
        # 第 1 轮：唤醒词后半句直接当提问，不重新 ASR
        hit = self.listener.feed_text("小薇小薇今天有什么计划")
        self.assertTrue(hit)
        self.assertEqual(self.listener.state, LISTENING)  # 回答后不退出
        self.assertTrue(self.session.session_id)
        first_sid = self.session.session_id
        self.assertEqual(self.speaker.speak.call_count, 1)
        self.assertFalse(self.listener.is_capture_paused)  # 播完恢复开麦

        # 第 2 轮：不重喊唤醒词，session_id 复用
        self.listener._handle_segment(b"wav-round-2")
        self.assertEqual(self.session.session_id, first_sid)
        self.assertEqual(self.speaker.speak.call_count, 2)
        self.assertEqual(self.listener.state, LISTENING)

        # 显式结束才退出
        self.listener._handle_segment(b"wav-end")
        self.assertEqual(self.listener.state, IDLE)
        self.assertEqual(self.session.session_id, "")
        self.assertEqual(self.speaker.speak.call_count, 2)  # 结束词不触发播报

        # 播报期间采集必须是关的（自我收录死循环的唯一防线）
        self.assertEqual(self.paused_during_speech, [True, True])

    def test_long_sentence_about_end_does_not_close_session(self):
        self.client.transcribe = MagicMock(return_value="这个项目的结束时间是什么")
        self.listener.feed_text("小薇小薇")
        self.assertEqual(self.listener.state, LISTENING)
        self.listener._handle_segment(b"wav")
        self.assertEqual(self.listener.state, LISTENING)
        self.assertTrue(self.session.session_id)

    def test_agent_failure_keeps_session_alive_and_reopens_mic(self):
        self.client.collect_answer = MagicMock(side_effect=RuntimeError("SSE 断了"))
        # 故意触发的异常会走 logger.exception，打桩掉避免测试输出一堆假堆栈
        with patch("voice.session.logger"):
            self.listener.feed_text("小薇小薇在吗")
        self.assertEqual(self.listener.state, LISTENING)
        self.assertFalse(self.listener.is_capture_paused)
        self.speaker.speak.assert_called_once()
        self.assertIn("没答上来", self.speaker.speak.call_args.args[0])

    def test_cue_fires_before_agent_request(self):
        """首声必须在 Agent 请求之前触发，否则 20s 里前 20s 都是静音。"""
        order: list[str] = []
        self.speaker.play_cue_async.side_effect = lambda: order.append("cue")
        self.client.collect_answer = MagicMock(
            side_effect=lambda q, s, on_progress=None: (order.append("agent"), "回答。")[1]
        )
        self.listener.feed_text("小薇小薇在吗")
        self.assertEqual(order, ["cue", "agent"])

    def test_timing_logs_cover_full_chain(self):
        """四个时间点必须在日志里，才能定位 20s 到底花在哪一段。"""
        with self.assertLogs("launcher.voice", level="INFO") as captured:
            self.listener.feed_text("小薇小薇在吗")
        joined = "\n".join(captured.output)
        for marker in ("提问", "首声已触发", "Agent 完成", "回答已播报"):
            self.assertIn(marker, joined)


if __name__ == "__main__":
    unittest.main()
