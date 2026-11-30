"""常驻采集与 VAD 断句。

本地只跑一个固定门限的能量 VAD（纯算术、零模型文件），切出「有人声的短段」
才交给上层。静音和键盘/风扇这类瞬时噪声根本不产生网络请求 —— 这既省 CPU，
也把「待唤醒时上传云端」的范围压到最小：只上传确实有人说话的那几秒。
"""
from __future__ import annotations

import io
import wave

import numpy as np


class VADSegmenter:
    """把连续的 PCM 帧切成一段段完整人声。

    纯状态机、不碰音频设备，所以可以直接喂合成波形做单测。
    """

    def __init__(
        self,
        sample_rate: int = 16000,
        rms_threshold: int = 300,
        min_voice_ms: int = 150,
        silence_ms: int = 400,
        max_segment_ms: int = 30000,
        adaptive: bool = False,
        noise_ratio: float = 3.0,
        floor_min: int = 120,
        floor_max: int = 900,
    ) -> None:
        self.sample_rate = sample_rate
        self.rms_threshold = rms_threshold
        self.min_voice_ms = min_voice_ms
        self.silence_ms = silence_ms
        self.max_segment_ms = max_segment_ms

        # 🔴 自适应门限（2026-11-09）：固定 300 在两种场景都会坏 ——
        # 安静房间的远场/轻声说话 RMS 可能只有 150~250（永远唤不醒），
        # 风扇/空调底噪又可能常年在 300 以上（每帧都当人声，疯狂上云）。
        # 这里跟随底噪 EMA 抬降门限，上下限兜住极端值。
        self.adaptive = adaptive
        self.noise_ratio = noise_ratio
        self.floor_min = floor_min
        self.floor_max = floor_max
        # 初始化成「让有效门限等于 rms_threshold」，避免刚启动就跳变
        self._noise = max(0.0, (rms_threshold - 40.0) / max(noise_ratio, 0.1))

        self._blocks: list[np.ndarray] = []
        self._voiced_ms = 0.0
        self._silence_ms = 0.0
        self._total_ms = 0.0
        self._active = False

    def effective_threshold(self) -> float:
        """当前生效的门限。非自适应时就是构造参数。"""
        if not self.adaptive:
            return float(self.rms_threshold)
        return max(self.floor_min, min(self.floor_max, self._noise * self.noise_ratio + 40.0))

    @property
    def is_active(self) -> bool:
        """已经检测到人声、正在收音（还没断句）。

        上层用它在「开口那一刻」做动作（取消空闲计时、界面提示「正在接收」），
        不能等断句才做 —— 那时一句话已经说完了。
        """
        return self._active

    def push(self, pcm: np.ndarray) -> list[np.ndarray]:
        """喂一帧，返回本帧触发产出的完整段（通常是 0 或 1 段）。"""
        if pcm.size == 0:
            return []
        pcm = np.asarray(pcm, dtype=np.int16)
        rms = float(np.sqrt(np.mean(np.square(pcm.astype(np.float64)))))
        frame_ms = len(pcm) * 1000.0 / self.sample_rate
        threshold = self.effective_threshold()

        if rms >= threshold:
            if not self._active:
                self._reset()
                self._active = True
            self._blocks.append(pcm.copy())
            self._voiced_ms += frame_ms
            self._total_ms += frame_ms
            self._silence_ms = 0.0
        elif self._active:
            # 句尾静音也要收进段里，否则尾音会被切掉
            self._blocks.append(pcm.copy())
            self._total_ms += frame_ms
            self._silence_ms += frame_ms
        elif self.adaptive:
            # 只在「确认是静音」时更新底噪：语音段会把 EMA 拉高，反而抬高门限
            self._noise += 0.05 * (rms - self._noise)

        if self._active and (self._silence_ms >= self.silence_ms or self._total_ms >= self.max_segment_ms):
            return self._emit()
        return []

    def flush(self) -> list[np.ndarray]:
        """停止采集时把没说完的一段吐出来。"""
        return self._emit() if self._active else []

    def reset(self) -> None:
        """丢弃当前半句。

        播报期间采集被静音，恢复时若不重置，暂停前那半句会和播报后的第一句
        拼成一段，被当成一句莫名其妙的提问。
        """
        self._reset()

    def _reset(self) -> None:
        self._blocks = []
        self._voiced_ms = 0.0
        self._silence_ms = 0.0
        self._total_ms = 0.0
        self._active = False

    def _emit(self) -> list[np.ndarray]:
        voiced_ms = self._voiced_ms
        segment = np.concatenate(self._blocks) if self._blocks else None
        self._reset()
        if segment is None or voiced_ms < self.min_voice_ms:
            return []
        return [segment]


def pcm_to_wav(pcm: np.ndarray, sample_rate: int = 16000) -> bytes:
    """16kHz / 16bit / 单声道 WAV —— 已实测被 XingChenGSR-V1.0 接受。

    不用 MediaRecorder 的 webm/opus：服务端是否解码 opus 未验证，本机也没有
    ffmpeg 兜底转码（见 docs/decision-tracking/voice-assistant-plan.md §2.3）。
    """
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(np.ascontiguousarray(pcm, dtype="<i2").tobytes())
    return buf.getvalue()


def pick_input_device(sample_rate: int = 16000) -> int | None:
    """挑一个原生支持 16kHz 的输入设备，省掉 PortAudio 重采样。

    全都不支持就返回 None，交给 sounddevice 用默认设备自己转换；找不到设备
    也不该让启动器崩掉，真正的失败由 RawInputStream 抛给调用方记录。
    """
    import sounddevice as sd  # noqa: PLC0415 —— 只在真正开麦时才 import

    try:
        devices = sd.query_devices()
        default = sd.default.device
        default_in = default[0] if isinstance(default, (list, tuple)) else default
    except Exception:  # noqa: BLE001 —— 设备枚举失败不该影响启动
        return None

    order: list[int] = []
    if isinstance(default_in, int) and default_in >= 0:
        order.append(default_in)
    order.extend(i for i, d in enumerate(devices) if d.get("max_input_channels", 0) > 0)

    seen: set[int] = set()
    for index in order:
        if index in seen:
            continue
        seen.add(index)
        try:
            sd.check_input_settings(device=index, samplerate=sample_rate, channels=1, dtype="int16")
        except Exception:  # noqa: BLE001
            continue
        return index
    return None
