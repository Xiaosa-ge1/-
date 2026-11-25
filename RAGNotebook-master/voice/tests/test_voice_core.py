"""语音层纯逻辑自测（unittest，不需要 pytest 配置，也不碰麦克风与网络）。

跑法（项目根目录）：
    backend/.venv/Scripts/python.exe -m unittest discover -s voice/tests -v
"""
from __future__ import annotations

import sys
import unittest
import wave
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from voice.audio import VADSegmenter, pcm_to_wav  # noqa: E402
from voice.backend_client import AuthError, BackendClient  # noqa: E402
from voice.config import VoiceConfig  # noqa: E402
from voice.wake_listener import WakeListener  # noqa: E402
from voice.wake_words import (  # noqa: E402
    is_end_command,
    is_meaningful_query,
    is_single_wake,
    is_stop_command,
    is_wake_word,
    mask_for_log,
    normalize,
    split_wake_word,
    strip_wake_word,
)

FRAME = 480  # 30ms @ 16kHz


def voiced_frame() -> np.ndarray:
    t = np.arange(FRAME, dtype=np.float64) / 16000
    return (np.sin(2 * np.pi * 220 * t) * 3000).astype(np.int16)


def silent_frame() -> np.ndarray:
    return np.zeros(FRAME, dtype=np.int16)


