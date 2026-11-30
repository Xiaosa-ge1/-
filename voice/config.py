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
        # 🔴 2026-11-16 真机反馈改定：会话态原来 300ms 就断句，用户说到一半停一下
        # 就被切成两句（第一句半截被送去回答，后半句成了新问题）。中文正常换气
        # 停顿在 400~800ms，300 必然误判。现在给 1000ms：代价是每轮多等 0.7s，
        # 相对于 ASR + Agent 的几秒可以忽略，而「话说完整」比「早 0.7s」重要得多。
        self.silence_ms_listening = int(pick("VOICE_SILENCE_MS_LISTENING", "1000"))
        self.max_segment_ms = int(pick("VOICE_MAX_SEGMENT_MS", "30000"))

        # 🔴 自适应门限（2026-11-09）：固定 300 对远场太严、对风扇太松。
        # 有效门限 = 底噪 EMA × ratio + 40，再夹在 [floor_min, floor_max]。
        self.rms_adaptive = pick("VOICE_RMS_ADAPTIVE", "1").lower() not in ("0", "false", "no", "off")
        self.rms_noise_ratio = float(pick("VOICE_RMS_RATIO", "3.0"))
        self.rms_floor_min = int(pick("VOICE_RMS_FLOOR_MIN", "120"))
        self.rms_floor_max = int(pick("VOICE_RMS_FLOOR_MAX", "900"))

        # 🔴 跨段累计窗口（2026-11-09）：真人喊「小薇……小薇」中间停 400ms
        # 就会被 VAD 切成两段，单段各只有一个「小薇」，严格匹配必然漏。
        # 窗口内把相邻段的转写拼起来再判一次。
        # 默认 8s：真机日志里用户两次尝试间隔 5~6 秒，4s 窗口一次都没生效。
        self.wake_window = float(pick("VOICE_WAKE_WINDOW", "8.0"))

        # 🔴 单遍唤醒（2026-11-09 真机实测倒逼）：只喊一遍、或第二遍被 VAD
        # 切走时，严格两遍永远等不到。只在「整句就是小薇[语气词]」时生效，
        # 「小薇是谁」不会误唤醒。VOICE_ALLOW_SINGLE_WAKE=0 可关。
        self.allow_single_wake = pick("VOICE_ALLOW_SINGLE_WAKE", "1").lower() not in (
            "0", "false", "no", "off",
        )

        # 播报语速与分句流式合成
        self.tts_speed = float(pick("TTS_SPEED", "1.0"))
        self.tts_sentence_min = int(pick("VOICE_TTS_SENTENCE_MIN", "8"))

        self.asr_timeout = float(pick("ASR_TIMEOUT", "20"))
        self.tts_timeout = float(pick("TTS_TIMEOUT", "30"))
        self.agent_timeout = float(pick("AGENT_STREAM_TIMEOUT", "120"))

        # 🔴 2026-11-25 改定：语气词机制整体下线，换成**按意图的应答**。
        # 原来只有一个「嗯/好」的延迟门控，11-09 因为用户不要语气词而默认关闭，
        # 结果每轮指令后有 5~10 秒完全静音。现在的应答是「好的，正在找笔记」
        # 这类对题的确认：本地关键词判意图（voice/ack.py），音频启动时预合成并
        # 落盘，每轮零模型、零网络。VOICE_ACK_ENABLED=0 可关。
        self.ack_enabled = pick("VOICE_ACK_ENABLED", "1").lower() not in (
            "0", "false", "no", "off",
        )

        # 🔴 唤醒反馈音（2026-11-16）：一声 240ms 的双音，本地合成、异步播放。
        # 2026-11-25 起主路径改成说「在」（预合成短语），这里降级为
        # 「短语没就绪」（首次启动 / 断网 / TTS 挂了）时的兜底。
        self.wake_cue = pick("VOICE_WAKE_CUE", "1").lower() not in ("0", "false", "no", "off")

        # 断网留存与重传（批次 3）：只在网络类错误时把音频留在本机临时目录，
        # 恢复后按顺序补传。VOICE_OFFLINE_RETRY=0 可关。
        self.offline_enabled = pick("VOICE_OFFLINE_RETRY", "1").lower() not in (
            "0", "false", "no", "off",
        )
        self.retry_interval = float(pick("VOICE_RETRY_INTERVAL", "20"))

        # 唤醒后多久没说话自动退回待唤醒（秒，0 = 关闭）。
        #
        # 🔴 2026-11-25 改定（推翻 2026-11-09 的「只有显式说结束才退」）：
        # 真机用下来「每次都得专门喊一句结束」太重 —— 人走开去干别的事，
        # 回来还得先收拾残局。改成静默超时：默认 30 秒，**不播任何提示音**，
        # 直接退回待唤醒。
        #
        # 上下文**不保留**：空闲退出、说结束词都会关闭本次会话，
        # 下次喊「小薇小薇」是全新对话（2026-11-25 确认保持原行为）。
        # 关闭或改时长：VOICE_IDLE_TIMEOUT=0 / VOICE_IDLE_TIMEOUT=45。
        self.idle_timeout = float(pick("VOICE_IDLE_TIMEOUT", "30"))

        # 思考阶段语音打断（2026-11-25）：回答还没出来时，用户说「停 / 别说了」
        # 直接取消这一轮。**播报中**的打断（有回声）这一版不做 —— 麦克风在
        # 第一句要开口时就关掉了。
        # 注意：思考阶段麦克风是开的，非打断词一律丢弃，不排队成新问题。
        # 关掉：VOICE_BARGE_IN=0。
        self.barge_in = pick("VOICE_BARGE_IN", "1").lower() not in (
            "0", "false", "no", "off",
        )

        # 本地记录（2026-11-25）：优化阶段把整条语音链路的数据留在本机。
        #   all     = 指标 + 转写 + 提问音频（默认）
        #   metrics = 只留时间指标，不留文本和音频
        #   off     = 全关
        # 目录 backend/logs/voice/，已在 .gitignore 里；只记「成为提问」的那一段，
        # 唤醒前的环境人声不记。保留 7 天 / 1GB，启动时清一次。
        self.record_mode = pick("VOICE_RECORD", "all").lower()
        self.record_days = int(pick("VOICE_RECORD_DAYS", "7"))
        self.record_max_mb = int(pick("VOICE_RECORD_MAX_MB", "1024"))
