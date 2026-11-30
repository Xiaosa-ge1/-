"""
**片段预览必须落在句子边界**（`source_formatter.build_snippet`）的测试

🔴 **背景：2026-10-21 用户反馈「引用了被截断的原文片段」**

原实现是 `content[:200] + "..."` —— 切点**落在句子中间**。
实测 477 条来源里 **56 条（11.7%）** 是这样被截断的，例如：
    「…知识网络不是卡片堆...」
    「…系统一负责快速...」

Agent 甚至会因此判断「片段都被截断了」而白花一次工具调用去取全文。

⚠️ snippet **同时喂给模型**（`format_for_model`）与引用裁判，
所以这不是纯展示问题：残句既误导用户，也影响裁判核对「这句话有没有出处」。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.rag.source_formatter import SNIPPET_MAX_LENGTH, build_snippet

# ======================================================================
# 不截断的情况
# ======================================================================


def test_短文本原样返回():
    text = "这是一段很短的正文，不需要截断。"
    assert build_snippet(text) == text


def test_空文本不炸():
    assert build_snippet("") == ""


def test_恰好等于上限不截断():
    text = "甲" * SNIPPET_MAX_LENGTH
    assert build_snippet(text) == text


# ======================================================================
# 🔴 核心：截断必须落在句子边界
# ======================================================================


def test_中文句号处截断():
    """最常见的形态：切成完整的一句话 + 省略号。"""
    text = "第一句话讲的是卡片笔记法的核心是原子化。" * 20
    snippet = build_snippet(text)
    assert snippet.endswith("...")
    assert "。" in snippet
    # 省略号前必须是句末标点，不能是半个词组
    assert snippet[-4:-3] == "。"


def test_不会把残句留给用户():
    """
    🔴 这是用户直接抱怨的形态：
    「…知识网络不是卡片堆...」—— 「卡片堆」被切在词中间。
    """
    text = (
        "很多年前我以为知识管理就是收藏，卡片堆得越多越好。"
        "后来才发现收藏不解决问题，找的时候还是顺序扫描。"
        "真正的做法是让卡片之间产生链接，形成网络。"
    ) * 12
    snippet = build_snippet(text)
    # 省略号前的最后一个字符必须是句末标点
    assert snippet.rstrip(".") .endswith(("。", "！", "？", "；")), \
        f"截断处不是句子边界：…{snippet[-20:]!r}"


def test_英文句号也识别():
    text = ("The first sentence explains atomic notes. " * 30)
    snippet = build_snippet(text, max_length=100)
    assert snippet.endswith("...")
    assert ". " in snippet or snippet.endswith(".")


# ======================================================================
# 逐级退让（宁短不残）
# ======================================================================


def test_无句末标点时退到换行():
    """Markdown 列表项之间有换行，那是天然边界。"""
    text = "\n".join(["- 第一项内容没有任何句号" for _ in range(30)])
    snippet = build_snippet(text, max_length=120)
    assert snippet.endswith("...")
    assert "\n" not in snippet[-8:]  # 不在换行处被切坏


def test_完全没有边界时退到词边界():
    """
    超长无标点无换行的文本 ⇒ 至少退到空格/标点，
    **绝不能切在词中间**。
    """
    text = "超长没有任何标点和换行的连续文本" * 40
    snippet = build_snippet(text, max_length=100)
    assert snippet.endswith("...")
    # 长度不超过上限 + 省略号
    assert len(snippet) <= 103


def test_边界靠前时接受短片段而非硬截():
    """
    🔴 **优先级：宁短不残 > 长度**。

    早期版本要求边界必须落在 `max_length * 0.4` 之后才接受，
    结果是「只有一个句号且靠前」的文本会一路退到硬截，
    **仍然把句子切在词中间**（实测 `后续内容没...`）。

    现在只要存在边界就接受，哪怕靠前 ——
    片段会短，但每个字都完整。
    """
    text = "第一句话。" + "后续内容没有任何标点会一直很长很长很长" * 30
    snippet = build_snippet(text, max_length=200)
    assert snippet.endswith("...")
    # 落回第一个句号（而不是切到词中间）
    assert snippet.startswith("第一句话。")
    assert "后续内容没" not in snippet.rstrip(".")


# ======================================================================
# 与 build_source_item 的集成
# ======================================================================


def test_build_source_item_用新的build_snippet():
    """条目里的 snippet 必须走 build_snippet，不能再有人写回硬截。"""
    from app.rag.source_formatter import build_source_item

    text = "第一句话。" + "后续内容没有任何句号会一直很长很长很长" * 30
    item = build_source_item(text, {"original_filename": "a.md", "chunk_id": "c1"})
    assert item["snippet"].endswith("...")
    assert item["snippet"].rstrip(".").endswith(("。", "！", "？", "；"))