class WakeWordTests(unittest.TestCase):
    def test_normalize_strips_punctuation_and_spaces(self):
        self.assertEqual(normalize("小薇， 小薇！"), "小薇小薇")

    def test_exact_and_punctuated_wake_word(self):
        for text in ("小薇小薇", "小薇，小薇", "小 薇 小 薇", "嗯，小薇小薇，帮我查一下"):
            with self.subTest(text=text):
                self.assertTrue(is_wake_word(text))

    def test_homophone_typos_from_asr(self):
        for text in ("小微小微", "晓薇小威", "小伟，小维"):
            with self.subTest(text=text):
                self.assertTrue(is_wake_word(text))

    def test_plain_sentence_is_not_a_wake_word(self):
        self.assertFalse(is_wake_word("小薇是谁"))
        self.assertFalse(is_wake_word("今天天气不错"))
        self.assertFalse(is_wake_word(""))

    def test_real_sensevoice_output_matches(self):
        """2026-11-09 实测：TTS 合成「小薇小薇」→ SenseVoiceSmall 输出「小薇小微。」"""
        self.assertTrue(is_wake_word("小薇小微。"))

    def test_gsr_merged_output_does_not_match(self):
        """GSR 把重复词合并成一次 → 这正是必须给唤醒检测单独换模型的原因。

        留着这条断言，防止以后有人「顺手」把唤醒检测改回 GSR。
        """
        self.assertFalse(is_wake_word("小薇"))
        self.assertFalse(is_wake_word("小薇，帮我查一下今天的计划。"))

    def test_strip_keeps_the_first_question(self):
        self.assertEqual(strip_wake_word("小薇小薇，帮我查下今天的计划"), "帮我查下今天的计划")
        self.assertEqual(strip_wake_word("小薇小薇"), "")

    def test_filler_between_two_repetitions_still_matches(self):
        """真人口语会夹「啊/嗯」：小薇啊小薇 也要算喊中。"""
        for text in ("小薇啊小薇", "小薇嗯小薇", "小微呀小微"):
            with self.subTest(text=text):
                self.assertTrue(is_wake_word(text))

    def test_single_wake_only_when_the_whole_utterance_is_the_word(self):
        """真机日志里三次尝试只有 2~4 个字 —— 只喊一遍时必须能醒。"""
        for text in ("小薇", "小微。", "小薇啊", "小薇呀！"):
            with self.subTest(text=text):
                self.assertTrue(is_single_wake(text))
        # 整句不是它就不能算，否则问一句「小薇是谁」就被唤醒
        for text in ("小薇是谁", "小薇说了什么", "今天天气不错", ""):
            with self.subTest(text=text):
                self.assertFalse(is_single_wake(text))

    def test_mask_keeps_only_wake_related_chars(self):
        """日志要能看出「小薇··」这种形状，但不能把环境人声记下来。"""
        masked = mask_for_log("小薇今天天气不错")
        self.assertTrue(masked.startswith("小薇"))
        self.assertNotIn("天气", masked)
        self.assertEqual(len(masked), 8)

    def test_trailing_particle_is_swallowed(self):
        """「小薇小薇啊」的「啊」不是提问 —— 这是「说出唤醒词却得到莫名其妙回复」的根因。"""
        self.assertEqual(split_wake_word("小薇小薇啊"), ("", ""))
        self.assertEqual(split_wake_word("小薇啊"), ("", ""))
        self.assertEqual(split_wake_word("小微小微哦"), ("", ""))
        self.assertEqual(strip_wake_word("小薇小薇嗯帮我查"), "帮我查")

    def test_noise_is_not_a_meaningful_query(self):
        for text in ("", "啊", "嗯", "哦", "嗯嗯", "哦哦", "哎呀", "呃呃"):
            with self.subTest(text=text):
                self.assertFalse(is_meaningful_query(text))
        for text in ("好", "对", "帮我查计划", "今天有什么安排"):
            with self.subTest(text=text):
                self.assertTrue(is_meaningful_query(text))

    def test_prefix_before_wake_word_is_not_a_question(self):
        """跨段累计后，唤醒词之前的闲聊不能被当成第一轮提问。"""
        self.assertEqual(strip_wake_word("今天天气不错小薇小薇帮我查"), "帮我查")
        self.assertEqual(strip_wake_word("今天天气不错小薇小薇"), "")

    def test_end_command_needs_a_short_standalone_sentence(self):
        self.assertTrue(is_end_command("结束"))
        self.assertTrue(is_end_command("结束对话吧"))
        self.assertTrue(is_end_command("关闭语音"))
        self.assertTrue(is_end_command("先这样吧"))
        self.assertTrue(is_end_command("退下吧"))
        # 子串命中会把会话误关，必须挡住
        self.assertFalse(is_end_command("这个项目的结束时间是什么"))
        self.assertFalse(is_end_command("关于结束条件我们再讨论一下计划安排"))
        self.assertFalse(is_end_command(""))
        # 🔴 2026-11-09 收紧的三个真实误杀场景
        self.assertFalse(is_end_command("退出了怎么办"))
        self.assertFalse(is_end_command("结束了吗"))
        self.assertFalse(is_end_command("不用了"))

    def test_stop_command_only_matches_whole_or_leading_phrase(self):
        self.assertTrue(is_stop_command("停"))
        self.assertTrue(is_stop_command("停一下"))
        self.assertTrue(is_stop_command("别说了"))
        self.assertTrue(is_stop_command("暂停吧"))
        self.assertTrue(is_stop_command("取消"))
        # 正常提问里带「停」不能误判
        self.assertFalse(is_stop_command("停电了怎么办"))
        self.assertFalse(is_stop_command("停止条件是哪些"))
        self.assertFalse(is_stop_command("等等我看看这个方案"))
        self.assertFalse(is_stop_command(""))
        # 「不用了」不是打断：它可能是在回答问题
        self.assertFalse(is_stop_command("不用了"))


