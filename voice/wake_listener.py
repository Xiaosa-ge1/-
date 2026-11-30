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
import time
from collections.abc import Callable

import numpy as np

from voice.audio import VADSegmenter, pcm_to_wav, pick_input_device
from voice.backend_client import BackendClient
from voice.config import VoiceConfig
from voice.tray import TrayIcon
from voice.wake_words import is_single_wake, is_wake_word, mask_for_log, split_wake_word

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
        self._on_retry: Callable[[], None] | None = None
        # 用户开口那一刻（VAD 静音→人声）的回调，与「一段说完」区分开
        self._on_speech_start: Callable[[], None] | None = None
        # 状态变化回推（idle/listening/thinking/error），页面浮层用
        self._on_state: Callable[[str], None] | None = None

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
        # 🔴 跨段累计（2026-11-09）：真人喊两遍「小薇」中间常有 >400ms 停顿，
        # 会被 VAD 切成两段、每段只剩一个「小薇」，单段匹配必然漏。
        self._recent_text = ""
        self._recent_at = 0.0
        # 最近一次 VAD 断句（用户说完）的时刻，用于计算真实延迟
        self._last_voice_at = 0.0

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
        # 页面浮层靠这条推送做到「状态一变立刻到」，不再 1.5 秒轮询一次
        if self._on_state is not None:
            try:
                self._on_state(state)
            except Exception:  # noqa: BLE001 —— 推送失败不能影响语音
                logger.debug("状态回推失败", exc_info=True)

    def set_callbacks(self, on_wake: WakeCallback | None, on_utterance: UtteranceCallback | None) -> None:
        """会话层需要在 listener 之后构造（循环依赖），所以回调后挂。"""
        self._on_wake = on_wake
        self._on_utterance = on_utterance

    def set_retry_hook(self, hook: Callable[[], None] | None) -> None:
        """断网音频补传：由 worker 线程每 retry_interval 秒触发一次。"""
        self._on_retry = hook

    def set_speech_start_hook(self, hook: Callable[[], None] | None) -> None:
        """用户开口那一刻的回调（VAD 从静音转人声，还没断句）。

        空闲计时必须靠它取消：等到 `on_utterance`（一段说完）才取消，
        沉默 29 秒后开口的人会在说到第 2 秒时被计时器切断。
        """
        self._on_speech_start = hook

    def set_state_hook(self, hook: Callable[[str], None] | None) -> None:
        """状态变化回推（idle / listening / thinking / error）。"""
        self._on_state = hook

    def take_pending_segment(self) -> bytes | None:
        """取一段待处理的音频（没有就返回 None）。

        思考阶段 `_ask` 占着 worker，没人消费 `_segments`；由它自己来取，
        只判打断词。正常聆听时这个队列仍然归 worker。
        """
        try:
            return self._segments.get_nowait()
        except queue.Empty:
            return None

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
        self._recent_text = ""
        self.set_state(IDLE, "云笔迹 · 待唤醒（喊「小薇小薇」）")

    def feed_text(self, text: str) -> bool:
        """调试入口：不经过麦克风，直接喂一段转写文本走判定。

        自测和 js_api 用；命中返回 True。这里也走累计，行为与真实分段一致。
        """
        return self._judge(self._accumulate(text), b"")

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
        self.client.close()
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
            adaptive=self.config.rms_adaptive,
            noise_ratio=self.config.rms_noise_ratio,
            floor_min=self.config.rms_floor_min,
            floor_max=self.config.rms_floor_max,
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
            # 会话态可以更早断句：用户说完就想听回应；待唤醒时留够两遍「小薇」的停顿
            vad.silence_ms = (
                self.config.silence_ms_listening if self.state == LISTENING else self.config.silence_ms
            )
            pcm = np.frombuffer(indata, dtype="<i2").copy()
            was_active = vad.is_active
            for segment in vad.push(pcm):
                self._enqueue(segment)
            # 开口那一刻：断句要等到静音 1 秒后，这里不能等 ——
            # 空闲计时必须在用户张嘴时就取消，否则会从句子中间把人切断。
            if not was_active and vad.is_active and self._on_speech_start is not None:
                try:
                    self._on_speech_start()
                except Exception:  # noqa: BLE001 —— 回调出错不能影响采集
                    logger.debug("开口回调异常", exc_info=True)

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
        # 记下 VAD 断句时刻：这是「用户说完」的时间点，后续所有延迟都从这里算，
        # 否则会把整段 ASR 漏在账外，日志比体感快一个量级。
        self._last_voice_at = time.monotonic()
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
        next_retry = time.monotonic() + self.config.retry_interval
        while not self._stop.is_set():
            try:
                wav = self._segments.get(timeout=0.3)
            except queue.Empty:
                wav = None
            if wav is not None:
                try:
                    self._handle_segment(wav)
                except Exception:  # noqa: BLE001 —— 单段失败不能打死 worker
                    logger.exception("处理语音段时异常")
            if self._on_retry is not None and time.monotonic() >= next_retry:
                next_retry = time.monotonic() + self.config.retry_interval
                try:
                    self._on_retry()
                except Exception:  # noqa: BLE001 —— 补传失败不能打死 worker
                    logger.exception("补传待处理音频时异常")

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
        combined = self._accumulate(text)
        hit = self._judge(combined, wav)
        # 只记长度与命中依据：非唤醒字一律打码，不把待唤醒时的环境人声写进日志
        logger.info(
            "【语音】待唤醒片段 %d 字节 → %d 字，累计 %d 字「%s」，%s",
            len(wav), len(text), len(combined), mask_for_log(combined), "命中" if hit else "未命中",
        )

    def _accumulate(self, text: str) -> str:
        """把窗口内的相邻段转写拼起来再判一次。

        只保留尾部 48 字：足够覆盖「小薇…小薇 + 一句提问」，又不会无限增长。
        超过窗口就丢掉旧文本，避免把几分钟前的「小薇」和现在这次拼成误命中。
        """
        now = time.monotonic()
        if now - self._recent_at > self.config.wake_window:
            self._recent_text = ""
        self._recent_text = (self._recent_text + text)[-48:]
        self._recent_at = now
        return self._recent_text

    def _judge(self, text: str, wav: bytes) -> bool:
        strict = is_wake_word(text)
        if not strict and not (self.config.allow_single_wake and is_single_wake(text)):
            return False
        if self.state == LISTENING:
            return False
        # 唤醒词之前的内容一律丢弃（可能是上一段的环境音/闲聊）
        _, remainder = split_wake_word(text)
        self._recent_text = ""
        logger.info("【语音】唤醒命中（%s），残余文本 %d 字", "两遍" if strict else "单遍", len(remainder))
        self.set_state(LISTENING, "云笔迹 · 在听")
        if self._on_wake:
            try:
                self._on_wake(text, wav, remainder)
            except Exception:  # noqa: BLE001
                logger.exception("唤醒回调异常")
        return True
