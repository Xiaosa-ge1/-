"""唤醒反馈音。

只验生成出来的波形 —— 真去调 `winsound` 会让跑单测的机器响，
播放那三行靠真机验。

跑法：backend/.venv/Scripts/python.exe -m unittest discover -s voice/tests -v
"""
from __future__ import annotations

import io
import struct
import sys
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from voice.cue import wake_wav_bytes  # noqa: E402


class WakeCueTests(unittest.TestCase):
    def _wav(self):
        return wave.open(io.BytesIO(wake_wav_bytes()), "rb")

    def _samples(self) -> tuple[int, ...]:
        with self._wav() as handle:
            raw = handle.readframes(handle.getnframes())
        return struct.unpack(f"<{len(raw) // 2}h", raw)

    def test_is_valid_wav(self):
        with self._wav() as handle:
            self.assertEqual(handle.getnchannels(), 1)
            self.assertEqual(handle.getsampwidth(), 2)
            self.assertEqual(handle.getframerate(), 16000)

    def test_duration_between_200_and_400_ms(self):
        """太短听不清，太长会把后面的回答往后推。"""
        with self._wav() as handle:
            ms = handle.getnframes() / handle.getframerate() * 1000
        self.assertGreaterEqual(ms, 200)
        self.assertLessEqual(ms, 400)

    def test_not_silent(self):
        peak = max(abs(s) for s in self._samples())
        # 0.22 振幅约 7200；低于 3000 说明波形根本没写进去
        self.assertGreater(peak, 3000)
        # 也不能削顶，否则喇叭上会破音
        self.assertLess(peak, 32767)

    def test_fades_in_and_out(self):
        """硬切会在起止处爆音，听感是「啪」一声。"""
        samples = self._samples()
        self.assertLess(abs(samples[0]), 500)
        self.assertLess(abs(samples[-1]), 500)


if __name__ == "__main__":
    unittest.main()
