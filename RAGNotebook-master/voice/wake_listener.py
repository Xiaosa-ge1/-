"""常驻监听 + 状态机（批次 1 采集，批次 2 会话）。

采集线程只做 VAD 与切段，worker 线程负责发 ASR 与判唤醒词 —— 网络往返
永远不会堵住 PortAudio 回调。唤醒后状态切到 listening，唤醒检测整个停掉
（会话中所有输入都交给上层当提问，不再二次判断唤醒）。

🔴 批次 2 的静音门控也在这里：`pause_capture()` 期间采集回调直接丢帧，
Agent 请求与 TTS 播报都不会被自己的声音收成下一句提问。`resume_capture()`
会清空积压段并重置 VAD，避免把暂停前那半句拼进新的一轮。
批次 3 接断网音频留存与前端状态浮层。
"""
from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable

import numpy as np

from voice.audio import VADSegmenter, pcm_to_wav, pick_input_device
from voice.backend_client import BackendClient
from voice.config import VoiceConfig
from voice.tray import TrayIcon
from voice.wake_words import is_wake_word, strip_wake_word

logger = logging.getLogger("launcher.voice")

IDLE = "idle"
LISTENING = "listening"
THINKING = "thinking"
ERROR = "error"

WakeCallback = Callable[[str, bytes, str], None]
UtteranceCallback = Callable[[bytes], None]


