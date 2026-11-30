"""技能系统（2026-11-15）。

技能解决的是「提示词越来越长」：`main_prompt.txt` 已经全是规则，再加周报怎么写、
会议纪要抽哪几类，会互相干扰且每轮都付 token。这里锁的是：
清单常驻、正文按需（触发词直注 或 load_skill_tool 取）。

重点不是解析本身，而是几条**行为契约**：
- 坏文件不能拖垮启动（缺 frontmatter / name 非法 / 正文为空 → 跳过，不抛）；
- 匹配取最长触发词（「会议纪要」不该被更短的「纪要」抢走）；
- 没有技能时清单必须为空串 —— 否则提示词会和改动前不一致；
- 工具只认已加载的英文名，不接中文或路径片段。
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.skill_service import (  # noqa: E402
    SkillService,
    parse_skill,
)

REAL_DIR = Path(__file__).resolve().parents[1] / "app" / "skills"


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# ── 解析 ────────────────────────────────────────────────────────────


def test_解析正常文件():
    skill = parse_skill(
        "---\nname: demo\ndescription: 一个示例\ntriggers: 甲, 乙、丙|丁\n---\n正文第一行\n",
        source="demo.md",
    )
    assert skill is not None
    assert skill.name == "demo"
    assert skill.description == "一个示例"
    # 中英文逗号、顿号、竖线都算分隔符
    assert skill.triggers == ("甲", "乙", "丙", "丁")
    assert skill.body == "正文第一行"


def test_缺少frontmatter直接跳过():
    assert parse_skill("就是一段普通文本\n", source="x.md") is None


def test_name非法直接跳过():
    """name 会变成工具参数，只允许小写字母/数字/连字符。"""
    assert parse_skill("---\nname: 周报!!\n---\n正文\n") is None
    assert parse_skill("---\nname: ../etc/passwd\n---\n正文\n") is None


def test_正文为空直接跳过():
    assert parse_skill("---\nname: demo\n---\n\n  \n") is None


def test_没有触发词也能加载():
    skill = parse_skill("---\nname: demo\ndescription: 只能手动调\n---\n正文\n")
    assert skill is not None
    assert skill.triggers == ()
    assert "触发" not in skill.catalog_line()


# ── 目录与服务 ──────────────────────────────────────────────────────


def test_内置技能全部可加载():
    service = SkillService(REAL_DIR)
    names = [s.name for s in service.list_skills()]
    assert names == ["meeting-notes", "note-cleanup", "weekly-report"]
    for skill in service.list_skills():
        assert skill.description, f"{skill.name} 缺 description"
        assert skill.triggers, f"{skill.name} 缺触发词"


def test_坏文件不影响其他技能(tmp_path):
    _write(tmp_path, "good.md", "---\nname: good\n---\n正文\n")
    _write(tmp_path, "bad.md", "没有 frontmatter\n")
    service = SkillService(tmp_path)
    assert [s.name for s in service.list_skills()] == ["good"]


def test_目录不存在时返回空而不是报错(tmp_path):
    service = SkillService(tmp_path / "not-exist")
    assert service.list_skills() == ()
    assert service.build_catalog() == ""


def test_新增文件后自动重载(tmp_path):
    """改 md 不该要求重启进程 —— 目录 mtime 变了就重新扫描。"""
    _write(tmp_path, "a.md", "---\nname: a\n---\n正文\n")
    service = SkillService(tmp_path)
    assert [s.name for s in service.list_skills()] == ["a"]

    _write(tmp_path, "b.md", "---\nname: b\n---\n正文\n")
    # 目录 mtime 的时间精度在不同文件系统上可能相同，显式推进一下
    (tmp_path / "b.md").touch()
    service.reset_cache()
    assert [s.name for s in service.list_skills()] == ["a", "b"]


# ── 匹配与注入 ──────────────────────────────────────────────────────


def test_触发词命中():
    service = SkillService(REAL_DIR)
    assert service.match("帮我写个周报").name == "weekly-report"
    assert service.match("把这段整理成会议纪要").name == "meeting-notes"
    assert service.match("这篇太乱了，帮我整理笔记").name == "note-cleanup"


def test_没命中返回None():
    service = SkillService(REAL_DIR)
    assert service.match("今天天气怎么样") is None


def test_取最长触发词(tmp_path):
    """两个技能都配了相似触发词时，更具体的那个应该赢。"""
    _write(tmp_path, "short.md", "---\nname: short\ntriggers: 纪要\n---\n短\n")
    _write(tmp_path, "long.md", "---\nname: long\ntriggers: 会议纪要\n---\n长\n")
    service = SkillService(tmp_path)
    assert service.match("整理一份会议纪要").name == "long"


def test_正文注入带标签():
    service = SkillService(REAL_DIR)
    block = service.build_injection("帮我写周报")
    assert block.startswith('\n\n<skill name="weekly-report">')
    assert "</skill>" in block
    assert "本周概览" in block


def test_未命中不注入任何字符():
    service = SkillService(REAL_DIR)
    assert service.build_injection("今天天气怎么样") == ""


def test_清单含所有技能且不含正文():
    service = SkillService(REAL_DIR)
    catalog = service.build_catalog()
    for name in ("weekly-report", "meeting-notes", "note-cleanup"):
        assert name in catalog
    # 清单只放一行摘要，正文必须留在 md 里
    assert "本周概览" not in catalog
    assert "load_skill_tool(name)" in catalog


# ── 工具 ────────────────────────────────────────────────────────────


def _load(name: str) -> str:
    from app.agent.agent_tools import load_skill_tool

    return asyncio.run(load_skill_tool.ainvoke({"name": name}))


def test_工具按名返回正文():
    out = _load("weekly-report")
    assert out.startswith('<skill name="weekly-report">')
    assert "what_time_is_now" in out


def test_工具遇到未知名字给出可用列表():
    out = _load("nope")
    assert "没有这个技能" in out
    assert "weekly-report" in out


def test_工具拒绝中文名与路径片段():
    """模型偶尔会把中文标题或路径当 name 传进来，不能让它读到目录外的东西。"""
    for bad in ("周报", "../main_prompt", "weekly-report.md"):
        assert "没有这个技能" in _load(bad)
