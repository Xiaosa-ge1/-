"""唤醒后的会话状态机（批次 2）。

用户定的规则在这里闭环：唤醒后所有输入都当提问、多轮复用同一个 session_id、
回答播报后**不退出**。退出有两条路：显式说结束词，或静默 30 秒自动退回
（2026-11-25 改定）；两条路都关闭本次会话，下次唤醒是**新对话**。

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

from voice.ack import PRESENCE_KEY, ack_text, match_intent
from voice.backend_client import AuthError, NetworkError
from voice.cue import play_wake_chime
from voice.offline import PendingAudio
from voice.tts import MAX_SPEECH_CHARS, SentenceBuffer, TTSSpeaker
from voice.wake_listener import LISTENING, THINKING, WakeListener
from voice.wake_words import (
    is_end_command,
    is_meaningful_query,
    is_single_wake,
    is_stop_command,
    is_wake_word,
    split_wake_word,
)

logger = logging.getLogger("launcher.voice")

EventSink = Callable[[str, dict], None]

#: 16kHz / 16bit / 单声道 WAV 的时长。只用于记录「这段话说了多久」。
_WAV_HEADER = 44


def wav_duration_ms(wav: bytes | None) -> int | None:
    if not wav or len(wav) <= _WAV_HEADER:
        return None
    return int((len(wav) - _WAV_HEADER) / (16000 * 2) * 1000)


class VoiceSession:
    def __init__(
        self,
        listener: WakeListener,
        speaker: TTSSpeaker | None = None,
        pending: PendingAudio | None = None,
        cue_player: Callable[[], bool] | None = None,
        recorder=None,
    ) -> None:
        self.listener = listener
        self.client = listener.client
        self.speaker = speaker or TTSSpeaker(self.client)
        # 开口即取消空闲计时：不能等「一段说完」，否则会从句子中间切断
        listener.set_speech_start_hook(self._on_speech_start)
        # 本地记录（优化阶段）：不传就是空实现，测试与浏览器模式不会写盘
        self.recorder = recorder
        # 唤醒反馈音：默认真的播；测试注入一个哑实现，免得跑单测时音箱乱响
        self.cue_player = cue_player or play_wake_chime
        self._session_id = ""
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._busy = threading.Event()
        self._idle_timer: threading.Timer | None = None
        # 本轮是否已经开始播报：应答播完的回调据此决定「要不要把麦开回来」
        self._playback_started = threading.Event()
        self._auth_notified_at = 0.0
        # 断网留存：只存会话中的提问，不存待唤醒时的环境人声
        self.pending = pending or PendingAudio()
        # 页面回推：语音回合要能直接出现在 AI 对话页（批次 D）
        self.event_sink: EventSink | None = None
        # 最近一次命中的意图，供记录与排障用（不改行为）
        self.last_intent = "generic"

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
        self._cancel_idle_timer()
        # 每次唤醒都是新对话：上一次会话在 end() 时已经关闭（session_id 清空）
        self._new_session()
        if not remainder:
            self._speak_presence()
            self._arm_idle_timer()
            return
        if not is_meaningful_query(remainder):
            # 「小薇小薇啊」这类残余不进 Agent：只进聆听，等用户真正开口
            logger.info("【语音】唤醒段残余不是有效提问（%d 字），忽略", len(remainder))
            self._speak_presence()
            self._arm_idle_timer()
            return
        logger.info("【语音】唤醒段自带第一轮提问 %d 字", len(remainder))
        # wav 也传下去：这一段既是唤醒词也是第一句提问，优化时要能回听
        self._ask(remainder, wav=wav, speech_ms=wav_duration_ms(wav), wake=True)

    def handle_utterance(self, wav: bytes) -> None:
        """会话中每一段人声 → 提问 / 结束词。"""
        self._cancel_idle_timer()
        try:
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
            asr_s = time.monotonic() - t_asr
            logger.info("【语音】提问 ASR %.2fs → %d 字", asr_s, len(query))
            if not query:
                return
            if is_end_command(query):
                self.end("结束词")
                return
            if (is_wake_word(query) or is_single_wake(query)) and not split_wake_word(query)[1]:
                # 🔴 2026-11-09 真机：唤醒命中后再喊一声「小薇」，会话态下唤醒检测是关的，
                # 它被当成提问送进 Agent，模型回了一句「嗯？」（日志 15:03:22）。
                # 这是叫名字，不是提问 —— 只留在聆听态，不消耗一次 Agent。
                # 2026-11-25：但必须**出声应一句「在」**，否则用户以为没听见。
                logger.info("【语音】会话中单独喊唤醒词，只当叫名字，不送 Agent")
                self._speak_presence()
                return
            if not is_meaningful_query(query):
                # 🔴 2026-11-09：一声咳嗽/旁人「嗯」都会被转写成一两个字，
                # 以前会当成提问跑完整个 Agent（日志里的「提问 1 字」）。
                logger.info("【语音】忽略无效提问（%d 字，纯语气/噪声）", len(query))
                return
            self._ask(
                query,
                wav=wav,
                speech_ms=wav_duration_ms(wav),
                asr_ms=int(asr_s * 1000),
            )
        finally:
            # 🔴 2026-11-25 修：**每一条退出路径都要重新装表**。
            # 之前咳嗽、单独喊名字、转写为空、断网都直接 return，计时器在函数
            # 开头被取消后再也没装上 —— 自动结束等于永久失效，只有下一次真正
            # 提问才会恢复。空闲计时是「兜底退出」，不能依赖用户再操作一次。
            self._arm_idle_timer()

    def ask_text(self, text: str) -> None:
        """不经过麦克风的提问入口（自测 / js_api 排障用）。"""
        query = (text or "").strip()
        if not query:
            return
        if is_end_command(query):
            self.end("结束词（debug 入口）")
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
                self.end("结束词（断网补传）")
                return 1
            if not is_meaningful_query(query):
                continue
            logger.info("【语音】断网音频重传成功，补送提问 %d 字", len(query))
            self._ask(query, wav=wav)
            return 1
        return 0

    def cancel(self) -> bool:
        """中止当前这一轮。返回 True 表示确实打断了一个在跑的请求。"""
        if self.listener.state == THINKING:
            logger.info("【语音】收到取消指令，中止当前请求")
            self._cancel.set()
            return True
        self.end("前端结束键")
        return False

    def end(self, reason: str = "显式结束") -> None:
        """退回待唤醒，并**关闭本次会话**。

        2026-11-25 确认保持原行为：**每次唤醒都是新对话**。上下文只在同一轮
        会话内复用；空闲超时、说结束词、点结束键都会把 session_id 清空，
        下次喊「小薇小薇」从零开始。
        """
        logger.info("【语音】%s，会话关闭（session_id 清空）", reason)
        self._cancel_idle_timer()
        self._cancel.set()
        with self._lock:
            self._session_id = ""
        self.listener.end_session()

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # 应答（收到指令 / 被叫名字）
    # ------------------------------------------------------------------

    def _drain_barge_in(self, turn=None) -> None:
        """思考阶段顺手处理麦克风里的音频：只认打断词，其它一律丢弃。

        这一轮正占着采集 worker（`_ask` 在它上面同步跑），所以由 `_ask` 自己
        从队列里取。不另开线程，也不改原有的同步模型 —— 代价是打断判定要走
        一次 ASR，通常 0.6~1.5 秒。
        """
        if not self.listener.config.barge_in:
            return
        while True:
            wav = self.listener.take_pending_segment()
            if wav is None:
                return
            try:
                text = (self.client.transcribe(wav) or "").strip()
            except AuthError:
                # token 失效：让 Agent 请求自己去报错，别在打断判定里结束会话
                return
            except Exception as exc:  # noqa: BLE001 —— 判定失败不能拖垮这一轮
                logger.warning("【语音】打断判定转写失败：%s", exc)
                continue
            if not text:
                continue
            if is_stop_command(text):
                logger.info("【语音】收到打断指令「%s」，取消当前请求", text)
                if turn is not None:
                    turn.interrupted = True
                self._cancel.set()
                return
            logger.info("【语音】处理中忽略一段（%d 字）", len(text))

    def _speak_ack(self, query: str, t0: float, turn=None) -> bool:
        """收到指令后的第一声：按意图说一句「好的，正在…」。

        调用点必须在 `pause_capture()` 之后 —— 这句话会被自己的麦克风收进去，
        而「好的，正在找笔记」完全能通过 `is_meaningful_query`，会变成一次
        莫名其妙的追问。

        :return: 是否真的开始播了。没播时调用方要负责把麦克风开回来。
        """
        intent = match_intent(query)
        self.last_intent = intent
        if turn is not None:
            turn.intent = intent
            turn.ack_text = ack_text(intent)
        if not self.listener.config.ack_enabled:
            return False
        player = getattr(self.speaker, "play_phrase_async", None)
        if not callable(player):
            return False

        fired = {"done": False}

        def on_start() -> None:
            if fired["done"]:
                return
            fired["done"] = True
            if turn is not None:
                turn.ack_ms = int((time.monotonic() - t0) * 1000)
            logger.info("【语音】应答「%s」开播 +%.2fs", ack_text(intent), time.monotonic() - t0)

        try:
            played = bool(player(intent, on_start=on_start, on_end=self._after_ack))
        except Exception:  # noqa: BLE001 —— 应答失败不能影响正式回答
            logger.exception("【语音】应答播放异常")
            return False
        if not played:
            logger.info("【语音】应答短语「%s」未就绪，跳过", intent)
        return played

    def _after_ack(self) -> None:
        """应答播完：把麦克风开回来，思考阶段要能听到「停」。

        播报已经开始就不能开：否则应答结束的回调和首句开播撞在一起，
        麦克风会在 TTS 播报期间被打开，自己收自己。
        """
        if self._playback_started.is_set():
            return
        if self.listener.state == THINKING and self.listener.config.barge_in:
            self.listener.resume_capture()

    def _speak_presence(self) -> None:
        """说一句「在」：首次唤醒，或会话中又被叫了一声。

        播之前**短暂闭麦**：这句话会被自己的麦克风收成一段人声，转写成「在」
        之后 `is_meaningful_query` 会放行，变成一句莫名其妙的提问送进 Agent。
        0.6 秒后恢复并重置 VAD —— 此时用户通常还没开口。
        """
        player = getattr(self.speaker, "play_phrase_async", None)
        played = False
        if self.listener.config.ack_enabled and callable(player):
            try:
                played = bool(player(PRESENCE_KEY))
            except Exception:  # noqa: BLE001 —— 应答失败不影响会话
                logger.exception("【语音】唤醒应答播放异常")

        if not played:
            # 短语没就绪（首次启动 / 断网 / TTS 挂了）：退回本地提示音，
            # 总之不能一片沉默 —— 用户此前就是靠「没声音」判断没唤醒。
            if getattr(self.listener.config, "wake_cue", True) and self.cue_player():
                logger.info("【语音】唤醒反馈音已播放（应答短语未就绪）")
            return

        logger.info("【语音】应答「%s」", ack_text(PRESENCE_KEY))
        self.listener.pause_capture()
        timer = threading.Timer(0.6, self._resume_after_presence)
        timer.daemon = True
        timer.start()

    def _resume_after_presence(self) -> None:
        # 这 0.6 秒里用户可能已经说了「结束」或触发了别的退出，只在聆听态恢复
        if self.listener.state == LISTENING:
            self.listener.resume_capture()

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
        """静默超时（2026-11-25 起默认 30 秒）：到点自动退回待唤醒。

        只在「聆听态且手上没活」时装表。思考/播报期间本来就不该要求用户说话，
        已经退回空闲后再装也没有意义 —— 那会留下一个永远不会生效的定时器，
        下次排查时还会误以为它在跑。
        """
        timeout = self.listener.config.idle_timeout
        if timeout <= 0:
            return
        if self.listener.state != LISTENING or self._busy.is_set():
            return
        self._cancel_idle_timer()
        timer = threading.Timer(timeout, self._idle_expired)
        timer.daemon = True
        self._idle_timer = timer
        timer.start()

    def _on_speech_start(self) -> None:
        """用户一张嘴就取消空闲计时。

        如果在「一段说完」才取消，沉默 29 秒后开口的人，会在说到第 2 秒时
        被计时器切断 —— 后半句还会因为已经退回待唤醒而被整段丢掉。
        """
        self._cancel_idle_timer()
        # 🔴 这是 PortAudio 的采集回调线程，不能做重活：evaluate_js 可能阻塞，
        # 会直接吃掉音频帧。开一条短线程只发一个事件，回调立刻返回。
        threading.Thread(target=self._emit, args=("speech_start",), daemon=True).start()

    def notify_state(self, state: str) -> None:
        """把原生状态推给页面（浮层用）。推送失败不影响语音本身。"""
        self._emit("state", state=state)

    def _cancel_idle_timer(self) -> None:
        timer = self._idle_timer
        self._idle_timer = None
        if timer is not None:
            timer.cancel()

    def _idle_expired(self) -> None:
        # 处理中（思考/播报）不退出：用户可能只是在等回答。
        # 这里直接返回 —— `_ask` 收尾时会重新装表，不需要在这儿补。
        if self._busy.is_set():
            return
        if self.listener.state == LISTENING:
            logger.info("【语音】%.0f 秒无输入，自动退回待唤醒", self.listener.config.idle_timeout)
            self.end("空闲超时")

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
        self.end("登录失效")

    def _ask(
        self,
        query: str,
        *,
        wav: bytes | None = None,
        speech_ms: int | None = None,
        asr_ms: int | None = None,
        wake: bool = False,
    ) -> None:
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
        # 本地记录：这一轮从「用户说完」开始算，音频与转写一起落盘
        turn = None
        if self.recorder is not None:
            turn = self.recorder.begin(
                query=query,
                wav=wav,
                speech_ms=speech_ms,
                asr_ms=asr_ms,
                wake=wake,
            )
        logger.info("【语音】提问 %d 字 → Agent（session_id=%s）", len(query), sid)
        self._emit("user", session_id=sid, text=query)
        self.listener.set_state(THINKING, "云笔迹 · 处理中")
        self._playback_started.clear()
        # 🔴 2026-11-25：应答期间短暂闭麦（否则「好的，正在找笔记」会被收成提问），
        # 播完立刻开回来 —— 思考阶段要能听到「停」。
        self.listener.pause_capture()
        if not self._speak_ack(query, t0, turn):
            self._after_ack()

        sentence_q: queue.Queue = queue.Queue()
        buffer = SentenceBuffer(min_chars=self.listener.config.tts_sentence_min)
        spoken = {"chars": 0, "cut": False}
        pushed = {"any": False}

        def on_first_play() -> None:
            if turn is not None:
                turn.first_play_ms = int((time.monotonic() - t0) * 1000)
            logger.info("【语音】首句开播 +%.2fs（用户听到第一个字）", time.monotonic() - t0)

        playback = threading.Thread(
            target=self.speaker.speak_stream,
            args=(sentence_q, self._cancel),
            kwargs={"on_first_play": on_first_play},
            name="voice-playback",
            daemon=True,
        )
        playback.start()

        def push(sentence: str) -> None:
            if not pushed["any"]:
                # 第一句要开口了：关麦，避免把自己的播报收成下一句提问。
                # 这一刻之前（思考阶段）麦克风是开的，专门用来听「停」。
                # 先立闸再关麦：应答可能此刻正好播完，不能在关麦后又被开回来。
                self._playback_started.set()
                self.listener.pause_capture()
            pushed["any"] = True
            sentence_q.put(sentence)

        def on_text(delta: str, _detail: str = "") -> None:
            if turn is not None and turn.first_text_ms is None:
                turn.first_text_ms = int((time.monotonic() - t0) * 1000)
            if spoken["cut"]:
                return
            for sentence in buffer.feed(delta):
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
            # 思考阶段麦克风是开的：顺手收一下打断
            self._drain_barge_in(turn)
            if self._cancel.is_set():
                cancelled = True
                break
            worker.join(0.05)

        outcome = {"answer": "", "cancelled": False, "error": ""}
        try:
            if cancelled:
                outcome["cancelled"] = True
                logger.info("【语音】已取消 +%.2fs，不播报", time.monotonic() - t0)
                return

            error = result.get("error")
            answer = str(result.get("answer") or "")
            if error is not None:
                outcome["error"] = type(error).__name__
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
            outcome["answer"] = answer
            push(None)
            playback.join()
            logger.info("【语音】回答已播报 +%.2fs，会话保持（不退出）", time.monotonic() - t0)
        finally:
            # 无论成功失败都必须恢复，否则会话卡死在 thinking 且麦一直关着
            sentence_q.put(None)
            if self.recorder is not None:
                self.recorder.finish(
                    turn,
                    answer=outcome["answer"],
                    cancelled=outcome["cancelled"],
                    interrupted=bool(turn.interrupted) if turn is not None else False,
                    error=outcome["error"],
                    total_ms=int((time.monotonic() - t0) * 1000),
                )
            self.listener.set_state(LISTENING, "云笔迹 · 在听")
            self.listener.resume_capture()
            self._busy.clear()
            self._arm_idle_timer()