class WakeListener:
    def __init__(
        self,
        local_base: str,
        config: VoiceConfig,
        tray: TrayIcon | None = None,
        on_wake: WakeCallback | None = None,
        on_utterance: UtteranceCallback | None = None,
    ) -> None:
        self.client = BackendClient(local_base, config)
        self.config = config
        self.tray = tray
        self._on_wake = on_wake
        self._on_utterance = on_utterance

        self._segments: queue.Queue[bytes] = queue.Queue(maxsize=2)
        self._stop = threading.Event()
        self._capture_thread: threading.Thread | None = None
        self._worker_thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self._state = IDLE
        self._device: int | None = None
        # set = 允许采集；播报 / Agent 请求期间 clear，防止自我收录
        self._gate = threading.Event()
        self._gate.set()
        self._reset_vad = threading.Event()

    # ------------------------------------------------------------------
    # 对外
    # ------------------------------------------------------------------

    @property
    def state(self) -> str:
        with self._state_lock:
            return self._state

    def set_state(self, state: str, tip: str = "") -> None:
        with self._state_lock:
            self._state = state
        if self.tray:
            self.tray.set_state("thinking" if state == THINKING else state, tip)

    def set_callbacks(self, on_wake: WakeCallback | None, on_utterance: UtteranceCallback | None) -> None:
        """会话层需要在 listener 之后构造（循环依赖），所以回调后挂。"""
        self._on_wake = on_wake
        self._on_utterance = on_utterance

    @property
    def is_capture_paused(self) -> bool:
        return not self._gate.is_set()

    def pause_capture(self) -> None:
        """进入 Agent 请求 / 播报前调用：丢弃这段时间的全部音频。"""
        self._gate.clear()
        self._drain_segments()

    def resume_capture(self) -> None:
        """播报结束后调用：清空积压、丢掉暂停前的半句、重新开麦。"""
        self._drain_segments()
        self._reset_vad.set()
        self._gate.set()

    def _drain_segments(self) -> None:
        while True:
            try:
                self._segments.get_nowait()
            except queue.Empty:
                return

    def set_token(self, token: str) -> None:
        self.client.set_token(token)
        if token and self.tray and self.state == IDLE:
            self.tray.set_state(IDLE, "云笔迹 · 待唤醒（喊「小薇小薇」）")

    def end_session(self) -> None:
        """由结束词 / js_api 调用，退回待唤醒。"""
        # 万一在播报异常中断后结束，也要保证麦是开的
        self.resume_capture()
        self.set_state(IDLE, "云笔迹 · 待唤醒（喊「小薇小薇」）")

    def feed_text(self, text: str) -> bool:
        """调试入口：不经过麦克风，直接喂一段转写文本走判定。

        自测和 js_api 用；命中返回 True。
        """
        return self._judge(text, b"")

    def start(self) -> bool:
        if self._capture_thread is not None:
            return True
        self._stop.clear()
        self._gate.set()
        self._reset_vad.clear()
        self._worker_thread = threading.Thread(target=self._worker_loop, name="voice-worker", daemon=True)
        self._worker_thread.start()
        self._capture_thread = threading.Thread(target=self._capture_loop, name="voice-capture", daemon=True)
        self._capture_thread.start()
        logger.info("语音常驻监听已启动（VAD 门限 %s，静音 %sms 断句）", self.config.rms_threshold, self.config.silence_ms)
        if self.tray:
            self.tray.set_state(IDLE, "云笔迹 · 待唤醒（未登录）" if not self.client.has_token else "云笔迹 · 待唤醒")
        return True

    def stop(self) -> None:
        self._stop.set()
        for thread in (self._capture_thread, self._worker_thread):
            if thread is not None:
                thread.join(2.0)
        self._capture_thread = self._worker_thread = None
        logger.info("语音常驻监听已停止")

    # ------------------------------------------------------------------
    # 采集
    # ------------------------------------------------------------------

    def _capture_loop(self) -> None:
        try:
            import sounddevice as sd  # noqa: PLC0415 —— 只在开麦时加载
        except ImportError:
            logger.error("未安装 sounddevice，语音监听不可用")
            self.set_state(ERROR, "云笔迹 · 缺少 sounddevice")
            return

        vad = VADSegmenter(
            sample_rate=self.config.sample_rate,
            rms_threshold=self.config.rms_threshold,
            min_voice_ms=self.config.min_voice_ms,
            silence_ms=self.config.silence_ms,
            max_segment_ms=self.config.max_segment_ms,
        )
        blocksize = int(self.config.sample_rate * self.config.frame_ms / 1000)
        self._device = pick_input_device(self.config.sample_rate)

        def callback(indata, frames, time_info, status):  # noqa: ANN001
            # 🔴 播报 / 请求期间直接丢帧：不喂 VAD、不进队列，杜绝自我收录
            if not self._gate.is_set():
                return
            if self._reset_vad.is_set():
                vad.reset()
                self._reset_vad.clear()
            if status:
                logger.warning("音频采集状态：%s", status)
            pcm = np.frombuffer(indata, dtype="<i2").copy()
            for segment in vad.push(pcm):
                self._enqueue(segment)

        try:
            with sd.RawInputStream(
                samplerate=self.config.sample_rate,
                blocksize=blocksize,
                channels=1,
                dtype="int16",
                device=self._device,
                callback=callback,
            ):
                logger.info("麦克风已打开：device=%s，%dHz 单声道", self._device, self.config.sample_rate)
                while not self._stop.is_set():
                    self._stop.wait(0.2)
            for segment in vad.flush():
                self._enqueue(segment)
        except Exception as exc:  # noqa: BLE001 —— 麦克风被独占也只降级，不拖垮启动器
            logger.error("麦克风打开失败：%s", exc)
            self.set_state(ERROR, "云笔迹 · 麦克风不可用")

    def _enqueue(self, pcm: np.ndarray) -> None:
        wav = pcm_to_wav(pcm, self.config.sample_rate)
        try:
            self._segments.put_nowait(wav)
        except queue.Full:
            # ASR 还在忙时丢弃最旧积压，宁可漏一段也不让唤醒延迟几十秒
            try:
                self._segments.get_nowait()
                self._segments.put_nowait(wav)
            except queue.Empty:
                pass

    # ------------------------------------------------------------------
    # 判定
    # ------------------------------------------------------------------

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                wav = self._segments.get(timeout=0.3)
            except queue.Empty:
                continue
            try:
                self._handle_segment(wav)
            except Exception:  # noqa: BLE001 —— 单段失败不能打死 worker
                logger.exception("处理语音段时异常")

    def _handle_segment(self, wav: bytes) -> None:
        state = self.state
        if state == ERROR:
            self.set_state(IDLE, "云笔迹 · 待唤醒")
            state = IDLE

        if state == LISTENING:
            # 会话态不再判唤醒词，整段直接交给上层当提问
            if self._on_utterance:
                self._on_utterance(wav)
            else:
                logger.info("【语音】会话中收到一段 %d 字节（未挂会话回调）", len(wav))
            return
        if state != IDLE or not wav:
            return
        if not self.client.has_token:
            return

        try:
            # 待唤醒段走专用模型（保留重复词）；会话中的提问在批次 2 走 client.transcribe
            text = self.client.transcribe_wake(wav)
        except Exception as exc:  # noqa: BLE001
            logger.warning("唤醒检测 ASR 失败：%s", exc)
            self.set_state(ERROR, "云笔迹 · 识别失败，稍后重试")
            return

        if not text:
            return
        hit = self._judge(text, wav)
        # 只记长度与是否命中，不把待唤醒时听到的环境人声写进日志
        logger.info("【语音】待唤醒片段 %d 字节 → %d 字，%s", len(wav), len(text), "命中" if hit else "未命中")

    def _judge(self, text: str, wav: bytes) -> bool:
        if not is_wake_word(text):
            return False
        if self.state == LISTENING:
            return False
        remainder = strip_wake_word(text)
        logger.info("【语音】唤醒命中，残余文本 %d 字", len(remainder))
        self.set_state(LISTENING, "云笔迹 · 在听")
        if self._on_wake:
            try:
                self._on_wake(text, wav, remainder)
            except Exception:  # noqa: BLE001
                logger.exception("唤醒回调异常")
        return True
