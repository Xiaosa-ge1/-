"""说完指令后的即时应答。

不是「嗯」「好的」这类语气词 —— 用户明确不要那些。这里播的是**对题的确认**：
「帮我找笔记」→「好的，正在找笔记」。三条硬约束：

1. **零成本**：本地关键词匹配意图，不调模型；音频启动时预合成一次、落磁盘缓存，
   之后每轮都是零网络。关掉：`VOICE_ACK_ENABLED=0`。
2. **不占语义通道**：只是确认「收到了」，真正的回答随后就到，不重复回答内容。
3. **短**：控制在 1.2 秒内，否则会把首句回答往后推。

匹配顺序是有意的：「帮我找一下关于计划的笔记」必须判成找笔记，不能被「计划」
抢走；「记一下明天要做的事」必须判成记录，不能被「明天」抢走。所以规则从
具体到宽泛排列，命中即返回。
"""
from __future__ import annotations

import re

_NON_WORD = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]")

#: 唤醒/二次唤醒的应答。用户原话：「二次唤醒的话就说一句在」。
PRESENCE_KEY = "presence"
PRESENCE_TEXT = "在"

#: 意图 → 播报文案。改字只改这里，音频缓存按文本哈希索引，改完自动重新合成。
ACK_TEXTS: dict[str, str] = {
    "search_note": "好的，正在找笔记",
    "fragment": "好的，记个想法",
    "create_note": "好的，我来记",
    "plan": "好的，我看下计划",
    "review": "好的，打开复习",
    "today": "好的，看下今天",
    "knowledge": "好的，查下资料",
    "generic": "好的，我看看",
    PRESENCE_KEY: PRESENCE_TEXT,
}

#: 找笔记：明确的短语，或「笔记」+ 找/搜/查/翻。放在最前面，优先级最高。
_NOTE_PHRASES = (
    "找笔记", "搜笔记", "查笔记", "找一下笔记", "搜一下笔记", "找找笔记",
    "翻一下笔记", "笔记里找", "有哪些笔记", "找一篇笔记",
)
_NOTE_VERBS = ("找", "搜", "查", "翻")

_FRAGMENT_WORDS = ("碎片", "想法", "念头", "灵感")
_CREATE_NOTE_WORDS = (
    "记一下", "记下来", "记录一下", "帮我记", "记个笔记", "存成笔记",
    "写成笔记", "新建笔记", "存一下",
)
_PLAN_WORDS = ("计划", "日程", "安排", "待办", "任务")
_REVIEW_WORDS = ("复习", "回顾", "背诵", "背一下", "背单词", "刷题")
_TODAY_WORDS = ("今天", "今日", "总结", "小结", "足迹", "日报")
_KNOWLEDGE_WORDS = ("知识库", "文档", "资料", "上传")


def normalize(text: str) -> str:
    """去掉标点与空格，只留汉字和字母数字。"""
    return _NON_WORD.sub("", text or "")


def match_intent(text: str) -> str:
    """一句话 → 意图。纯函数，不联网、不碰任何 I/O。

    匹配不到返回 `generic`（「好的，我看看」），不会没有应答。
    """
    normalized = normalize(text)
    if not normalized:
        return "generic"

    if any(phrase in normalized for phrase in _NOTE_PHRASES):
        return "search_note"
    if "笔记" in normalized and any(verb in normalized for verb in _NOTE_VERBS):
        return "search_note"

    if any(word in normalized for word in _FRAGMENT_WORDS):
        return "fragment"
    if any(word in normalized for word in _CREATE_NOTE_WORDS):
        return "create_note"

    if any(word in normalized for word in _PLAN_WORDS):
        return "plan"
    if any(word in normalized for word in _REVIEW_WORDS):
        return "review"
    if any(word in normalized for word in _TODAY_WORDS):
        return "today"
    if any(word in normalized for word in _KNOWLEDGE_WORDS):
        return "knowledge"
    return "generic"


def ack_text(intent: str) -> str:
    """取意图对应的文案；未知意图回落通用句。"""
    return ACK_TEXTS.get(intent, ACK_TEXTS["generic"])
