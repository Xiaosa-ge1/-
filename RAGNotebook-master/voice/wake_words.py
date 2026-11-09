"""唤醒词与结束词的纯文本判定。

ASR 会把「小薇，小薇」写成带标点或空格的形式，也常把「薇」写成同音的
「微 / 威 / 维」。所以先归一化（只留中日韩汉字与字母数字），再做匹配。
这里刻意不放任何 I/O，方便离线单测把边界一条条钉死。
"""
from __future__ import annotations

import re

_NON_WORD = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]")

# 同一个音节的同音错字。{2} 表示连续喊两遍，正好是「小薇小薇」。
_WAKE = r"(?:小薇|小微|晓薇|小威|小维|小苇|小伟)"
_WAKE_RE = re.compile(_WAKE + r"{2}")

_END_WORDS = (
    "结束对话", "结束会话", "结束吧", "结束了", "结束",
    "退出对话", "退出", "退下吧", "退下", "不用了", "先这样",
    "拜拜", "再见", "停止聆听", "关闭语音",
)


def normalize(text: str) -> str:
    """去掉标点、空格、语气符号，只留汉字与字母数字。"""
    return _NON_WORD.sub("", text or "")


def is_wake_word(text: str) -> bool:
    return bool(_WAKE_RE.search(normalize(text)))


def strip_wake_word(text: str) -> str:
    """去掉命中的唤醒词，剩下的作为唤醒后的第一轮提问（可能为空）。

    「小薇小薇，帮我查下今天的计划」→「帮我查下今天的计划」，
    这样用户喊完紧接着说的第一句话不会丢；批次 2 会用到。
    """
    return _WAKE_RE.sub("", normalize(text), count=1)


def is_end_command(text: str) -> bool:
    """只在「独立成句」或「句首」命中。

    「这个项目的结束时间是什么」整句很长，直接判 False，否则一问这句
    会话就被关掉了 —— 子串匹配的经典事故。
    """
    normalized = normalize(text)
    if not normalized or len(normalized) > 8:
        return False
    return any(normalized == word or normalized.startswith(word) for word in _END_WORDS)
