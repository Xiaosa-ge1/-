"""会话链路自测（全打桩，不碰麦克风 / 网络 / 扬声器）。

跑法：backend/.venv/Scripts/python.exe -m unittest discover -s voice/tests -v
"""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from voice.audio import VADSegmenter  # noqa: E402
from voice.backend_client import AuthError, BackendClient, NetworkError  # noqa: E402
from voice.config import VoiceConfig  # noqa: E402
from voice.offline import PendingAudio  # noqa: E402
from voice.session import VoiceSession  # noqa: E402
from voice.tts import SentenceBuffer, clean_for_speech, split_sentences  # noqa: E402
from voice.wake_listener import IDLE, LISTENING, THINKING, WakeListener  # noqa: E402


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

    def test_truncation_prefers_sentence_boundary(self):
        """截断不能切在半个词上 —— 只在句末标点处收口。"""
        text = "第一句话说完。" * 40
        speech = clean_for_speech(text, limit=60)
        self.assertTrue(speech.startswith("第一句话说完。"))
        self.assertIn("就不念了", speech)

    def test_empty_input(self):
        self.assertEqual(clean_for_speech(""), "")
        self.assertEqual(clean_for_speech("   "), "")


class SentenceBufferTests(unittest.TestCase):
    def test_incremental_feed_emits_on_terminator(self):
        buffer = SentenceBuffer(min_chars=8)
        self.assertEqual(buffer.feed("今天有两条"), [])
        self.assertEqual(buffer.feed("计划。九点写"), ["今天有两条计划。"])
        self.assertEqual(buffer.flush(), ["九点写"])

    def test_short_sentences_are_merged(self):
        """「好。」单独发一次 TTS 请求不划算，攒到下一句一起播。"""
        self.assertEqual(split_sentences("好。然后呢。", min_chars=12), ["好。然后呢。"])

    def test_overlong_sentence_is_hard_wrapped(self):
        parts = split_sentences("啊" * 200, min_chars=12, max_chars=120)
        self.assertEqual([len(p) for p in parts], [120, 80])


