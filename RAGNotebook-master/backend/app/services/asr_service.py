"""语音转写 —— 转发到托管 ASR。

为什么走托管而不是本地模型
--------------------------
本地跑 whisper 要额外几百 MB 到 1G 模型常驻，与「重排搬去云端把内存从 3.5G
降到 0.94G」的方向相反。当前用硅基流动的 `XingChenAGI/XingChenGSR-V1.0`
（生成式语音识别），一次短语音几秒内返回。

实测（2026-11-06，本机）
------------------------
- 端点：`POST {base}/audio/transcriptions`，multipart，字段 `file` + `model`
- 返回：`{"duration": 1.5, "text": "", "usage": {"type": "duration", "seconds": 2}}`
- 格式：服务端**按内容探测**，不看扩展名（把 wav 内容命名为 .webm 也返回 200）
- 计费：按时长，最小计费单位 2 秒

为什么前端录 WAV 而不是 webm
---------------------------
`MediaRecorder` 默认输出 `webm/opus`，体积小，但服务端是否解码 opus 未验证；
本机又没有 ffmpeg 兜底转码。WAV 是已验证可用的格式，且 16kHz 单声道 60 秒
约 1.9MB，在可接受范围内。等确认 webm 可用后再切，能省一半体积。
"""
from __future__ import annotations

import os

import httpx

from app.core.logger_handler import logger

# 单次上传上限：60 秒 16kHz/16bit 单声道约 1.9MB，留足余量
MAX_AUDIO_BYTES = 10 * 1024 * 1024


class ASRService:
    """托管 ASR 的轻量客户端。无本地状态，不 import 任何音频库。"""

    def __init__(self):
        self.base_url = (
            os.getenv("ASR_BASE_URL", "").strip()
            or os.getenv("JUDGE_BASE_URL", "").strip()
            or "https://api.siliconflow.cn/v1"
        ).rstrip("/")
        self.model = (
            os.getenv("ASR_MODEL", "").strip() or "XingChenAGI/XingChenGSR-V1.0"
        )
        # 没配专用 key 就复用评测那条（同一个硅基流动账号）
        self.api_key = (
            os.getenv("ASR_API_KEY", "").strip()
            or os.getenv("JUDGE_API_KEY", "").strip()
        )
        self.timeout = float(os.getenv("ASR_TIMEOUT", "120"))

    async def transcribe(
        self,
        data: bytes,
        filename: str,
        content_type: str | None,
    ) -> dict:
        """把一段音频转成文字。

        失败直接抛异常，由路由层转成 4xx/5xx —— **绝不返回空串冒充成功**，
        否则前端会把「没听清」当成「你没说话」，用户不知道发生了什么。
        """
        if not self.api_key:
            raise RuntimeError("ASR 缺少密钥：请配置 ASR_API_KEY（或复用 JUDGE_API_KEY）")
        if not data:
            raise ValueError("音频为空")
        if len(data) > MAX_AUDIO_BYTES:
            raise ValueError(f"音频过大：{len(data) / 1024 / 1024:.1f}MB，上限 10MB")

        files = {
            "file": (filename or "audio.wav", data, content_type or "application/octet-stream")
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                f"{self.base_url}/audio/transcriptions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                files=files,
                data={"model": self.model},
            )

        if response.status_code != 200:
            logger.error(f"ASR 返回 {response.status_code}: {response.text[:300]}")
            raise RuntimeError(f"语音识别服务返回 {response.status_code}")

        body = response.json()
        text = (body.get("text") or "").strip()
        logger.info(
            f"【ASR】{len(data) / 1024:.0f}KB → {len(text)} 字，"
            f"duration={body.get('duration')}"
        )
        return {"text": text, "duration": body.get("duration")}


asr_service = ASRService()
