"""唤醒后的会话状态机（批次 2）。

用户定的规则在这里闭环：唤醒后所有输入都当提问、多轮复用同一个 session_id、
回答播报后**不退出**，只有显式说结束才退回待唤醒。

整轮流程跑在 listener 的 worker 线程里（同步、串行）：
    ASR → pause_capture → Agent SSE（边吐字边分句合成播报）→ resume_capture → 继续听
`pause_capture` 是关键：没有它，播报声会被自己收成下一句提问，无限循环。

🔴 2026-11-09 三处补强：
1. **可中止**：`cancel()` 立即让 `_ask` 收尾（Agent 读流在独立线程，取消不必等下一帧）。
2. **token 失效不再静默**：401 会口头提示「请重新登录」并结束会话，而不是每句都无声丢弃。
3. **分句流式播报**：Agent 吐字即切句、首句一到就合成开播，后续句子边播边合成。
"""
from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from collections.abc import Callable

from voice.backend_client import AuthError, NetworkError
from voice.cue import play_wake_chime
from voice.offline import PendingAudio
from voice.tts import MAX_SPEECH_CHARS, SentenceBuffer, TTSSpeaker
from voice.wake_listener import LISTENING, THINKING, WakeListener
from voice.wake_words import (
    is_end_command,
    is_meaningful_query,
    is_single_wake,
    is_wake_word,
    split_wake_word,
)

logger = logging.getLogger("launcher.voice")

EventSink = Callable[[str, dict], None]


