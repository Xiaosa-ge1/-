"""唤醒词与结束词的纯文本判定。

ASR 会把「小薇，小薇」写成带标点或空格的形式，也常把「薇」写成同音的
「微 / 威 / 维」。所以先归一化（只留中日韩汉字与字母数字），再做匹配。
这里刻意不放任何 I/O，方便离线单测把边界一条条钉死。

🔴 2026-11-09 两个改动（都是为了真人喊得中）：

1. **允许两遍之间夹语气字**。真人口语是「小薇啊小薇」「小薇，那个，小薇」，
   旧正则要求两个「小薇」严格相邻，夹一个「啊」就失配。
2. **唤醒词之前的内容一律丢弃**。跨段累计后文本可能是
   「今天天气不错小薇小薇帮我查下计划」，若只做 `sub` 删掉唤醒词，
   前半句会被当成唤醒后的第一轮提问发出去 —— 必须只取唤醒词**之后**的部分。
"""
from __future__ import annotations

import re

_NON_WORD = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]")

# 同一个音节的同音错字。两遍之间允许 0-2 个语气字（ASR 常把停顿写成这些）。
_WAKE_ALT = r"(?:小薇|小微|晓薇|小威|小维|小苇|小伟)"
# 语气/口癖字：ASR 会把停顿、拖音写成这些
_FILLER = r"[啊呀吧呢哦嗯呃诶唉哎喂啦咯哟喔儿]"
_WAKE_RE = re.compile(_WAKE_ALT + _FILLER + r"{0,2}" + _WAKE_ALT)
# 单个音节 + 句尾语气，且**整句就是它** —— 真人经常只喊一遍，或第二遍被 VAD/ASR 吃掉。
# 必须是整句匹配：「小薇是谁」不算（否则用户问一句就被唤醒）。
_WAKE_ONE_RE = re.compile(r"^" + _WAKE_ALT + _FILLER + r"*$")
_WAKE_ONE_SEARCH = re.compile(_WAKE_ALT)
# 语气/口癖字集合（去重后用于「残余吞噬」与「无效提问」判定）
_FILLER_CHARS = set("啊呀吧呢哦嗯呃诶唉哎喂啦咯哟喔儿")
# 整句只有这些声音 => 不是提问（咳嗽、应答、环境噪声被转写成字）
_NOISE_QUERIES = {
    "", "啊", "呀", "吧", "呢", "哦", "嗯", "呃", "诶", "唉", "哎", "喂", "啦", "咯", "哟", "喔", "儿",
    "啊啊", "嗯嗯", "哦哦", "呃呃", "哎呀", "哎呦", "啊呀", "嗯哼",
}

# 明确指令：整句以它开头（允许后面再带一点语气）才算。
_LONG_END = ("结束对话", "结束会话", "退出对话", "关闭语音", "停止聆听")
# 短词只在整句就是它时才算，避免「退出了怎么办」「结束了吗」误关会话。
_SHORT_END = ("结束", "退出", "先这样", "退下")
# 句尾语气词，剥掉后再比。「结束了」「先这样吧」应命中，「结束了吗」不应命中。
_PARTICLES = re.compile(r"[吧啊呀哦哈嘛了呢]+$")


def normalize(text: str) -> str:
    """去掉标点、空格、语气符号，只留汉字与字母数字。"""
    return _NON_WORD.sub("", text or "")


def split_wake_word(text: str) -> tuple[str, str]:
    """返回 (唤醒词之前的内容, 唤醒词之后的内容)。

    前半段是唤醒前的环境音/闲聊，**不能**当提问；后半段才是用户喊完后
    紧接着说的第一句。两遍匹配优先，其次退到单遍（整句就是「小薇」）。

    🔴 2026-11-09 修：匹配到唤醒词后继续吃掉紧跟的语气字。
    否则「小薇小薇啊」的残余是「啊」，会被当成第一句提问送给 Agent ——
    这正是「说出唤醒词却得到莫名其妙回复」的直接原因。
    """
    normalized = normalize(text)
    match = _WAKE_RE.search(normalized) or _WAKE_ONE_SEARCH.search(normalized)
    if not match:
        return "", ""
    end = match.end()
    while end < len(normalized) and normalized[end] in _FILLER_CHARS:
        end += 1
    return normalized[:match.start()], normalized[end:]


