"""语音助手配置。

只读 `backend/.env`，不引入 dotenv 依赖（启动器已经在读同一个文件了）。
环境变量优先于 .env，方便用 `VOICE_ENABLED=0` 之类临时关掉某个开关。
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / "backend" / ".env"


def read_env() -> dict[str, str]:
    values: dict[str, str] = {}
    if not ENV_PATH.is_file():
        return values
    for raw in ENV_PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


class VoiceConfig:
    """所有可调参数集中在这里，避免散落在各模块的魔法数字。"""

    def __init__(self) -> None:
        env = read_env()

        def pick(key: str, default: str = "") -> str:
            return (os.getenv(key) or env.get(key) or default).strip()

        # ASR / TTS 直连硅基流动，与 backend/app/services/asr_service.py 同一套 key
        self.api_base = (pick("ASR_BASE_URL") or "https://api.siliconflow.cn/v1").rstrip("/")
        # ASR_API_KEY 允许留空并复用评测那条，跟后端 ASRService 的 fallback 保持一致
        self.api_key = pick("ASR_API_KEY") or pick("JUDGE_API_KEY")
        self.asr_model = pick("ASR_MODEL", "XingChenAGI/XingChenGSR-V1.0")

        # 🔴 唤醒检测必须单独用一个「不合并重复词」的 ASR（2026-11-09 实测定案，方案 A）。
        # XingChenGSR-V1.0 是生成式识别，会把「小薇小薇」理解成一个「小薇」，
        # 加 prompt 也无效；严格两遍匹配因此必然失效。SenseVoiceSmall 逐字转写，
        # 实测输入「小薇小薇」→「小薇小微。」，两个音节都在，容错正则能命中。
        # 会话里的提问转写仍走本地后端 /note/asr/transcribe（GSR），两者互不干扰。
        self.wake_asr_model = pick("WAKE_ASR_MODEL", "FunAudioLLM/SenseVoiceSmall")

        self.tts_model = pick("TTS_MODEL", "FunAudioLLM/CosyVoice2-0.5B")
        # 🔴 硅基流动要求 voice 写成「模型名:音色名」，只写 claire 会报 20047 Invalid voice
        self.tts_voice = pick("TTS_VOICE") or f"{self.tts_model}:claire"

        self.enabled = pick("VOICE_ENABLED", "1").lower() not in ("0", "false", "no", "off")

        # VAD 参数（批次 0 定死）：静音 400ms 判句末、单轮 30s 上限、
        # 最短 150ms 人声用来滤掉键盘与风扇这类瞬时噪声。
        self.sample_rate = 16000
        self.frame_ms = 30
        self.rms_threshold = int(pick("VOICE_RMS_THRESHOLD", "300"))
        self.min_voice_ms = int(pick("VOICE_MIN_VOICE_MS", "150"))
        self.silence_ms = int(pick("VOICE_SILENCE_MS", "400"))
        self.max_segment_ms = int(pick("VOICE_MAX_SEGMENT_MS", "30000"))

        self.asr_timeout = float(pick("ASR_TIMEOUT", "20"))
        self.tts_timeout = float(pick("TTS_TIMEOUT", "30"))
        self.agent_timeout = float(pick("AGENT_STREAM_TIMEOUT", "120"))

        # 响应体感：收到指令后立刻出声的提示语。启动时后台预生成一次并缓存，
        # 之后播放零网络、不阻塞 Agent 请求。VOICE_CUE_ENABLED=0 可关。
        self.cue_enabled = pick("VOICE_CUE_ENABLED", "1").lower() not in ("0", "false", "no", "off")
        self.cue_text = pick("VOICE_CUE_TEXT", "我在查，请稍等。")
