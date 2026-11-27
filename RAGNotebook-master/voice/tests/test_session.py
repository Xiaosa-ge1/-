"""会话链路自测（全打桩，不碰麦克风 / 网络 / 扬声器）。

跑法：backend/.venv/Scripts/python.exe -m unittest discover -s voice/tests -v
"""
from __future__ import annotations

import json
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
from voice.recorder import VoiceRecorder  # noqa: E402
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


class AckPhraseTests(unittest.TestCase):
    def test_phrases_are_cached_to_disk_and_reused_offline(self):
        """第二次启动直接读缓存，不再调 TTS —— 断网也能播。"""
        from voice.tts import TTSSpeaker

        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)

        client = MagicMock()
        client.synthesize.return_value = b"fake-mp3"
        speaker = TTSSpeaker(client, work_dir=Path(work))
        speaker.prepare_phrases({"plan": "好的，我看下计划"})
        self.assertEqual(client.synthesize.call_count, 1)
        self.assertTrue(speaker._phrases_ready.is_set())
        with patch.object(speaker, "_play", return_value=True):
            self.assertTrue(speaker.play_phrase_async("plan"))  # 不阻塞

        second = MagicMock()
        speaker2 = TTSSpeaker(second, work_dir=Path(work))
        speaker2.prepare_phrases({"plan": "好的，我看下计划"})
        second.synthesize.assert_not_called()
        self.assertTrue(speaker2._phrases)

    def test_missing_phrase_returns_false(self):
        from voice.tts import TTSSpeaker

        speaker = TTSSpeaker(MagicMock())
        self.assertFalse(speaker.play_phrase_async("plan"))

    def test_phrase_failure_does_not_raise(self):
        import tempfile

        from voice.tts import TTSSpeaker

        client = MagicMock()
        client.synthesize.side_effect = RuntimeError("TTS 挂了")
        # 🔴 必须用独立 work_dir（2026-11-27）：默认目录是 %TEMP%/ragnotebook-voice，
        # 真机准备过应答短语后缓存就在那儿 —— 命中缓存就不会调 TTS，
        # 这条「合成失败」的分支被测成空白，测试在这台机器上会假失败。
        with tempfile.TemporaryDirectory() as work:
            speaker = TTSSpeaker(client, work_dir=Path(work))
            with patch("voice.tts.logger"):
                speaker.prepare_phrases({"plan": "好的，我看下计划"})
        self.assertTrue(speaker._phrases_ready.is_set())
        self.assertEqual(speaker._phrases, {})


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

    def test_is_active_flips_on_voice_without_waiting_for_segment_end(self):
        """开口就能被上层看见 —— 空闲计时要在这一刻取消，不能等断句。"""
        vad = VADSegmenter(rms_threshold=300, min_voice_ms=150, silence_ms=400)
        voice = (np.sin(np.arange(480, dtype=np.float64) / 16000 * 2 * np.pi * 220) * 3000).astype(np.int16)
        self.assertFalse(vad.is_active)
        vad.push(voice)
        self.assertTrue(vad.is_active)


