"""语音播报 —— Windows 原生 MCI 播 mp3，零新增依赖。

为什么不用前端 `<audio>`：窗口最小化时 WebView2 页面会被节流，靠 JS 播报会
卡住或断续，和「请求链路搬到原生侧」是同一个理由。
为什么不用 winsound：它只认 WAV，而 TTS 返回的 WAV 头是流式长度（nframes 异常）；
mp3 更干净。WinMM 的 `mciSendStringW` 是系统自带 DLL，不需要装任何包。

`play <alias> wait` 会**同步阻塞到播完**，调用方据此判断何时恢复采集 ——
这正是「播报期间静音采集」能成立的前提。
"""
from __future__ import annotations

import ctypes
import logging
import re
import sys
import tempfile
import threading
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
MAX_SPEECH_CHARS = 400


def clean_for_speech(text: str, limit: int = MAX_SPEECH_CHARS) -> str:
    """把 Agent 的 Markdown 回答洗成适合朗读的纯文本。

    引用编号 `[1]`、加粗星号、标题 `#`、表格竖线、链接地址念出来全是噪音。
    超长回答做截断并加省略提示 —— 语音不适合念一整篇报告。
    """
    if not text:
        return ""
    speech = _MD_LINK.sub(r"\1", text)
    speech = _CITATION.sub("", speech)
    speech = _BULLET.sub("", speech)
    speech = _MARKUP.sub("", speech)
    speech = _SPACE.sub(" ", speech).strip()
    if len(speech) > limit:
        speech = speech[:limit].rstrip() + "，后面还有内容，就不念了。"
    return speech


class TTSSpeaker:
    """合成 + 同步播放。一次只播一句（加锁），避免两轮回答叠在一起。"""

    def __init__(self, client, work_dir: Path | None = None) -> None:
        self.client = client
        self._lock = threading.Lock()
        self._dir = work_dir or (Path(tempfile.gettempdir()) / "ragnotebook-voice")
        self._seq = 0
        self._cue: bytes | None = None
        self._cue_ready = threading.Event()

    def prepare_cue(self, text: str = "我在查，请稍等。") -> None:
        """启动时后台调一次：把提示语音缓存下来，之后每次播出都是零网络。

        失败不抛 —— 缓存没好时 `play_cue_async()` 会降级到系统提示音，
        绝不能为了让用户早点出声而拖慢启动。
        """
        try:
            self._cue = self.client.synthesize(text)
            logger.info("【语音】提示语已缓存 %d 字节", len(self._cue or b""))
        except Exception as exc:  # noqa: BLE001
            logger.warning("【语音】提示语预生成失败，降级系统提示音：%s", exc)
        finally:
            self._cue_ready.set()

    def play_cue_async(self) -> bool:
        """收到指令后立刻出声：**不阻塞**调用方，Agent 请求要紧接着发出。

        用独立线程播缓存语音；`_play` 里的锁保证它和正式播报不会叠在一起。
        缓存还没准备好（刚启动就唤醒）就退到本地系统提示音，同样是零网络、零等待。
        """
        if self._cue_ready.is_set() and self._cue:
            threading.Thread(target=self._play_cue_bytes, args=(self._cue,), name="voice-cue", daemon=True).start()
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

    def speak(self, text: str) -> bool:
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