class VADTests(unittest.TestCase):
    def setUp(self):
        self.vad = VADSegmenter(rms_threshold=300, min_voice_ms=150, silence_ms=400, max_segment_ms=30000)

    def test_one_segment_after_400ms_silence(self):
        produced = []
        for frame in [voiced_frame()] * 10 + [silent_frame()] * 20:
            produced.extend(self.vad.push(frame))
        self.assertEqual(len(produced), 1)
        # 静音累计到 400ms 就断句，剩下的空白帧不进段（会被下一段忽略）
        self.assertGreaterEqual(len(produced[0]), 10 * FRAME + 13 * FRAME)
        self.assertLess(len(produced[0]), 30 * FRAME)

    def test_keyboard_click_is_dropped(self):
        produced = []
        for frame in [voiced_frame()] + [silent_frame()] * 20:
            produced.extend(self.vad.push(frame))
        self.assertEqual(produced, [])

    def test_silence_alone_never_produces_a_request(self):
        produced = []
        for _ in range(100):
            produced.extend(self.vad.push(silent_frame()))
        self.assertEqual(produced, [])

    def test_max_segment_forces_a_cut(self):
        vad = VADSegmenter(rms_threshold=300, min_voice_ms=50, silence_ms=400, max_segment_ms=100)
        produced = []
        for _ in range(5):
            produced.extend(vad.push(voiced_frame()))
        self.assertEqual(len(produced), 1)

    def test_flush_returns_unfinished_segment(self):
        for _ in range(10):
            self.vad.push(voiced_frame())
        flushed = self.vad.flush()
        self.assertEqual(len(flushed), 1)
        self.assertEqual(len(flushed[0]), 10 * FRAME)

    def test_wav_header_is_16k_16bit_mono(self):
        wav_bytes = pcm_to_wav(voiced_frame())
        with wave.open(BytesIO(wav_bytes), "rb") as f:
            self.assertEqual(f.getnchannels(), 1)
            self.assertEqual(f.getsampwidth(), 2)
            self.assertEqual(f.getframerate(), 16000)
            self.assertEqual(f.getnframes(), FRAME)


class AdaptiveVADTests(unittest.TestCase):
    """固定门限 300 的两个反面：安静房间喊不醒、嘈杂房间每帧都当人声。"""

    @staticmethod
    def noisy_frame(amplitude: float) -> np.ndarray:
        t = np.arange(FRAME, dtype=np.float64) / 16000
        return (np.sin(2 * np.pi * 180 * t) * amplitude).astype(np.int16)

    def test_quiet_room_lowers_threshold(self):
        vad = VADSegmenter(rms_threshold=300, adaptive=True)
        for _ in range(60):
            vad.push(self.noisy_frame(10))
        self.assertLess(vad.effective_threshold(), 300)

    def test_loud_room_raises_threshold(self):
        vad = VADSegmenter(rms_threshold=300, adaptive=True)
        for _ in range(120):
            vad.push(self.noisy_frame(280))
        self.assertGreater(vad.effective_threshold(), 300)

    def test_far_field_voice_is_caught_in_quiet_room(self):
        vad = VADSegmenter(rms_threshold=300, adaptive=True, min_voice_ms=150, silence_ms=400)
        for _ in range(60):
            vad.push(self.noisy_frame(10))
        # 远场轻声：RMS 约 200，固定门限 300 会整段丢掉
        produced = []
        for _ in range(10):
            produced.extend(vad.push(self.noisy_frame(200)))
        for _ in range(20):
            produced.extend(vad.push(self.noisy_frame(10)))
        self.assertEqual(len(produced), 1)

    def test_steady_noise_alone_never_opens_a_segment(self):
        vad = VADSegmenter(rms_threshold=300, adaptive=True, min_voice_ms=150, silence_ms=400)
        produced = []
        for _ in range(300):
            produced.extend(vad.push(self.noisy_frame(280)))
        self.assertEqual(produced, [])


class WakeAccumulationTests(unittest.TestCase):
    """真人喊两遍中间停 >400ms 会被 VAD 切成两段，必须跨段累计才能命中。"""

    def setUp(self):
        self.listener = WakeListener("http://127.0.0.1:1", VoiceConfig())
        self.remainders: list[str] = []
        self.listener.set_callbacks(lambda text, wav, rem: self.remainders.append(rem), None)

    def test_single_syllable_wakes_immediately(self):
        """2026-11-09 真机：用户只喊一遍时也要能醒。"""
        self.assertTrue(self.listener.feed_text("小薇"))
        self.assertEqual(self.remainders, [""])

    def test_single_wake_can_be_disabled(self):
        cfg = VoiceConfig()
        cfg.allow_single_wake = False
        listener = WakeListener("http://127.0.0.1:1", cfg)
        listener.set_callbacks(lambda *_: self.remainders.append("hit"), None)
        self.assertFalse(listener.feed_text("小薇"))

    def test_two_single_syllable_segments_join_into_one_wake(self):
        # 「嗯小薇」不是整句只有唤醒词，所以第一段不命中；第二段拼起来才中
        self.assertFalse(self.listener.feed_text("嗯小薇"))
        self.assertTrue(self.listener.feed_text("小薇"))
        self.assertEqual(self.remainders, [""])

    def test_question_in_second_segment_becomes_first_turn(self):
        self.assertFalse(self.listener.feed_text("嗯小薇"))
        self.assertTrue(self.listener.feed_text("小薇帮我查下计划"))
        self.assertEqual(self.remainders, ["帮我查下计划"])

    def test_ambient_sentence_before_wake_is_discarded(self):
        self.assertFalse(self.listener.feed_text("今天天气不错"))
        self.assertTrue(self.listener.feed_text("小薇小薇"))
        self.assertEqual(self.remainders, [""])

    def test_window_expiry_drops_old_text(self):
        cfg = VoiceConfig()
        cfg.wake_window = 0.01
        cfg.allow_single_wake = False
        listener = WakeListener("http://127.0.0.1:1", cfg)
        listener.set_callbacks(lambda *_: self.remainders.append("hit"), None)
        listener.feed_text("嗯小薇")
        import time

        time.sleep(0.05)
        self.assertFalse(listener.feed_text("小薇"))