class RecordingSpeaker:
    """记录「播了什么」和「播的时候麦是不是关的」。"""

    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.paused: list[bool] = []
        # 播过哪些应答短语（按意图 key 记，如 plan / presence）
        self.phrases: list[str] = []
        self.listener = None

    def play_phrase_async(self, key: str, on_start=None, on_end=None) -> bool:
        self.phrases.append(key)
        if on_start is not None:
            on_start()
        # 假实现同步「播完」：思考阶段要立刻把麦开回来，否则听不到打断
        if on_end is not None:
            on_end()
        return True

    def speak(self, text: str) -> bool:
        self.spoken.append(text)
        if self.listener is not None:
            self.paused.append(self.listener.is_capture_paused)
        return True

    def speak_stream(self, sentences, stop=None, on_first_play=None) -> bool:
        first = True
        while True:
            item = sentences.get()
            if item is None:
                return True
            if stop is not None and stop.is_set():
                return True
            if first:
                first = False
                # 真正要播第一句时记录：这时麦克风必须是关的
                if self.listener is not None:
                    self.paused.append(self.listener.is_capture_paused)
                if on_first_play is not None:
                    on_first_play()
            self.spoken.append(item)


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

        # 显式结束：退出待唤醒，会话关闭（保持原行为）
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

    def test_ack_is_played_right_after_the_command(self):
        """收到指令立刻按意图播一句应答，不等 Agent 首字。"""
        self.listener.feed_text("小薇小薇今天有什么计划")
        self.assertEqual(self.speaker.phrases, ["plan"])

    def test_ack_matches_the_intent(self):
        """「帮我找一下昨天的笔记」必须判成找笔记，不能被「昨天」带跑。"""
        self.listener.feed_text("小薇小薇")
        self.speaker.phrases.clear()
        self.client.transcribe = MagicMock(return_value="帮我找一下昨天的笔记")
        self.listener._handle_segment(b"wav")
        self.assertEqual(self.speaker.phrases, ["search_note"])

    def test_turn_is_written_to_local_recorder(self):
        """一轮问答要能落成可复盘的记录：指标有耗时，转写有原文。"""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        self.session.recorder = VoiceRecorder(root, mode="all")

        self.listener.feed_text("小薇小薇今天有什么计划")

        day = next(root.iterdir())
        row = json.loads((day / "metrics.jsonl").read_text(encoding="utf-8").strip())
        self.assertEqual(row["intent"], "plan")
        self.assertIsNotNone(row["first_play_ms"])
        turn = json.loads(next((day / "turns").iterdir()).read_text(encoding="utf-8"))
        self.assertEqual(turn["query"], "今天有什么计划")
        self.assertIn("九点写周报", turn["answer"])

    def test_ack_is_on_by_default(self):
        self.assertTrue(VoiceConfig().ack_enabled)

    def test_ack_can_be_turned_off(self):
        self.listener.config.ack_enabled = False
        self.listener.feed_text("小薇小薇今天有什么计划")
        self.assertEqual(self.speaker.phrases, [])

    def test_presence_is_spoken_on_wake_without_command(self):
        """只喊唤醒词：要出声应一句「在」，不能只有提示音。"""
        self.listener.feed_text("小薇小薇")
        self.assertEqual(self.speaker.phrases, ["presence"])

    def test_presence_is_spoken_when_named_again(self):
        """会话中再喊一声「小薇」：说「在」，不送 Agent。"""
        self.listener.feed_text("小薇小薇")
        self.speaker.phrases.clear()
        self.client.transcribe = MagicMock(return_value="小薇")
        self.listener._handle_segment(b"wav")
        self.assertEqual(self.speaker.phrases, ["presence"])
        self.client.collect_answer.assert_not_called()

    def test_timing_logs_cover_full_chain(self):
        """时间点必须在日志里，才能定位慢在哪一段。

        「首句开播」是用户真正听到第一个字的时刻，比 first_token 更接近体感。
        """
        with self.assertLogs("launcher.voice", level="INFO") as captured:
            self.listener.feed_text("小薇小薇在吗")
        joined = "\n".join(captured.output)
        for marker in ("提问", "首句开播", "Agent 完成", "回答已播报"):
            self.assertIn(marker, joined)

    def test_idle_timeout_defaults_to_30s_and_returns_to_idle(self):
        """2026-11-25 起默认 30 秒静默退回（推翻「只有显式结束才退」）。"""
        self.assertEqual(VoiceConfig().idle_timeout, 30)
        self.listener.config.idle_timeout = 0.1
        self.listener.feed_text("小薇小薇")  # 只有唤醒词，进聆听等指令
        self.assertEqual(self.listener.state, LISTENING)
        time.sleep(0.4)
        self.assertEqual(self.listener.state, IDLE)

    def test_idle_end_starts_a_new_conversation_on_next_wake(self):
        """静默退出会关闭本次会话：下次唤醒必须是新 session_id（保持原行为）。"""
        self.listener.config.idle_timeout = 0.1
        self.listener.feed_text("小薇小薇")
        old_sid = self.session.session_id
        self.assertTrue(old_sid)

        time.sleep(0.4)
        self.assertEqual(self.listener.state, IDLE)
        self.assertEqual(self.session.session_id, "")

        self.listener.feed_text("小薇小薇")
        self.assertEqual(self.listener.state, LISTENING)
        self.assertTrue(self.session.session_id)
        self.assertNotEqual(self.session.session_id, old_sid)

    def test_ignored_segment_still_rearms_idle_timer(self):
        """一声咳嗽被拦掉之后，空闲计时器必须还在。

        之前 `handle_utterance` 先把计时器取消，遇到噪声/单独喊名字/转写为空
        就直接 return，计时器再也装不回来 —— 自动结束等于永久失效。
        """
        self.listener.config.idle_timeout = 30
        self.listener.feed_text("小薇小薇")
        self.session._arm_idle_timer = MagicMock()

        self.client.transcribe = MagicMock(return_value="嗯")
        self.listener._handle_segment(b"wav")

        self.session._arm_idle_timer.assert_called()

    def test_speech_start_cancels_idle_timer(self):
        """开口那一刻就要取消空闲计时，否则 30 秒到点会从句子中间切人。"""
        self.listener.config.idle_timeout = 30
        self.listener.feed_text("小薇小薇")
        self.session._cancel_idle_timer()  # 先清掉真实计时器，避免测试结束后才触发
        self.session._cancel_idle_timer = MagicMock()

        self.listener._on_speech_start()  # 模拟 VAD 静音→人声

        self.session._cancel_idle_timer.assert_called()

    def test_stop_command_during_thinking_cancels_the_turn(self):
        """思考阶段说「停」：取消请求、回到聆听，但不结束会话。"""
        started = threading.Event()
        observed_stop = threading.Event()

        def slow(_q, _s, **kwargs):
            started.set()
            stop = kwargs.get("stop")
            for _ in range(100):
                if stop is not None and stop.is_set():
                    observed_stop.set()
                    return ""
                time.sleep(0.02)
            return "太慢了"

        self.client.collect_answer = MagicMock(side_effect=slow)
        self.client.transcribe = MagicMock(return_value="停")
        self.listener.config.barge_in = True
        record_root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, record_root, True)
        self.session.recorder = VoiceRecorder(record_root, mode="metrics")

        runner = threading.Thread(target=self.listener.feed_text, args=("小薇小薇帮我找笔记",))
        runner.start()
        self.assertTrue(started.wait(2))

        # 模拟用户在思考时开口：采集线程会把段塞进队列，_ask 自己取
        self.listener._segments.put_nowait(b"wav-stop")
        runner.join(4)

        # Agent 线程是独立收尾的（stop 置位后下一帧退出），要给它一点时间
        self.assertTrue(observed_stop.wait(2))
        self.assertEqual(self.listener.state, LISTENING)
        self.assertFalse(self.listener.is_capture_paused)
        self.assertTrue(self.session.session_id)  # 只是取消这一轮，不是结束会话

        # 记录里必须能看出这一轮是被打断的，否则报告里的「打断」永远是 0
        row = json.loads(
            (next(record_root.iterdir()) / "metrics.jsonl").read_text(encoding="utf-8").strip()
        )
        self.assertTrue(row["interrupted"])
        self.assertTrue(row["cancelled"])

    def test_normal_speech_during_thinking_does_not_cancel(self):
        """思考时说的普通话只丢弃，不能把这一轮掐掉。"""
        started = threading.Event()
        release = threading.Event()

        def slow(_q, _s, **kwargs):
            started.set()
            release.wait(2)
            on_text = kwargs.get("on_text")
            if on_text:
                on_text("找到三篇笔记。", "")
            return "找到三篇笔记。"

        self.client.collect_answer = MagicMock(side_effect=slow)
        self.client.transcribe = MagicMock(return_value="今天天气不错")
        self.listener.config.barge_in = True

        runner = threading.Thread(target=self.listener.feed_text, args=("小薇小薇帮我找笔记",))
        runner.start()
        self.assertTrue(started.wait(2))
        self.listener._segments.put_nowait(b"wav-chat")
        time.sleep(0.3)

        release.set()
        runner.join(4)

        self.assertIn("找到三篇笔记。", self.spoken)
        self.client.collect_answer.assert_called_once()

    def test_ack_end_does_not_reopen_mic_after_playback_started(self):
        """应答结束回调和首句开播撞车时，麦克风必须保持关闭（防自我收录）。"""
        self.listener.set_state(THINKING)
        self.listener.pause_capture()
        self.session._playback_started.set()

        self.session._after_ack()

        self.assertTrue(self.listener.is_capture_paused)

    def test_barge_in_is_on_by_default(self):
        self.assertTrue(VoiceConfig().barge_in)

    def test_session_stays_usable_after_a_turn(self):
        """一轮结束后还在聆听态，能接着问下一句。"""
        self.listener.config.barge_in = True
        self.listener.feed_text("小薇小薇今天有什么计划")
        self.assertEqual(self.listener.state, LISTENING)
        self.assertTrue(self.session.session_id)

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
