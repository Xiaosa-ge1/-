"""原生侧到后端的直连客户端。

/path 走本机 FastAPI（ASR / Agent，带 JWT）；TTS 直连硅基流动（后端目前没有
语音合成端点，方案见 voice-assistant-plan.md）。两者都不经过 WebView2。

token 由前端通过 pywebview js_api 推过来，没登录时一律不发请求 —— 免得
一句环境人声就打出一串 401。

🔴 2026-11-09：连接复用。待唤醒时每段人声都要打一次 ASR，之前每次
`httpx.Client(...)` 都新建连接（TLS 握手 0.2~0.5s），唤醒延迟和云端连接数
都被白白放大。现在按用途各留一个长连接客户端，`close()` 统一收尾。
"""
from __future__ import annotations

import json
import threading
from collections.abc import Iterator

import httpx

from voice.config import VoiceConfig


class AuthError(RuntimeError):
    """本地后端返回 401/403 —— token 过期或被清空，需要重新登录。"""


class NetworkError(RuntimeError):
    """网络不可达或超时 —— 可以稍后重传，不是业务失败。"""


class BackendClient:
    def __init__(self, local_base: str, config: VoiceConfig) -> None:
        self.local_base = local_base.rstrip("/")
        self.config = config
        self._token = ""
        self._lock = threading.Lock()
        self._clients: dict[str, httpx.Client] = {}
        self._clients_lock = threading.Lock()

    # ------------------------------------------------------------------
    # 连接与鉴权
    # ------------------------------------------------------------------

    def _client(self, kind: str) -> httpx.Client:
        """按用途复用连接池：wake / local / tts 各一个。"""
        with self._clients_lock:
            client = self._clients.get(kind)
            if client is None:
                client = httpx.Client(limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=30.0))
                self._clients[kind] = client
            return client

    def close(self) -> None:
        with self._clients_lock:
            clients = list(self._clients.values())
            self._clients.clear()
        for client in clients:
            try:
                client.close()
            except Exception:  # noqa: BLE001 —— 关闭失败不影响退出
                pass

    def set_token(self, token: str) -> None:
        with self._lock:
            self._token = (token or "").strip()

    @property
    def has_token(self) -> bool:
        with self._lock:
            return bool(self._token)

    def _auth_headers(self) -> dict[str, str]:
        with self._lock:
            token = self._token
        return {"Authorization": f"Bearer {token}"} if token else {}

    @staticmethod
    def _raise_for_auth(response: httpx.Response) -> None:
        if response.status_code in (401, 403):
            raise AuthError("登录状态已失效，请重新登录")

    # ------------------------------------------------------------------
    # ASR
    # ------------------------------------------------------------------

    def transcribe(self, wav_bytes: bytes) -> str:
        """会话中的提问 → 文本。走本地后端 /note/asr/transcribe（GSR + JWT）。"""
        if not self.has_token:
            return ""
        client = self._client("local")
        try:
            response = client.post(
                f"{self.local_base}/note/asr/transcribe",
                headers=self._auth_headers(),
                files={"file": ("voice.wav", wav_bytes, "audio/wav")},
                timeout=self.config.asr_timeout,
            )
        except httpx.TransportError as exc:
            raise NetworkError(f"ASR 网络不可用：{exc}") from exc
        self._raise_for_auth(response)
        response.raise_for_status()
        body = response.json()
        data = body.get("data") or {}
        text = (data.get("text") or body.get("text") or "").strip()
        if not text and body.get("message") not in (None, "", "success"):
            # 后端业务失败是 200 + message，别把它混同于「没听清」
            raise RuntimeError(f"ASR 业务失败：{body.get('message')}")
        return text

    def transcribe_wake(self, wav_bytes: bytes) -> str:
        """待唤醒短片段 → 文本。直连硅基流动的 SenseVoiceSmall，不需要 JWT。

        为什么不复用上面的本地端点：本地端点固定用 GSR，而 GSR 会把重复的
        「小薇小薇」合并成「小薇」（生成式 ASR 的固有行为）。唤醒检测要的是
        「逐字、保留重复」，只有换模型能解决，跟走不走后端无关。
        直连也省一跳：待唤醒时的环境人声本来就只用于判唤醒词，不落库、不进笔记。

        ⚠️ 隐私边界不变：只有 VAD 判定「确实有人说话」的短段才会上传，静音不传。
        """
        if not self.config.api_key:
            raise RuntimeError("唤醒检测缺少密钥：请配置 ASR_API_KEY（或复用 JUDGE_API_KEY）")
        client = self._client("wake")
        response = client.post(
            f"{self.config.api_base}/audio/transcriptions",
            headers={"Authorization": f"Bearer {self.config.api_key}"},
            files={"file": ("wake.wav", wav_bytes, "audio/wav")},
            data={"model": self.config.wake_asr_model},
            timeout=self.config.asr_timeout,
        )
        response.raise_for_status()
        body = response.json()
        return (body.get("text") or "").strip()

    # ------------------------------------------------------------------
    # Agent
    # ------------------------------------------------------------------

    def agent_stream(self, query: str, session_id: str, stop: threading.Event | None = None) -> Iterator[dict]:
        """Agent SSE，逐帧 yield 已解析的 JSON 事件。"""
        if not self.has_token:
            return
        payload = {"query": query, "session_id": session_id, "voice": True}
        client = self._client("local")
        with client.stream(
            "POST",
            f"{self.local_base}/chat/agent/query/stream",
            json=payload,
            headers=self._auth_headers(),
            timeout=self.config.agent_timeout,
        ) as response:
            self._raise_for_auth(response)
            response.raise_for_status()
            for line in response.iter_lines():
                if stop is not None and stop.is_set():
                    return
                if not line or not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw in ("[DONE]", ""):
                    break
                try:
                    yield json.loads(raw)
                except json.JSONDecodeError:
                    continue

    def collect_answer(
        self,
        query: str,
        session_id: str,
        on_progress=None,
        stop: threading.Event | None = None,
        on_text=None,
    ) -> str:
        """跑完一轮 Agent SSE，把增量 response 拼成完整回答。

        后端 `get_agent_stream_response` 的 `type=response` 是 LangChain 的
        **逐块增量**（首帧 content 为空串），thinking / tool_call / sources /
        suggestion 都要忽略，遇到 done 或 error 收尾。

        `on_progress(kind, detail)` 用于把阶段事件透给调用方做耗时观测。
        注意后端**没有** `thinking` 类型事件（只有 tool_call / response /
        error / done），所以 kind 实际只会有 `tool_call` 与 `first_token`。

        `on_text(delta)` 把回答增量交给调用方做分句流式播报；`stop` 用于中止。
        """
        parts: list[str] = []
        error = ""
        first_token = False
        for event in self.agent_stream(query, session_id, stop=stop):
            if stop is not None and stop.is_set():
                break
            kind = event.get("type")
            if kind == "response":
                content = event.get("content") or ""
                if content and not first_token:
                    first_token = True
                    self._notify(on_progress, "first_token", "")
                if content:
                    parts.append(content)
                    if on_text is not None:
                        self._notify(on_text, content, "")
            elif kind == "tool_call":
                self._notify(on_progress, kind, event.get("tool_name") or event.get("stage") or "")
            elif kind == "error":
                error = event.get("content") or "Agent 返回错误"
            elif kind == "done":
                break
        answer = "".join(parts).strip()
        if not answer and error:
            raise RuntimeError(error)
        return answer

    @staticmethod
    def _notify(callback, kind: str, detail: str) -> None:
        if callback is None:
            return
        try:
            callback(kind, detail)
        except Exception:  # noqa: BLE001 —— 观测回调出问题不能打断回答收集
            pass

    # ------------------------------------------------------------------
    # TTS
    # ------------------------------------------------------------------

    def synthesize(self, text: str) -> bytes:
        """文字 → mp3 字节。音色格式必须是「模型名:音色名」。"""
        if not self.config.api_key:
            raise RuntimeError("TTS 缺少密钥：请配置 ASR_API_KEY（或复用 JUDGE_API_KEY）")
        payload = {
            "model": self.config.tts_model,
            "input": text,
            "voice": self.config.tts_voice,
            "response_format": "mp3",
            "speed": self.config.tts_speed,
        }
        client = self._client("tts")
        response = client.post(
            f"{self.config.api_base}/audio/speech",
            headers={"Authorization": f"Bearer {self.config.api_key}"},
            json=payload,
            timeout=self.config.tts_timeout,
        )
        response.raise_for_status()
        return response.content
