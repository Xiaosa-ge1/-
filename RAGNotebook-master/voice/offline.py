"""断网时的音频留存与重传（批次 3 剩余）。

网络抖动或云端 ASR 超时时，一段已经说完的话不能就这么丢掉 —— 用户不会知道
「刚才那句没发出去」，只会觉得助手没反应。这里把 WAV 落到本机临时目录，
等网络恢复、且会话仍在聆听态时按顺序重传。

边界（刻意收窄，避免变成一个偷偷录音的模块）：
- **只存会话中的提问**，不存待唤醒时的环境人声（重放几秒前的唤醒词没意义，
  还会在用户不知情时突然唤醒）；
- 只在**网络类错误**时留存，401/业务错误不留（重传也还是失败）；
- 最多 20 条、最长 10 分钟、每条最多重试 3 次，超期或超次直接删除；
- 重传成功立即删除；文件都在系统临时目录，不进项目目录、不进日志。
"""
from __future__ import annotations

import logging
import tempfile
import time
import uuid
from pathlib import Path

logger = logging.getLogger("launcher.voice")

MAX_ATTEMPTS = 3


class PendingAudio:
    """一个很小的待重传队列（文件即队列，进程重启后仍在）。"""

    def __init__(
        self,
        root: Path | None = None,
        max_items: int = 20,
        max_age_s: float = 600.0,
    ) -> None:
        self.root = root or (Path(tempfile.gettempdir()) / "ragnotebook-voice" / "pending")
        self.max_items = max_items
        self.max_age_s = max_age_s
        self._attempts: dict[str, int] = {}

    def save(self, wav: bytes) -> Path | None:
        if not wav:
            return None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self.prune()
            items = self.items()
            while len(items) >= self.max_items:
                # 队列满时丢最旧的：宁可少一条，也不让临时目录无限长大
                self.drop(items[0])
                items = self.items()
            path = self.root / f"{time.time_ns()}-{uuid.uuid4().hex[:6]}.wav"
            path.write_bytes(wav)
            logger.info("【语音】提问音频已留存待重传（%d 字节）", len(wav))
            return path
        except OSError as exc:
            logger.warning("【语音】留存音频失败：%s", exc)
            return None

    def items(self) -> list[Path]:
        try:
            return sorted(
                (p for p in self.root.glob("*.wav") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
            )
        except OSError:
            return []

    def expired(self, path: Path) -> bool:
        try:
            return (time.time() - path.stat().st_mtime) > self.max_age_s
        except OSError:
            return True

    def fail(self, path: Path) -> None:
        """记一次失败；超过上限就删掉，避免永远重试同一条。"""
        key = path.name
        self._attempts[key] = self._attempts.get(key, 0) + 1
        if self._attempts[key] >= MAX_ATTEMPTS:
            logger.warning("【语音】同一段音频重传 %d 次仍失败，丢弃", MAX_ATTEMPTS)
            self.drop(path)

    def drop(self, path: Path) -> None:
        self._attempts.pop(path.name, None)
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def prune(self) -> int:
        """清掉过期文件，返回删除数量。"""
        removed = 0
        for path in self.items():
            if self.expired(path):
                self.drop(path)
                removed += 1
        return removed
