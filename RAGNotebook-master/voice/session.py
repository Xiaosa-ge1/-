"""唤醒后的会话状态机（批次 2）。

用户定的规则在这里闭环：唤醒后所有输入都当提问、多轮复用同一个 session_id、
回答播报后**不退出**，只有显式说结束才退回待唤醒。

整轮流程跑在 listener 的 worker 线程里（同步、串行）：
    ASR → pause_capture → Agent SSE → TTS 播报 → resume_capture → 继续听
`pause_capture` 是关键：没有它，播报声会被自己收成下一句提问，无限循环。
"""
from __future__ import annotations

import logging
import threading
import time
import uuid

from voice.tts import TTSSpeaker
from voice.wake_listener import LISTENING, THINKING, WakeListener
from voice.wake_words import is_end_command

logger = logging.getLogger("launcher.voice")


class VoiceSession:
    def __init__(self, listener: WakeListener, speaker: TTSSpeaker | None = None) -> None:
        self.listener = listener
        self.client = listener.client
        self.speaker = speaker or TTSSpeaker(self.client)
        self._session_id = ""
        self._lock = threading.Lock()

    @property
    def session_id(self) -> str:
        with self._lock:
            return self._session_id

    def on_wake(self, text: str, wav: bytes, remainder: str) -> None:
        """唤醒回调。同一段里唤醒词后面紧跟着的话直接当第一轮提问。"""
        self._new_session()
        if remainder:
            logger.info("【语音】唤醒段自带第一轮提问 %d 字", len(remainder))
            self._ask(remainder)

    def handle_utterance(self, wav: bytes) -> None:
        """会话中每一段人声 → 提问 / 结束词。"""
        if self.listener.state != LISTENING:
            return
        t_asr = time.monotonic()
        try:
            query = (self.client.transcribe(wav) or "").strip()
        except Exception as exc:  # noqa: BLE001 —— 一段失败不能结束会话
            logger.warning("【语音】提问转写失败：%s", exc)
            return
        logger.info("【语音】提问 ASR %.2fs → %d 字", time.monotonic() - t_asr, len(query))
        if not query:
            return
        if is_end_command(query):
            self.end()
            return
        self._ask(query)

    def ask_text(self, text: str) -> None:
        """不经过麦克风的提问入口（自测 / js_api 排障用）。"""
        query = (text or "").strip()
        if not query:
            return
        if is_end_command(query):
            self.end()
            return
        self._ask(query)

    def end(self) -> None:
        """显式结束：清掉会话上下文，退回待唤醒。"""
        logger.info("【语音】显式结束，会话关闭（session_id 清空）")
        with self._lock:
            self._session_id = ""
        self.listener.end_session()

    def _new_session(self) -> None:
        with self._lock:
            self._session_id = str(uuid.uuid4())
        logger.info("【语音】会话开始 session_id=%s", self._session_id)

    def _ask(self, query: str) -> None:
        with self._lock:
            sid = self._session_id
        if not sid:
            self._new_session()
            with self._lock:
                sid = self._session_id

        t0 = time.monotonic()
        logger.info("【语音】提问 %d 字 → Agent（session_id=%s）", len(query), sid)
        # 🔴 从这一刻起到播报结束，麦克风一律不收声
        self.listener.pause_capture()
        self.listener.set_state(THINKING, "云笔迹 · 处理中")

        # 🔴 首声：缓存的提示语异步播出，不阻塞下面的 Agent 请求。
        # 没有它，用户要等 Agent 全链路跑完才听到第一个声音（实测约 20s）。
        if self.listener.config.cue_enabled:
            cue = getattr(self.speaker, "play_cue_async", None)
            if callable(cue):
                cue()
        logger.info("【语音】首声已触发 +%.2fs", time.monotonic() - t0)

        progress_count = 0

        def on_progress(kind: str, detail: str) -> None:
            # 阶段事件只做耗时观测；日志限量，避免工具多的轮次刷屏
            nonlocal progress_count
            progress_count += 1
            if progress_count <= 12:
                logger.info("【语音】Agent 阶段 +%.2fs %s %s", time.monotonic() - t0, kind, detail)

        try:
            try:
                answer = self.client.collect_answer(query, sid, on_progress=on_progress)
            except Exception:  # noqa: BLE001
                logger.exception("【语音】Agent 请求失败")
                answer = "抱歉，我刚才没答上来，请再说一遍。"
            logger.info("【语音】Agent 完成 +%.2fs，回答 %d 字", time.monotonic() - t0, len(answer))
            if not answer:
                answer = "我没听清，能再说一遍吗？"
            try:
                self.speaker.speak(answer)
            except Exception:  # noqa: BLE001
                logger.exception("【语音】播报失败")
            logger.info("【语音】回答已播报 +%.2fs，会话保持（不退出）", time.monotonic() - t0)
        finally:
            # 无论成功失败都必须恢复，否则会话卡死在 thinking 且麦一直关着
            self.listener.set_state(LISTENING, "云笔迹 · 在听")
            self.listener.resume_capture()