class CollectAnswerTests(unittest.TestCase):
    def test_concatenates_incremental_response_chunks(self):
        client = BackendClient("http://127.0.0.1:1", VoiceConfig())
        events = [
            {"type": "response", "content": "", "session_id": "s1"},
            {"type": "tool_call", "tool_name": "list_plans"},
            {"type": "response", "content": "今天有"},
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

    def test_progress_events_only_cover_what_the_backend_actually_sends(self):
        """后端只发 response / tool_call / error / done，没有 thinking 事件。"""
        client = BackendClient("http://127.0.0.1:1", VoiceConfig())
        events = [
            {"type": "tool_call", "tool_name": "find_notes_tool"},
            {"type": "response", "content": "查到"},
            {"type": "response", "content": "三本书。"},
            {"type": "done"},
        ]
        client.agent_stream = MagicMock(return_value=iter(events))
        seen: list[tuple[str, str]] = []
        answer = client.collect_answer("最近看了什么书", "s1", on_progress=lambda k, d: seen.append((k, d)))
        self.assertEqual(answer, "查到三本书。")
        self.assertEqual(seen, [("tool_call", "find_notes_tool"), ("first_token", "")])

    def test_progress_callback_exception_does_not_break_answer(self):
        client = BackendClient("http://127.0.0.1:1", VoiceConfig())
        client.agent_stream = MagicMock(return_value=iter([{"type": "response", "content": "好的"}, {"type": "done"}]))
        answer = client.collect_answer("在吗", "s1", on_progress=lambda k, d: 1 / 0)
        self.assertEqual(answer, "好的")

    def test_text_deltas_are_forwarded_for_streaming_speech(self):
        client = BackendClient("http://127.0.0.1:1", VoiceConfig())
        events = [
            {"type": "response", "content": "今天有两条"},
            {"type": "response", "content": "计划。"},
            {"type": "done"},
        ]
        client.agent_stream = MagicMock(return_value=iter(events))
        deltas: list[str] = []
        client.collect_answer("计划", "s1", on_text=lambda d, _: deltas.append(d))
        self.assertEqual(deltas, ["今天有两条", "计划。"])

    def test_stop_event_breaks_the_stream(self):
        client = BackendClient("http://127.0.0.1:1", VoiceConfig())
        stop = threading.Event()

        def events():
            yield {"type": "response", "content": "第一段"}
            stop.set()
            yield {"type": "response", "content": "不该被收集"}

        client.agent_stream = MagicMock(return_value=events())
        self.assertEqual(client.collect_answer("在吗", "s1", stop=stop), "第一段")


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


class RecordingSpeaker:
    """记录「播了什么」和「播的时候麦是不是关的」。"""

    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.paused: list[bool] = []
        self.cues = 0
        self.listener = None

    def play_cue_async(self) -> bool:
        self.cues += 1
        return True

    def speak(self, text: str) -> bool:
        self.spoken.append(text)
        if self.listener is not None:
            self.paused.append(self.listener.is_capture_paused)
        return True

    def speak_stream(self, sentences, stop=None, on_first_play=None) -> bool:
        if self.listener is not None:
            self.paused.append(self.listener.is_capture_paused)
        fired = False
        while True:
            item = sentences.get()
            if item is None:
                return True
            if stop is not None and stop.is_set():
                return True
            self.spoken.append(item)
            if not fired and on_first_play is not None:
                fired = True
                on_first_play()


class SessionFlowTests(unittest.TestCase):
    def setUp(self):
        self.listener = WakeListener("http://127.0.0.1:1", VoiceConfig())
        self.listener.client.set_token("fake")
        self.client = self.listener.client

        self.client.collect_answer = MagicMock(return_value="今天有两条计划，九点写周报，三点看牙医。")
        self.client.transcribe = MagicMock(side_effect=["帮我查一下明天的安排", "结束对话"])

        self.speaker = RecordingSpeaker()
        self.speaker.listener = self.listener
        self.session = VoiceSession(self.listener, speaker=self.speaker, cue_player=lambda: True)
        self.listener.set_callbacks(self.session.on_wake, self.session.handle_utterance)

    @property
    def spoken(self) -> list[str]:
        return self.speaker.spoken

    @property
    def paused_during_speech(self) -> list[bool]:
        return self.speaker.paused

    def test_full_two_round_session_then_explicit_end(self):
        # 第 1 轮：唤醒词后半句直接当提问，不重新 ASR
        hit = self.listener.feed_text("小薇小薇今天有什么计划")
        self.assertTrue(hit)
        self.assertEqual(self.listener.state, LISTENING)  # 回答后不退出
        self.assertTrue(self.session.session_id)
        first_sid = self.session.session_id
        self.assertTrue(self.spoken)  # 回答被播报
        self.assertFalse(self.listener.is_capture_paused)  # 播完恢复开麦

        # 第 2 轮：不重喊唤醒词，session_id 复用
        self.spoken.clear()
        self.listener._handle_segment(b"wav-round-2")
        self.assertEqual(self.session.session_id, first_sid)
        self.assertTrue(self.spoken)
        self.assertEqual(self.listener.state, LISTENING)

        # 显式结束才退出
        self.listener._handle_segment(b"wav-end")
        self.assertEqual(self.listener.state, IDLE)
        self.assertEqual(self.session.session_id, "")
        self.assertEqual(self.paused_during_speech, [True, True])  # 播报期间采集必须是关的

    def test_long_sentence_about_end_does_not_close_session(self):
        self.client.transcribe = MagicMock(return_value="这个项目的结束时间是什么")
        self.listener.feed_text("小薇小薇")
        self.assertEqual(self.listener.state, LISTENING)
        self.listener._handle_segment(b"wav")
        self.assertEqual(self.listener.state, LISTENING)
        self.assertTrue(self.session.session_id)

    def test_wake_word_alone_in_session_is_not_a_question(self):
        """会话中再喊一声「小薇」只是叫名字 —— 不该送 Agent。

        真机 15:03:22：唤醒命中后 1 秒又喊了一声「小薇」，会话态下唤醒检测是关的，
        它被当成提问送进 Agent，模型回了一句「嗯？」，在对话记录里留了条没用的问答。
        """
        self.listener.feed_text("小薇小薇")
        self.assertEqual(self.listener.state, LISTENING)
        self.client.collect_answer.reset_mock()
        self.client.transcribe = MagicMock(return_value="小薇")
        self.listener._handle_segment(b"wav")
        self.client.collect_answer.assert_not_called()
        self.assertEqual(self.listener.state, LISTENING)

    def test_agent_failure_keeps_session_alive_and_reopens_mic(self):
        self.client.collect_answer = MagicMock(side_effect=RuntimeError("SSE 断了"))
        # 故意触发的异常会走 logger.exception，打桩掉避免测试输出一堆假堆栈
        with patch("voice.session.logger"):
            self.listener.feed_text("小薇小薇在吗")
        self.assertEqual(self.listener.state, LISTENING)
        self.assertFalse(self.listener.is_capture_paused)
        self.assertTrue(any("没答上来" in text for text in self.spoken))

    def test_fast_answer_never_plays_a_cue(self):
        """Agent 首字在门控时间内到达 → 一声不吭，直接进回答。

        cue 默认已关（用户不要语气词），这里显式打开是为了验证门控逻辑本身还在。
        """
        self.listener.config.cue_enabled = True
        self.listener.feed_text("小薇小薇今天有什么计划")
        self.assertEqual(self.speaker.cues, 0)
        self.assertTrue(self.spoken)

    def test_cue_is_off_by_default(self):
        """用户明确不要「嗯」「好的」这类填充词 ⇒ 默认不播语气词。"""
        self.assertFalse(VoiceConfig().cue_enabled)

    def test_slow_answer_plays_a_short_ack_after_the_delay(self):
        """慢回答才补一个极短语气词，且只补一次。"""

        def slow(q, s, **kwargs):
            time.sleep(1.2)
            on_text = kwargs.get("on_text")
            if on_text:
                on_text("今天有两条计划。", "")
            return "今天有两条计划。"

        self.client.collect_answer = MagicMock(side_effect=slow)
        self.listener.config.cue_enabled = True
        self.listener.config.cue_delay_ms = 200
        self.listener.feed_text("小薇小薇今天有什么计划")
        self.assertEqual(self.speaker.cues, 1)

    def test_timing_logs_cover_full_chain(self):
        """时间点必须在日志里，才能定位慢在哪一段。

        「首句开播」是用户真正听到第一个字的时刻，比 first_token 更接近体感。
        """
        with self.assertLogs("launcher.voice", level="INFO") as captured:
            self.listener.feed_text("小薇小薇在吗")
        joined = "\n".join(captured.output)
        for marker in ("提问", "首句开播", "Agent 完成", "回答已播报"):
            self.assertIn(marker, joined)

    def test_idle_timeout_is_opt_in_and_returns_to_idle(self):
        """默认 0 = 关闭（尊重「只有显式结束才退」）；显式打开才会自动收尾。"""
        self.assertEqual(VoiceConfig().idle_timeout, 0)
        self.listener.config.idle_timeout = 0.1
        self.listener.feed_text("小薇小薇")  # 只有唤醒词，进聆听等指令
        self.assertEqual(self.listener.state, LISTENING)
        time.sleep(0.4)
        self.assertEqual(self.listener.state, IDLE)

    def test_wake_word_with_trailing_particle_does_not_reach_agent(self):
        """「小薇小薇啊」只进聆听，不能把「啊」当提问送出去。"""
        self.listener.feed_text("小薇小薇啊")
        self.assertEqual(self.listener.state, LISTENING)
        self.client.collect_answer.assert_not_called()
        self.assertEqual(self.speaker.spoken, [])

    def test_noise_segment_is_ignored(self):
        """一声「嗯」不能触发一次完整 Agent 请求。"""
        self.client.transcribe = MagicMock(return_value="嗯")
        self.listener.feed_text("小薇小薇")
        self.listener._handle_segment(b"wav")
        self.client.collect_answer.assert_not_called()
        self.assertEqual(self.listener.state, LISTENING)

    def test_cancel_stops_an_in_flight_request(self):
        """思考期间麦克风是关的，必须有「点一下」的出口，且取消后立刻恢复开麦。"""
        started = threading.Event()

        def slow(q, s, **kwargs):
            started.set()
            stop = kwargs.get("stop")
            for _ in range(100):
                if stop is not None and stop.is_set():
                    return ""
                time.sleep(0.02)
            return "不该等到这里"

        self.client.collect_answer = MagicMock(side_effect=slow)
        worker = threading.Thread(target=self.session.ask_text, args=("查一下明天",))
        worker.start()
        self.assertTrue(started.wait(2.0))
        self.assertEqual(self.listener.state, THINKING)
        self.assertTrue(self.session.cancel())
        worker.join(3.0)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.listener.state, LISTENING)
        self.assertFalse(self.listener.is_capture_paused)
        self.assertEqual(self.spoken, [])

    def test_expired_token_is_announced_then_session_ends(self):
        self.client.transcribe = MagicMock(side_effect=AuthError("401"))
        self.listener.feed_text("小薇小薇")
        self.listener._handle_segment(b"wav")
        self.assertEqual(self.listener.state, IDLE)
        self.assertTrue(any("重新登录" in text for text in self.spoken))

    def test_missing_token_is_announced_instead_of_silence(self):
        self.listener.client.set_token("")
        self.session.ask_text("查一下明天")
        self.assertEqual(self.listener.state, IDLE)
        self.assertTrue(any("重新登录" in text for text in self.spoken))

    def test_answer_is_split_into_sentences_for_streaming_speech(self):
        def fake(q, s, **kwargs):
            on_text = kwargs.get("on_text")
            for piece in ("今天有两条计划。", "九点写周报。"):
                if on_text:
                    on_text(piece, "")
            return "今天有两条计划。九点写周报。"

        self.client.collect_answer = MagicMock(side_effect=fake)
        self.listener.feed_text("小薇小薇今天有什么计划")
        self.assertEqual(self.spoken, ["今天有两条计划。", "九点写周报。"])

    # ------------------------------------------------------------------
    # 断网留存与重传（批次 3）
    # ------------------------------------------------------------------

    def _offline_queue(self) -> PendingAudio:
        root = Path(tempfile.mkdtemp(prefix="voice-session-test-"))
        self.addCleanup(shutil.rmtree, root, True)
        queue = PendingAudio(root=root)
        self.session.pending = queue
        return queue

    def test_network_failure_saves_the_question(self):
        queue = self._offline_queue()
        self.client.transcribe = MagicMock(side_effect=NetworkError("断网"))
        self.listener.feed_text("小薇小薇")
        self.listener._handle_segment(b"wav-offline")
        self.assertEqual(len(queue.items()), 1)
        self.client.collect_answer.assert_not_called()
        self.assertEqual(self.listener.state, LISTENING)

    def test_retry_replays_the_saved_question_then_deletes_it(self):
        queue = self._offline_queue()
        queue.save(b"wav-offline")
        self.client.transcribe = MagicMock(return_value="帮我查一下明天的安排")
        self.listener.feed_text("小薇小薇")  # 进入聆听态
        self.assertEqual(self.session.retry_pending(), 1)
        self.assertEqual(self.client.collect_answer.call_args.args[0], "帮我查一下明天的安排")
        self.assertEqual(queue.items(), [])

    def test_retry_drops_noise_without_asking_the_agent(self):
        queue = self._offline_queue()
        queue.save(b"wav-noise")
        self.client.transcribe = MagicMock(return_value="嗯")
        self.listener.feed_text("小薇小薇")
        self.assertEqual(self.session.retry_pending(), 0)
        self.client.collect_answer.assert_not_called()
        self.assertEqual(queue.items(), [])

    def test_retry_is_skipped_while_a_turn_is_running(self):
        queue = self._offline_queue()
        queue.save(b"wav-offline")
        self.listener.feed_text("小薇小薇")
        self.session._busy.set()
        self.assertEqual(self.session.retry_pending(), 0)
        self.assertEqual(len(queue.items()), 1)
        self.session._busy.clear()


if __name__ == "__main__":
    unittest.main()
