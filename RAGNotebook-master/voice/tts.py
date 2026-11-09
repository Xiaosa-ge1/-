"""语音播报 —— Windows 原生 MCI 播 mp3，零新增依赖。

为什么不用前端 `<audio>`：窗口最小化时 WebView2 页面会被节流，靠 JS 播报会
卡住或断续，和「请求链路搬到原生侧」是同一个理由。
为什么不用 winsound：它只认 WAV，而 TTS 返回的 WAV 头是流式长度（nframes 异常）；
mp3 更干净。WinMM 的 `mciSendStringW` 是系统自带 DLL，不需要装任何包。

`play <alias> wait` 会**同步阻塞到播完**，调用方据此判断何时恢复采集 ——
这正是「播报期间静音采集」能成立的前提。

🔴 2026-11-09 分句流式（解决「Agent 答完还要再等几秒 TTS」+ 听感像念稿）：
Agent 吐字时按句切分，第一句一到就合成开播，后面的句子在**播放的同时**合成。
对外入口是 `speak_stream(queue, stop)`：生产端往队列里塞句子，播完塞 None。
"""
from __future__ import annotations

import ctypes
import logging
import queue
import re
import sys
import tempfile
import threading
from collections.abc import Iterable
from ctypes import wintypes
from pathlib import Path

logger = logging.getLogger("launcher.voice")

_WIN = sys.platform == "win32"
if _WIN:
    import winsound  # 标准库，仅用于提示语还没缓存好时的即时兜底

    winmm = ctypes.WinDLL("winmm")
    winmm.mciSendStringW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.UINT, wintypes.HWND]
    winmm.mciSendStringW.restype = wintypes.DWORD

_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_CITATION = re.compile(r"\[\d+\]")
_MARKUP = re.compile(r"[*_`#|>]+")
_BULLET = re.compile(r"(?m)^\s*[-•·]\s+")
_SPACE = re.compile(r"\s+")
# 句末标点：中英文都算，换行也算一次自然停顿
_SENTENCE_END = re.compile(r"[。！？!?；;\n]+")
MAX_SPEECH_CHARS = 400
MAX_SENTENCE_CHARS = 120


def clean_for_speech(text: str, limit: int = MAX_SPEECH_CHARS) -> str:
    """把 Agent 的 Markdown 回答洗成适合朗读的纯文本。

    引用编号 `[1]`、加粗星号、标题 `#`、表格竖线、链接地址念出来全是噪音。
    超长回答在**句末**截断（不再切半个词），并加一句口头说明。
    """
    if not text:
        return ""
    speech = _MD_LINK.sub(r"\1", text)
    speech = _CITATION.sub("", speech)
    speech = _BULLET.sub("", speech)
    speech = _MARKUP.sub("", speech)
    speech = _SPACE.sub(" ", speech).strip()
    if len(speech) > limit:
        speech = _cut_at_sentence(speech, limit) + "，后面还有内容，就不念了。"
    return speech


def _cut_at_sentence(text: str, limit: int) -> str:
    """在 limit 之前找最后一个句末标点；找不到才硬切。"""
    head = text[:limit]
    for match in reversed(list(_SENTENCE_END.finditer(head))):
        if match.start() >= limit // 2:
            return head[:match.start()].rstrip()
    return head.rstrip()


def split_sentences(text: str, min_chars: int = 12, max_chars: int = MAX_SENTENCE_CHARS) -> list[str]:
    """整段文本 → 句子列表（短句会合并，长句硬切）。"""
    buffer = SentenceBuffer(min_chars=min_chars, max_chars=max_chars)
    return buffer.feed(text) + buffer.flush()


