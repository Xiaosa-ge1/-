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
from voice.backend_client import BackendClient  # noqa: E402
from voice.config import VoiceConfig  # noqa: E402
from voice.wake_words import is_end_command, is_wake_word, normalize, strip_wake_word  # noqa: E402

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

    def test_end_command_needs_a_short_standalone_sentence(self):
        self.assertTrue(is_end_command("结束"))
        self.assertTrue(is_end_command("结束对话吧"))
        self.assertTrue(is_end_command("退下吧"))
        # 子串命中会把会话误关，必须挡住
        self.assertFalse(is_end_command("这个项目的结束时间是什么"))
        self.assertFalse(is_end_command("关于结束条件我们再讨论一下计划安排"))
        self.assertFalse(is_end_command(""))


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
            mock_client.return_value.__enter__.return_value.post.return_value = response
            self.assertEqual(self.client.transcribe(b"wav"), "今天天气不错")

    def test_business_failure_is_not_silence(self):
        """后端业务失败是 200 + message，不能当成「没听清」静默吞掉。"""
        self.client.set_token("fake")
        response = MagicMock()
        response.json.return_value = {"code": 200, "message": "语音识别服务返回 500", "data": None}
        with patch("voice.backend_client.httpx.Client") as mock_client:
            mock_client.return_value.__enter__.return_value.post.return_value = response
            with self.assertRaises(RuntimeError):
                self.client.transcribe(b"wav")

    def test_wake_detection_uses_dedicated_model_without_jwt(self):
        """唤醒检测直连云端、用 SenseVoiceSmall、只需要 .env 里的 key 而非登录 JWT。"""
        cfg = VoiceConfig()
        self.assertFalse(self.client.has_token)
        response = MagicMock()
        response.json.return_value = {"text": "小薇小微。", "language": "Chinese"}
        with patch("voice.backend_client.httpx.Client") as mock_client:
            post = mock_client.return_value.__enter__.return_value.post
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
