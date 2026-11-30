"""pywebview JS API —— 前端与原生语音层之间唯一的桥。

前端做三件事：登录后把 JWT 推过来、读一下状态显示、点「停止」中止当前这一轮。
音频、请求、播报都不经过 JS，所以页面被节流也不影响会话。

反向通道（原生 → 页面）不走这里：pywebview 的 js_api 只有 JS 调 Python 一个方向，
回推由 `launcher.attach_voice_window()` 用 `evaluate_js` 投递，页面在
`voiceBridge.ts` 里挂 `window.__ragVoiceEvent` 接住。
"""
from __future__ import annotations

import logging

from voice.wake_listener import LISTENING, THINKING, WakeListener

logger = logging.getLogger("launcher.voice")


class VoiceBridge:
    def __init__(self, listener: WakeListener, session=None) -> None:
        self.listener = listener
        self.session = session

    def set_voice_token(self, token: str) -> dict:
        self.listener.set_token(token or "")
        logger.info("前端已推送语音会话 token：%s", "有效" if token else "空（未登录）")
        return {"ok": True}

    def get_voice_state(self) -> dict:
        state = self.listener.state
        return {
            "state": state,
            "has_token": self.listener.client.has_token,
            "busy": state == THINKING,
            "listening": state == LISTENING,
        }

    def end_voice_session(self) -> dict:
        """给前端一个手动结束会话的口子（和说「结束」等价）。"""
        if self.session is not None:
            self.session.end()
        else:
            self.listener.end_session()
        return {"ok": True, "state": self.listener.state}

    def cancel_voice_turn(self) -> dict:
        """中止当前这一轮：思考中停止请求，在听时等价于结束会话。"""
        cancelled = False
        if self.session is not None:
            cancelled = bool(self.session.cancel())
        return {"ok": True, "cancelled": cancelled, "state": self.listener.state}

    def voice_debug(self, text: str) -> dict:
        """不经过麦克风，直接喂一段文本走唤醒判定。

        注意：命中会走完整会话（Agent + 播报），排障时这就是一条不喊麦的端到端入口。
        """
        hit = self.listener.feed_text(text or "")
        return {"hit": hit, "state": self.listener.state, "session_id": self.session.session_id if self.session else ""}

    def voice_ask(self, text: str) -> dict:
        """不经过麦克风直接提一个问题（排障用）。"""
        if self.session is None:
            return {"ok": False, "error": "会话层未初始化"}
        self.session.ask_text(text or "")
        return {"ok": True, "state": self.listener.state, "session_id": self.session.session_id}
