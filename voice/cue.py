"""唤醒反馈音。

## 为什么不是 TTS

之前的「提示音」是让 TTS 念一个「嗯」，默认还关着（用户不要语气词）。
结果就是：用户喊了唤醒词，界面上没有任何回应，只有终端日志里多一行 ——
他根本不知道设备听没听见。

唤醒反馈和「回答前的语气词」是两件事：
- 语气词是**语义**的（「嗯」「好的」），用户明确不要；
- 唤醒反馈是**确认**，最好的形态是不占用语言通道的短提示音。

所以这里不用 TTS、不走网络：本地合成一段 240ms 的双音，`winsound` 异步播放，
零延迟、零请求、和回答内容无关。`VOICE_WAKE_CUE=0` 可关。

## 为什么写文件而不是内存播放

Python 的 `winsound` 明确不支持 `SND_MEMORY` 与 `SND_ASYNC` 组合
（会抛 RuntimeError）。写一次临时文件、之后一直复用，才能异步播。
"""

from __future__ import annotations

import io
import math
import struct
import sys
import tempfile
import wave
from pathlib import Path

_RATE = 16000
#: 两段音高：先中音确认「听到你了」，再高一点收尾，听起来像应答而不是报错
_TONES = ((880.0, 90), (1174.0, 110))
#: 两段之间的留白
_GAP_MS = 40
_AMP = 0.22
_FADE_MS = 8

_path: Path | None = None


def _tone(freq: float, ms: int) -> list[int]:
    count = int(_RATE * ms / 1000)
    fade = max(1, int(_RATE * _FADE_MS / 1000))
    samples: list[int] = []
    for i in range(count):
        value = math.sin(2 * math.pi * freq * i / _RATE)
        if i < fade:
            value *= i / fade
        elif i > count - fade:
            value *= max(0, count - i) / fade
        samples.append(int(value * _AMP * 32767))
    return samples


def wake_wav_bytes() -> bytes:
    """生成唤醒提示音（16kHz 单声道 16bit）。纯函数，便于单测。"""
    samples: list[int] = []
    for index, (freq, ms) in enumerate(_TONES):
        if index:
            samples.extend([0] * int(_RATE * _GAP_MS / 1000))
        samples.extend(_tone(freq, ms))

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(_RATE)
        handle.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buffer.getvalue()


def wake_wav_path() -> Path:
    """把提示音落到临时目录（只写一次），返回路径。"""
    global _path
    if _path is not None and _path.is_file():
        return _path
    target = Path(tempfile.gettempdir()) / "yunbiji-wake-cue.wav"
    target.write_bytes(wake_wav_bytes())
    _path = target
    return target


def play_wake_chime() -> bool:
    """异步播放唤醒提示音。非 Windows 或播放失败返回 False（调用方只记日志）。"""
    if sys.platform != "win32":
        return False
    try:
        import winsound

        winsound.PlaySound(
            str(wake_wav_path()),
            winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
        )
        return True
    except Exception:  # noqa: BLE001 —— 反馈音失败不该影响唤醒本身
        return False
