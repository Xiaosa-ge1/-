"""
Markdown 结构解析（分层切分的第 1 层）

**为什么要有这个模块**：分层切分需要知道「这一段属于哪条标题路径」，
而现有代码里**标题信息在写入侧就被丢掉了** —— `note_chunker` 的分隔符里刻意不含
`"\n## "`（`docs/archive/note-chunking-plan.md` §8 结论：加了块数不变、零收益），
于是整篇笔记进了向量库后，**「这段是哪个小节的内容」这个问题无法回答**。

⚠️ **与那条旧结论不冲突**：当时的判据是「**块数是否变化**」，那是「切分边界」的指标；
这里要的是「**标题作为元数据 / 检索字段**」（`heading_path`），两件事。
用法见 `app/rag/chunking.py` 的 `split_parents` / `split_children`。

**本模块是纯函数**：不切分、不引入 embedding、不出网，只回答两个问题：

1. 标题在哪儿？→ `parse_headings`
2. 某个位置属于哪条标题路径？→ `heading_path_at` / `iter_sections`

**为什么不用现成的 markdown 解析库**：只需要 ATX 标题这一种结构，
引第三方依赖要动 `pyproject`/镜像源，收益远小于成本。
"""

import re
from dataclasses import dataclass

# 🔴 **必须要求 `#` 之后有空白**，否则 `#标题`（老式写法）会被误判成标题 →
# 切出一个「有标题行、无正文」的父块。
ATX_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")

# 围栏代码块：` ``` ` / `~~~`。里面的 `#` 是注释不是标题。
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


@dataclass(frozen=True)
class Heading:
    """一个 ATX 标题。

    :param level: 标题层级（1~6）
    :param title: 标题文字（已剥离尾部闭合的 `#`）
    :param line_start: 标题行在原文中的起始偏移
    :param body_start: 标题行结束后的偏移（即该节正文的起点）
    """

    level: int
    title: str
    line_start: int
    body_start: int


@dataclass(frozen=True)
class Section:
    """原文按标题边界切出的一段（**不保证长度上限**）。"""

    start: int
    end: int
    heading_path: str


def parse_headings(content: str) -> list[Heading]:
    """解析正文里的全部 ATX 标题。

    刻意**跳过围栏代码块**与行首缩进超过 3 空格的行（后者按 CommonMark 不是标题）。

    :param content: 笔记正文
    :return: 按出现顺序排列的标题；无标题时返回空列表
    """
    if not content:
        return []

    headings: list[Heading] = []
    fence: str | None = None  # 当前围栏的标记字符（` 或 ~）；None = 不在围栏内
    fence_len = 0  # 开启围栏的标记长度（闭合时要求不短于它）
    offset = 0

    for line in content.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        fence_match = _FENCE_RE.match(stripped)

        if fence is not None:
            # 闭合围栏：同字符、长度不短于开启、且后面没有信息串
            if (
                fence_match
                and fence_match.group(1)[0] == fence
                and len(fence_match.group(1)) >= fence_len
                and not fence_match.group(2).strip()
            ):
                fence = None
                fence_len = 0
        elif fence_match:
            fence = fence_match.group(1)[0]
            fence_len = len(fence_match.group(1))
        if fence is None:
            match = ATX_RE.match(stripped)
            if match:
                headings.append(
                    Heading(
                        level=len(match.group(1)),
                        title=match.group(2).strip(),
                        line_start=offset,
                        body_start=offset + len(line),
                    )
                )

        offset += len(line)

    return headings


def _stack_paths(headings: list[Heading]) -> list[str]:
    """由标题层级推出每条标题的完整路径（遇同级或更高级则弹出）。

    例：`# A → ## B → ### C → ## D` ⇒ 路径依次为 `A` / `A > B` / `A > B > C` / `A > D`。
    """
    titles: list[str] = []
    levels: list[int] = []
    paths: list[str] = []

    for head in headings:
        while levels and levels[-1] >= head.level:
            levels.pop()
            titles.pop()
        levels.append(head.level)
        titles.append(head.title)
        paths.append(" > ".join(titles))

    return paths


def heading_path_at(content: str, pos: int) -> str:
    """某个字符偏移处所属的标题路径。

    :param content: 笔记正文
    :param pos: 字符偏移
    :return: 如 `部署 > Nginx > 反向代理`；第一个标题之前的内容返回空字符串
    """
    headings = parse_headings(content)
    paths = _stack_paths(headings)

    path = ""
    for head, candidate in zip(headings, paths):
        if head.line_start <= pos:
            path = candidate
        else:
            break
    return path


def iter_sections(
    content: str, headings: list[Heading] | None = None, paths: list[str] | None = None
) -> list[Section]:
    """按标题边界把原文切成若干**节**（🔴 不保证长度上限）。

    - 无标题 ⇒ 整篇作为一节，路径为空
    - 第一个标题之前若有实质内容 ⇒ 单独一节（「引言」），路径为空
    - 纯空白节被丢弃

    :param content: 笔记正文
    :param headings: 复用已解析的标题（内部批量调用时传入，避免重复解析）
    :param paths: 与 `headings` 对应的路径列表
    :return: 节的列表，顺序与原文一致
    """
    if not content or not content.strip():
        return []

    if headings is None:
        headings = parse_headings(content)
    if paths is None:
        paths = _stack_paths(headings)

    sections: list[Section] = []

    if not headings:
        sections.append(Section(0, len(content), ""))
    else:
        first = headings[0].line_start
        if content[:first].strip():
            sections.append(Section(0, first, ""))
        for index, head in enumerate(headings):
            end = headings[index + 1].line_start if index + 1 < len(headings) else len(content)
            sections.append(Section(head.line_start, end, paths[index]))

    return [s for s in sections if content[s.start : s.end].strip()]