class VoiceSession:
    def __init__(
        self,
        listener: WakeListener,
        speaker: TTSSpeaker | None = None,
        pending: PendingAudio | None = None,
        cue_player: Callable[[], bool] | None = None,
    ) -> None:
        self.listener = listener
        self.client = listener.client
        self.speaker = speaker or TTSSpeaker(self.client)
        # 唤醒反馈音：默认真的播；测试注入一个哑实现，免得跑单测时音箱乱响
        self.cue_player = cue_player or play_wake_chime
        self._session_id = ""
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._busy = threading.Event()
        self._idle_timer: threading.Timer | None = None
        self._auth_notified_at = 0.0
        # 断网留存：只存会话中的提问，不存待唤醒时的环境人声
        self.pending = pending or PendingAudio()
        # 页面回推：语音回合要能直接出现在 AI 对话页（批次 D）
        self.event_sink: EventSink | None = None

    @property
    def session_id(self) -> str:
        with self._lock:
            return self._session_id

    def set_event_sink(self, sink: EventSink | None) -> None:
        self.event_sink = sink

    def _emit(self, kind: str, **payload) -> None:
        sink = self.event_sink
        if sink is None:
            return
        try:
            sink(kind, payload)
        except Exception:  # noqa: BLE001 —— 页面推送失败不能影响语音链路
            logger.debug("语音事件推送失败", exc_info=True)

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------

    def on_wake(self, text: str, wav: bytes, remainder: str) -> None:
        """唤醒回调。同一段里唤醒词后面紧跟着的话直接当第一轮提问。"""
        # 🔴 先给反馈再干活（2026-11-16）：用户此前只能从终端日志判断有没有唤醒。
        # 一声 240ms 的本地双音，零延迟、不走网络；唤醒段自带提问时也照样响 ——
        # 它确认的是「听见了」，不是「我要开始回答了」。
        if getattr(self.listener.config, "wake_cue", True):
            if self.cue_player():
                logger.info("【语音】唤醒反馈音已播放")
            else:
                logger.warning("【语音】唤醒反馈音播放失败（不影响会话）")
        self._cancel_idle_timer()
        self._new_session()
        if not remainder:
            self._arm_idle_timer()
            return
        if not is_meaningful_query(remainder):
            # 「小薇小薇啊」这类残余不进 Agent：只进聆听，等用户真正开口
            logger.info("【语音】唤醒段残余不是有效提问（%d 字），忽略", len(remainder))
            self._arm_idle_timer()
            return
        logger.info("【语音】唤醒段自带第一轮提问 %d 字", len(remainder))
        self._ask(remainder)

    def handle_utterance(self, wav: bytes) -> None:
        """会话中每一段人声 → 提问 / 结束词。"""
        self._cancel_idle_timer()
        if self.listener.state != LISTENING:
            return
        t_asr = time.monotonic()
        try:
            query = (self.client.transcribe(wav) or "").strip()
        except AuthError:
            self._auth_lost()
            return
        except NetworkError as exc:
            # 🔴 断网不能丢话：这段音频留在本机，网络恢复后由 retry_pending 补传
            logger.warning("【语音】提问转写失败（网络）：%s", exc)
            if self.listener.config.offline_enabled:
                self.pending.save(wav)
            return
        except Exception as exc:  # noqa: BLE001 —— 一段失败不能结束会话
            logger.warning("【语音】提问转写失败：%s", exc)
            return
        logger.info("【语音】提问 ASR %.2fs → %d 字", time.monotonic() - t_asr, len(query))
        if not query:
            return
        if is_end_command(query):
            self.end()
            return
        if (is_wake_word(query) or is_single_wake(query)) and not split_wake_word(query)[1]:
            # 🔴 2026-11-09 真机：唤醒命中后再喊一声「小薇」，会话态下唤醒检测是关的，
            # 它被当成提问送进 Agent，模型回了一句「嗯？」（日志 15:03:22）。
            # 这是叫名字，不是提问 —— 只留在聆听态，不消耗一次 Agent。
            logger.info("【语音】会话中单独喊唤醒词，只当叫名字，不送 Agent")
            return
        if not is_meaningful_query(query):
            # 🔴 2026-11-09：一声咳嗽/旁人「嗯」都会被转写成一两个字，
            # 以前会当成提问跑完整个 Agent（日志里的「提问 1 字」）。
            logger.info("【语音】忽略无效提问（%d 字，纯语气/噪声）", len(query))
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
        if not is_meaningful_query(query):
            logger.info("【语音】忽略无效提问（debug 入口）")
            return
        self._ask(query)

    def retry_pending(self) -> int:
        """补传断网时留下的提问。返回本轮补传成功的条数。

        只在聆听态且没有请求在跑时执行，一次最多补一条（避免网络刚恢复就
        连发一串 Agent 请求）。超过 10 分钟或重试 3 次的直接丢弃。
        """
        if not self.listener.config.offline_enabled:
            return 0
        if self.listener.state != LISTENING or self._busy.is_set():
            return 0
        for path in self.pending.items():
            if self.pending.expired(path):
                self.pending.drop(path)
                continue
            try:
                wav = path.read_bytes()
            except OSError:
                self.pending.drop(path)
                continue
            try:
                query = (self.client.transcribe(wav) or "").strip()
            except AuthError:
                return 0
            except Exception as exc:  # noqa: BLE001 —— 还是不通，留着下次再试
                logger.warning("【语音】断网音频重传失败：%s", exc)
                self.pending.fail(path)
                return 0
            self.pending.drop(path)
            if not query:
                continue
            if is_end_command(query):
                self.end()
                return 1
            if not is_meaningful_query(query):
                continue
            logger.info("【语音】断网音频重传成功，补送提问 %d 字", len(query))
            self._ask(query)
            return 1
        return 0

    def cancel(self) -> bool:
        """中止当前这一轮。返回 True 表示确实打断了一个在跑的请求。"""
        if self.listener.state == THINKING:
            logger.info("【语音】收到取消指令，中止当前请求")
            self._cancel.set()
            return True
        self.end()
        return False

    def end(self) -> None:
        """显式结束：清掉会话上下文，退回待唤醒。"""
        logger.info("【语音】显式结束，会话关闭（session_id 清空）")
        self._cancel_idle_timer()
        self._cancel.set()
        with self._lock:
            self._session_id = ""
        self.listener.end_session()

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _new_session(self) -> None:
        with self._lock:
            self._session_id = str(uuid.uuid4())
        logger.info("【语音】会话开始 session_id=%s", self._session_id)

    def _speech_origin(self) -> float:
        """「用户说完」的时刻（VAD 断句），用来算真实体感延迟。

        取不到或已经过期（比如 debug 入口直接喂文本）就退回当前时间。
        """
        now = time.monotonic()
        last = getattr(self.listener, "_last_voice_at", 0.0) or 0.0
        return last if 0 < now - last <= 10.0 else now

    def _arm_idle_timer(self) -> None:
        """空闲超时（默认关闭）：开着的话，静默 N 秒自动退回待唤醒。"""
        timeout = self.listener.config.idle_timeout
        if timeout <= 0:
            return
        self._cancel_idle_timer()
        timer = threading.Timer(timeout, self._idle_expired)
        timer.daemon = True
        self._idle_timer = timer
        timer.start()

    def _cancel_idle_timer(self) -> None:
        timer = self._idle_timer
        self._idle_timer = None
        if timer is not None:
            timer.cancel()

    def _idle_expired(self) -> None:
        if self.listener.state == LISTENING and not self._busy.is_set():
            logger.info("【语音】%.0f 秒无输入，自动退回待唤醒", self.listener.config.idle_timeout)
            self.end()

    def _auth_lost(self) -> None:
        """token 过期：说一句人话再退回待唤醒，别让用户对着空气说话。"""
        now = time.monotonic()
        if now - self._auth_notified_at > 30:
            self._auth_notified_at = now
            logger.warning("【语音】登录状态失效，提示用户重新登录")
            try:
                self.speaker.speak("登录状态失效了，请重新登录后再叫我。")
            except Exception:  # noqa: BLE001
                logger.exception("【语音】登录失效提示播报失败")
        self.end()

    def _ask(self, query: str) -> None:
        with self._lock:
            sid = self._session_id
        if not sid:
            self._new_session()
            with self._lock:
                sid = self._session_id

        if not self.client.has_token:
            self._auth_lost()
            return
        if self._busy.is_set():
            # 只有排障接口能走到这里（麦克风一路是串行的），别让两轮叠在一起
            logger.info("【语音】上一轮还在处理，忽略这次并发提问")
            return
        self._busy.set()

        self._cancel.clear()
        # 🔴 计时起点改成「VAD 断句那一刻」：以前从 _ask 入口计时，
        # 把整段 ASR（0.6~1.5s）漏在账外，日志里的「首声 +0.02s」比体感快一个量级。
        t0 = self._speech_origin()
        logger.info("【语音】提问 %d 字 → Agent（session_id=%s）", len(query), sid)
        self._emit("user", session_id=sid, text=query)
        # 🔴 从这一刻起到播报结束，麦克风一律不收声
        self.listener.pause_capture()
        self.listener.set_state(THINKING, "云笔迹 · 处理中")

        config = self.listener.config
        # 延迟门控：快回答一声不吭，慢回答才给一个极短语气词
        first_text = threading.Event()
        ack_timer: threading.Timer | None = None

        def play_ack() -> None:
            if first_text.is_set() or self._cancel.is_set():
                return
            cue = getattr(self.speaker, "play_cue_async", None)
            if callable(cue) and cue():
                logger.info("【语音】首字未到，播提示音 +%.2fs", time.monotonic() - t0)

        if config.cue_enabled and config.cue_mode != "off":
            ack_timer = threading.Timer(config.cue_delay_ms / 1000.0, play_ack)
            ack_timer.daemon = True
            ack_timer.start()
            logger.info("【语音】提示音已排程 +%.2fs（%dms 内无首字才播）", time.monotonic() - t0, config.cue_delay_ms)

        sentence_q: queue.Queue = queue.Queue()
        buffer = SentenceBuffer(min_chars=self.listener.config.tts_sentence_min)
        spoken = {"chars": 0, "cut": False}
        pushed = {"any": False}
        playback = threading.Thread(
            target=self.speaker.speak_stream,
            args=(sentence_q, self._cancel),
            kwargs={
                "on_first_play": lambda: logger.info(
                    "【语音】首句开播 +%.2fs（用户听到第一个字）", time.monotonic() - t0
                )
            },
            name="voice-playback",
            daemon=True,
        )
        playback.start()

        def push(sentence: str) -> None:
            pushed["any"] = True
            sentence_q.put(sentence)

        def on_text(delta: str, _detail: str = "") -> None:
            if spoken["cut"]:
                return
            for sentence in buffer.feed(delta):
                if not first_text.is_set():
                    # 首句已经产出：提示音没必要了，立刻撤销
                    first_text.set()
                    if ack_timer is not None:
                        ack_timer.cancel()
                if spoken["chars"] + len(sentence) > MAX_SPEECH_CHARS:
                    spoken["cut"] = True
                    push("后面还有内容，就不念了。")
                    return
                spoken["chars"] += len(sentence)
                push(sentence)

        progress_count = 0

        def on_progress(kind: str, detail: str) -> None:
            nonlocal progress_count
            progress_count += 1
            if progress_count <= 12:
                logger.info("【语音】Agent 阶段 +%.2fs %s %s", time.monotonic() - t0, kind, detail)

        result: dict[str, object] = {}

        def run_agent() -> None:
            try:
                result["answer"] = self.client.collect_answer(
                    query, sid, on_progress=on_progress, stop=self._cancel, on_text=on_text
                )
            except Exception as exc:  # noqa: BLE001
                result["error"] = exc

        worker = threading.Thread(target=run_agent, name="voice-agent", daemon=True)
        worker.start()
        cancelled = False
        while worker.is_alive():
            if self._cancel.is_set():
                cancelled = True
                break
            worker.join(0.2)

        try:
            if cancelled:
                logger.info("【语音】已取消 +%.2fs，不播报", time.monotonic() - t0)
                return

            error = result.get("error")
            answer = str(result.get("answer") or "")
            if error is not None:
                if isinstance(error, AuthError):
                    self._auth_lost()
                    return
                logger.error("【语音】Agent 请求失败：%s", error)
                answer = "抱歉，我刚才没答上来，请再说一遍。"
                push(answer)
            logger.info("【语音】Agent 完成 +%.2fs，回答 %d 字", time.monotonic() - t0, len(answer))
            for sentence in buffer.flush():
                if spoken["cut"]:
                    break
                if spoken["chars"] + len(sentence) > MAX_SPEECH_CHARS:
                    spoken["cut"] = True
                    push("后面还有内容，就不念了。")
                    break
                spoken["chars"] += len(sentence)
                push(sentence)
            if not answer:
                push("我没听清，能再说一遍吗？")
            elif not pushed["any"]:
                # 兜底：万一上游没走 on_text（例如换了收集实现），整段也要念出来
                push(answer)
            # 回答一到就推给页面：用户能一边听一边核对（建计划/记笔记尤其重要），
            # 不用等整段播完才看见。
            self._emit("answer", session_id=sid, text=answer)
            push(None)
            playback.join()
            logger.info("【语音】回答已播报 +%.2fs，会话保持（不退出）", time.monotonic() - t0)
        finally:
            # 无论成功失败都必须恢复，否则会话卡死在 thinking 且麦一直关着
            if ack_timer is not None:
                ack_timer.cancel()
            sentence_q.put(None)
            self.listener.set_state(LISTENING, "云笔迹 · 在听")
            self.listener.resume_capture()
            self._busy.clear()
            self._arm_idle_timer()