class SentenceBuffer:
    """增量喂字，吐出可以独立合成的句子。

    太短的句子（「好。」）不单独合成 —— 一次网络往返换两个字不划算，
    攒到下一个句末再一起播；没有标点的长句按 max_chars 硬切，避免一直不开口。
    """

    def __init__(self, min_chars: int = 12, max_chars: int = MAX_SENTENCE_CHARS) -> None:
        self.min_chars = max(1, min_chars)
        self.max_chars = max(self.min_chars, max_chars)
        self._buf = ""

    def feed(self, delta: str) -> list[str]:
        self._buf += delta or ""
        out: list[str] = []
        while True:
            match = _SENTENCE_END.search(self._buf)
            if match and match.end() >= self.min_chars:
                out.append(self._buf[: match.end()].strip())
                self._buf = self._buf[match.end():]
                continue
            if len(self._buf) >= self.max_chars:
                out.append(self._buf[: self.max_chars].strip())
                self._buf = self._buf[self.max_chars:]
                continue
            break
        return [s for s in out if s]

    def flush(self) -> list[str]:
        rest = self._buf.strip()
        self._buf = ""
        return [rest] if rest else []


class TTSSpeaker:
    """合成 + 播放。一次只播一句（加锁），避免两轮回答叠在一起。"""

    def __init__(self, client, work_dir: Path | None = None) -> None:
        self.client = client
        self._lock = threading.Lock()
        self._dir = work_dir or (Path(tempfile.gettempdir()) / "ragnotebook-voice")
        self._seq = 0
        self._cue: bytes | None = None
        self._cues: list[bytes] = []
        self._cue_index = 0
        self._cue_ready = threading.Event()

    # ------------------------------------------------------------------
    # 提示语
    # ------------------------------------------------------------------

    def prepare_cue(self, text: str | list[str] = "嗯") -> None:
        """启动时后台调一次：把提示语缓存下来，之后每次播出都是零网络。

        支持传多个短语气词（「嗯」「好」「嗯嗯」），播放时轮换 —— 每次都是
        同一句「我在查，请稍等」会非常机械。失败不抛：缓存没好时
        `play_cue_async()` 会降级到系统提示音。
        """
        texts = [text] if isinstance(text, str) else list(text)
        try:
            cues: list[bytes] = []
            for item in texts:
                try:
                    audio = self.client.synthesize(item)
                except Exception as exc:  # noqa: BLE001 —— 一个变体失败不影响其它
                    logger.warning("【语音】提示音「%s」预生成失败：%s", item, exc)
                    continue
                if audio:
                    cues.append(audio)
            self._cues = cues
            self._cue = cues[0] if cues else None
            logger.info("【语音】提示音已缓存 %d 个变体，共 %d 字节", len(cues), sum(len(c) for c in cues))
        finally:
            self._cue_ready.set()

    def play_cue_async(self) -> bool:
        """收到指令后立刻出声：**不阻塞**调用方，Agent 请求要紧接着发出。

        用独立线程播缓存语音；`_play` 里的锁保证它和正式播报不会叠在一起。
        缓存还没准备好（刚启动就唤醒）就退到本地系统提示音，同样是零网络、零等待。
        """
        if self._cue_ready.is_set() and self._cues:
            audio = self._cues[self._cue_index % len(self._cues)]
            self._cue_index += 1
            threading.Thread(target=self._play_cue_bytes, args=(audio,), name="voice-cue", daemon=True).start()
            return True
        return self._beep()

    def _play_cue_bytes(self, data: bytes) -> None:
        try:
            self._play(data)
        except Exception:  # noqa: BLE001 —— 提示语失败不该影响正式回答
            logger.exception("【语音】提示语播放失败")

    @staticmethod
    def _beep() -> bool:
        if not _WIN:
            return False
        try:
            winsound.PlaySound("SystemAsterisk", winsound.SND_ALIAS | winsound.SND_ASYNC)
            return True
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------
    # 正式播报
    # ------------------------------------------------------------------

    def speak(self, text: str) -> bool:
        """一次性合成整段再播（兜底路径，正常走 speak_stream）。"""
        speech = clean_for_speech(text)
        if not speech:
            logger.info("【语音】回答洗完是空文本，跳过播报")
            return False
        audio = self.client.synthesize(speech)
        if not audio:
            logger.warning("【语音】TTS 返回空音频，跳过播报")
            return False
        logger.info("【语音】开始播报 %d 字（音频 %d 字节）", len(speech), len(audio))
        return self._play(audio)

    def speak_stream(
        self,
        sentences: queue.Queue,
        stop: threading.Event | None = None,
        on_first_play=None,
    ) -> bool:
        """边合成边播。`sentences` 里是句子字符串，收到 None 表示结束。

        合成跑在独立线程、播放跑在调用线程：第 N 句在播的时候，第 N+1 句
        已经在合成 —— 首句延迟只等于「首句合成」，不是「整段合成」。
        队列里最多积压 3 句，避免 Agent 写得太快堆一堆音频。

        :param on_first_play: 第一句**真正开始播放**时回调一次。
            用于打「用户听到声音」的耗时点 —— 模型吐 token 的时间不等于
            用户听到的时间，中间还隔着成句与云端合成。
        """
        audio_q: queue.Queue = queue.Queue(maxsize=3)
        done = object()
        producer_done = threading.Event()

        def produce() -> None:
            try:
                for sentence in iter(sentences.get, None):
                    if stop is not None and stop.is_set():
                        break
                    speech = clean_for_speech(sentence, limit=MAX_SENTENCE_CHARS)
                    if not speech:
                        continue
                    try:
                        audio = self.client.synthesize(speech)
                    except Exception:  # noqa: BLE001 —— 单句失败不掐断整段
                        logger.exception("【语音】单句合成失败，跳过")
                        continue
                    if not audio:
                        continue
                    try:
                        audio_q.put(audio, timeout=3.0)
                    except queue.Full:
                        logger.warning("【语音】播放端长时间不取音频，放弃后续句子")
                        break
            finally:
                producer_done.set()
                try:
                    audio_q.put_nowait(done)
                except queue.Full:
                    pass

        threading.Thread(target=produce, name="voice-tts", daemon=True).start()

        played = False
        while True:
            try:
                item = audio_q.get(timeout=0.3)
            except queue.Empty:
                if producer_done.is_set():
                    break
                continue
            if item is done:
                break
            if stop is not None and stop.is_set():
                break
            if self._play(item):
                if not played and on_first_play is not None:
                    try:
                        on_first_play()
                    except Exception:  # noqa: BLE001 —— 埋点失败不能掐断播报
                        logger.exception("【语音】首句播报回调异常")
                played = True
        return played

    # ------------------------------------------------------------------
    # 底层
    # ------------------------------------------------------------------

    def _play(self, data: bytes) -> bool:
        if not _WIN:
            logger.warning("非 Windows 平台跳过语音播报")
            return False
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True)
            self._seq += 1
            alias = f"ragvoice{self._seq}"
            path = self._dir / f"{alias}.mp3"
            path.write_bytes(data)
            try:
                err, _ = self._mci(f'open "{path}" type mpegvideo alias {alias}')
                if err != 0:
                    logger.error("MCI 打开音频失败：%s", err)
                    return False
                try:
                    err, _ = self._mci(f"play {alias} wait")
                    if err != 0:
                        logger.error("MCI 播放失败：%s", err)
                        return False
                finally:
                    self._mci(f"close {alias}")
            finally:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        return True

    @staticmethod
    def _mci(command: str) -> tuple[int, str]:
        buf = ctypes.create_unicode_buffer(256)
        err = winmm.mciSendStringW(command, buf, 255, None)
        return int(err), buf.value.strip()


def iter_sentences(items: Iterable[str], min_chars: int = 12) -> list[str]:
    """把一批文本片段展开成句子（测试与离线处理用）。"""
    buffer = SentenceBuffer(min_chars=min_chars)
    out: list[str] = []
    for item in items:
        out.extend(buffer.feed(item))
    out.extend(buffer.flush())
    return out