class BackendClientTests(unittest.TestCase):
    def setUp(self):
        self.client = BackendClient("http://127.0.0.1:9999", VoiceConfig())

    def test_no_token_means_no_request(self):
        with patch("voice.backend_client.httpx.Client") as mock_client:
            self.assertEqual(self.client.transcribe(b"wav"), "")
            mock_client.assert_not_called()

    def test_parse_success_response(self):
        self.client.set_token("fake")
        response = MagicMock()
        response.json.return_value = {"code": 200, "message": "success", "data": {"text": "今天天气不错"}}
        with patch("voice.backend_client.httpx.Client") as mock_client:
            mock_client.return_value.post.return_value = response
            self.assertEqual(self.client.transcribe(b"wav"), "今天天气不错")

    def test_business_failure_is_not_silence(self):
        """后端业务失败是 200 + message，不能当成「没听清」静默吞掉。"""
        self.client.set_token("fake")
        response = MagicMock()
        response.json.return_value = {"code": 200, "message": "语音识别服务返回 500", "data": None}
        with patch("voice.backend_client.httpx.Client") as mock_client:
            mock_client.return_value.post.return_value = response
            with self.assertRaises(RuntimeError):
                self.client.transcribe(b"wav")

    def test_expired_token_raises_auth_error(self):
        """401 不能再被当成「没说话」吞掉 —— 会话要能提示重新登录。"""
        self.client.set_token("expired")
        response = MagicMock()
        response.status_code = 401
        with patch("voice.backend_client.httpx.Client") as mock_client:
            mock_client.return_value.post.return_value = response
            with self.assertRaises(AuthError):
                self.client.transcribe(b"wav")

    def test_wake_detection_uses_dedicated_model_without_jwt(self):
        """唤醒检测直连云端、用 SenseVoiceSmall、只需要 .env 里的 key 而非登录 JWT。"""
        cfg = VoiceConfig()
        self.assertFalse(self.client.has_token)
        response = MagicMock()
        response.json.return_value = {"text": "小薇小微。", "language": "Chinese"}
        with patch("voice.backend_client.httpx.Client") as mock_client:
            post = mock_client.return_value.post
            post.return_value = response
            text = self.client.transcribe_wake(b"wav")

        self.assertEqual(text, "小薇小微。")
        self.assertTrue(is_wake_word(text))
        url, = post.call_args.args
        self.assertTrue(url.endswith("/audio/transcriptions"))
        self.assertEqual(post.call_args.kwargs["data"]["model"], cfg.wake_asr_model)
        self.assertNotEqual(post.call_args.kwargs["data"]["model"], cfg.asr_model)
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], f"Bearer {cfg.api_key}")

    def test_wake_detection_requires_api_key(self):
        cfg = VoiceConfig()
        cfg.api_key = ""
        client = BackendClient("http://127.0.0.1:9999", cfg)
        with self.assertRaises(RuntimeError):
            client.transcribe_wake(b"wav")


if __name__ == "__main__":
    unittest.main()