def is_meaningful_query(text: str) -> bool:
    """这句话值不值得送进 Agent。

    拦住两类：① 空/纯语气（啊、嗯、哦…）；② 一字噪声（ASR 把咳嗽、
    椅子响、旁人应答转成一两个字）。语义上的短回答（「好」「对」）仍然放行。
    """
    normalized = normalize(text)
    if not normalized:
        return False
    if normalized in _NOISE_QUERIES:
        return False
    # 全是语气字且很短，同样不是提问
    return not (len(normalized) <= 2 and all(ch in _FILLER_CHARS for ch in normalized))


def is_wake_word(text: str) -> bool:
    """两遍「小薇」紧邻（允许中间 0-2 个语气字）。"""
    return bool(_WAKE_RE.search(normalize(text)))


def is_single_wake(text: str) -> bool:
    """整句只有一个「小薇」（可带句尾语气）。

    🔴 2026-11-09 实测倒逼：真人只喊一遍、或第二遍被 VAD 切走 / 被 ASR 吞掉时，
    严格两遍匹配永远等不到 —— 日志里三次尝试全是 2~4 个字。
    这里只接受「整句就是它」，所以「小薇是谁」「小薇说了什么」不会误唤醒。
    """
    return bool(_WAKE_ONE_RE.match(normalize(text)))


def strip_wake_word(text: str) -> str:
    """只留唤醒词**之后**的内容，作为唤醒后的第一轮提问（可能为空）。"""
    return split_wake_word(text)[1]


def mask_for_log(text: str, limit: int = 20) -> str:
    """只保留与唤醒词相关的字，其余替换成 `·`。

    待唤醒期间的人声不写进日志（隐私边界，见 §8.4），但「为什么没命中」
    必须可查：把非唤醒字全部打码后，仍能看出它是「小薇··」还是「··小薇」，
    以及总共几个字。
    """
    normalized = normalize(text)[:limit]
    keep = set("小薇微威维苇伟晓") | _FILLER_CHARS
    return "".join(ch if ch in keep else "·" for ch in normalized)


def is_end_command(text: str) -> bool:
    """是否「显式要求结束会话」。

    🔴 2026-11-09 收紧（原实现 `len<=8 + startswith`）：
    「退出了怎么办」只有 6 个字、以「退出」开头，会把一场正常问答直接关掉；
    「不用了」更是助手问「要记成笔记吗」时最正常的回答，关掉的同时这句话
    也不会再送给 Agent —— 用户损失一句提问。

    现在的规则：
    - 明确的四字指令（结束对话 / 关闭语音…）允许后面带少量语气；
    - 「结束 / 退出 / 先这样」只在**整句就是它**（或加句尾语气词）时成立；
    - 「结束了吗」「退出了怎么办」一律不算，按普通提问继续会话。
    """
    normalized = normalize(text)
    if not normalized:
        return False
    stripped = _PARTICLES.sub("", normalized)
    if stripped in _SHORT_END:
        return True
    return any(normalized.startswith(word) for word in _LONG_END)

# ---------------------------------------------------------------------------
# 打断（只在思考阶段用）
# ---------------------------------------------------------------------------
# 长指令允许后面带语气；短词必须**整句就是它**，否则「停电了怎么办」会被当成打断。
_STOP_LONG = (
    "别说了", "不要说了", "不用说了", "别念了",
    "先停一下", "暂停一下", "停一下", "停一停",
)
_STOP_SHORT = ("停", "停停", "暂停", "安静", "闭嘴", "取消", "等等", "等一下")


def is_stop_command(text: str) -> bool:
    """思考阶段是否要求「别答了」。

    只在 `_ask` 的等待循环里用：这时用户开口不需要排队成新问题，只可能是想中止。
    判定可以比 `is_end_command` 宽一点，但仍要挡住「停电了怎么办」这类正常提问 ——
    短词必须整句匹配。
    """
    normalized = normalize(text)
    if not normalized:
        return False
    stripped = _PARTICLES.sub("", normalized)
    if stripped in _STOP_SHORT:
        return True
    return any(normalized.startswith(word) for word in _STOP_LONG)
