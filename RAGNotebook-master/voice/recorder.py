"""语音链路的本地记录（优化阶段专用）。

用户的要求是「只要用这个语音助手产生的数据，全部留在本地」。所以这里落三份：

    backend/logs/voice/<YYYY-MM-DD>/
        metrics.jsonl          每轮一行，只有时间与标志位
        turns/<id>.json        提问、命中意图、应答文案、回答
        audio/<id>.wav         用户那一段话

三条边界（都是刻意的）：

1. **只记「成为提问」的那一段**。唤醒前的环境人声不记 —— 那不是用户在用
   语音助手，是别人的对话，和 `mask_for_log` 的隐私边界一致。
2. **metrics 不含文本**。想快速看「慢在哪一段」不用读对话内容；要复盘的
   时候再去 turns/*.json。
3. **全部在本机**，不上传、不进数据库。`VOICE_RECORD=off` 一键关掉，
   `metrics` 只留数字不留音频和文本。

保留策略：默认 7 天、总量 1GB，启动时清一次最旧的。
"""
from __future__ import annotations

import json
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

from voice.config import ROOT

DEFAULT_ROOT = ROOT / "backend" / "logs" / "voice"
DEFAULT_DAYS = 7
DEFAULT_MAX_BYTES = 1024 ** 3
VALID_MODES = ("all", "metrics", "off")


@dataclass
class Turn:
    """一轮语音问答的原始记录。时间统一用毫秒（None = 没走到那一步）。"""

    id: str
    started_at: str
    ts: float
    wake: bool = False
    speech_ms: int | None = None
    asr_ms: int | None = None
    ack_ms: int | None = None
    first_text_ms: int | None = None
    first_play_ms: int | None = None
    total_ms: int | None = None
    intent: str = ""
    ack_text: str = ""
    query: str = ""
    answer: str = ""
    answer_chars: int = 0
    cancelled: bool = False
    interrupted: bool = False
    error: str = ""
    extra: dict = field(default_factory=dict)

    def metrics_row(self) -> dict:
        """给 metrics.jsonl 的行：**不含任何文本**。"""
        return {
            "id": self.id,
            "ts": self.ts,
            "started_at": self.started_at,
            "wake": self.wake,
            "speech_ms": self.speech_ms,
            "asr_ms": self.asr_ms,
            "ack_ms": self.ack_ms,
            "first_text_ms": self.first_text_ms,
            "first_play_ms": self.first_play_ms,
            "total_ms": self.total_ms,
            "intent": self.intent,
            "answer_chars": self.answer_chars,
            "cancelled": self.cancelled,
            "interrupted": self.interrupted,
            "error": self.error,
        }


class VoiceRecorder:
    """写盘器。`mode='off'` 时所有方法都是空操作。"""

    def __init__(
        self,
        root: Path | str = DEFAULT_ROOT,
        mode: str = "all",
        days: int = DEFAULT_DAYS,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        self.root = Path(root)
        self.mode = mode if mode in VALID_MODES else "all"
        self.days = max(1, int(days))
        self.max_bytes = max(64 * 1024 * 1024, int(max_bytes))

    @classmethod
    def from_config(cls, config) -> VoiceRecorder:
        return cls(
            mode=getattr(config, "record_mode", "all"),
            days=getattr(config, "record_days", DEFAULT_DAYS),
            max_bytes=int(getattr(config, "record_max_mb", 1024)) * 1024 * 1024,
        )

    @property
    def enabled(self) -> bool:
        return self.mode != "off"

    # ------------------------------------------------------------------
    # 一轮
    # ------------------------------------------------------------------

    def begin(
        self,
        *,
        query: str = "",
        wav: bytes | None = None,
        speech_ms: int | None = None,
        asr_ms: int | None = None,
        wake: bool = False,
    ) -> Turn | None:
        if not self.enabled:
            return None
        now = time.time()
        turn = Turn(
            id=f"{datetime.fromtimestamp(now):%H%M%S}-{uuid.uuid4().hex[:6]}",
            started_at=datetime.fromtimestamp(now).isoformat(timespec="seconds"),
            ts=now,
            wake=wake,
            speech_ms=speech_ms,
            asr_ms=asr_ms,
            query=query,
        )
        if self.mode == "all" and wav:
            try:
                path = self._day_dir(now) / "audio" / f"{turn.id}.wav"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(wav)
            except OSError:
                # 磁盘满 / 权限问题：音频留不下就留不下，指标还要继续记
                pass
        return turn

    def finish(
        self,
        turn: Turn | None,
        *,
        answer: str = "",
        cancelled: bool = False,
        interrupted: bool = False,
        error: str = "",
        total_ms: int | None = None,
    ) -> None:
        if turn is None or not self.enabled:
            return
        turn.answer = answer
        turn.answer_chars = len(answer)
        turn.cancelled = cancelled
        turn.interrupted = interrupted
        turn.error = error
        turn.total_ms = total_ms
        day = self._day_dir(turn.ts)
        try:
            day.mkdir(parents=True, exist_ok=True)
            with (day / "metrics.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(turn.metrics_row(), ensure_ascii=False) + "\n")
            if self.mode == "all":
                turns = day / "turns"
                turns.mkdir(parents=True, exist_ok=True)
                (turns / f"{turn.id}.json").write_text(
                    json.dumps(asdict(turn), ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
        except OSError:
            # 记录失败绝不能反过来打断语音链路
            pass

    # ------------------------------------------------------------------
    # 清理
    # ------------------------------------------------------------------

    def prune(self) -> None:
        """启动时清一次：先按天数删，再按总量从最旧删起。"""
        if not self.root.is_dir():
            return
        days = sorted(
            (item for item in self.root.iterdir() if item.is_dir() and _is_day(item.name)),
            key=lambda item: item.name,
        )
        cutoff = date.today().toordinal() - self.days
        for folder in days:
            if date.fromisoformat(folder.name).toordinal() <= cutoff:
                shutil.rmtree(folder, ignore_errors=True)
        days = [item for item in days if item.exists()]

        total = sum(_dir_size(folder) for folder in days)
        for folder in days:  # 从最旧开始删
            if total <= self.max_bytes:
                break
            total -= _dir_size(folder)
            shutil.rmtree(folder, ignore_errors=True)

    def _day_dir(self, ts: float) -> Path:
        return self.root / date.fromtimestamp(ts).isoformat()


def _is_day(name: str) -> bool:
    try:
        date.fromisoformat(name)
        return True
    except ValueError:
        return False


def _dir_size(folder: Path) -> int:
    return sum(item.stat().st_size for item in folder.rglob("*") if item.is_file())
