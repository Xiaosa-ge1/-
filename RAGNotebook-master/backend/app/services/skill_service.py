"""技能（Skill）：按需加载的「做事口径」。

**和工具的区别**（这个区分是整套设计的前提）：
- 工具是「能做一件事」——`find_notes_tool` 能查笔记；
- 技能是「这件事该按什么口径做」——周报取哪几天、哪些内容不该写进去、数字能不能四舍五入。

放提示词里全量常驻会让规则互相干扰，而且每轮都在付 token（当前 `main_prompt.txt`
已经 79 行全是规则）。所以这里只常驻一份**清单**（一行一个技能），正文按需拿。

两种加载入口，对应之前定下的 C 方案：

1. **触发词直注**：用户消息里出现某个技能的 `triggers`，正文随本轮提示词一起注入。
   省掉一次模型往返（1~3 秒），代价是误触发时多花几百 token。
2. **工具加载**：没命中触发词、但模型自己判断需要某个技能的完整步骤时，
   调 `load_skill_tool(name)` 取。命中不了也不会漏。

存储是文件目录 `app/skills/*.md`，frontmatter 写元信息，正文写口径。
按目录 mtime 缓存：改了 md 不用重启进程（开发时很关键）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from app.core.logger_handler import logger

# 技能目录：backend/app/skills/
_SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"

# frontmatter：必须以 `---` 开头和收尾，正文从第二个 `---` 之后开始
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n(.*)\Z", re.S)

# name 只允许小写字母、数字、连字符 —— 它同时是工具参数，别给模型留注入空间
_VALID_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


@dataclass(frozen=True)
class Skill:
    """一个技能的元信息与正文。"""

    name: str
    description: str
    triggers: tuple[str, ...]
    body: str

    def catalog_line(self) -> str:
        """清单里的一行：名字 + 一句话 + 触发词。"""
        if self.triggers:
            return f"- **{self.name}**：{self.description}（触发：{' / '.join(self.triggers)}）"
        return f"- **{self.name}**：{self.description}"


def _parse_triggers(raw: str) -> tuple[str, ...]:
    """触发词支持中英文逗号、顿号、竖线分隔。"""
    parts = re.split(r"[,，、|]", raw or "")
    return tuple(p.strip() for p in parts if p.strip())


def parse_skill(text: str, source: str = "") -> Skill | None:
    """解析一份技能文件。格式不对就返回 None（不抛异常 —— 坏文件不该拖垮启动）。"""
    match = _FRONTMATTER_RE.match(text.lstrip("\ufeff"))
    if not match:
        logger.warning(f"【技能】{source} 缺少 frontmatter，已跳过")
        return None

    meta_raw, body = match.group(1), match.group(2).strip()
    meta: dict[str, str] = {}
    for line in meta_raw.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        meta[key.strip().lower()] = value.strip()

    name = meta.get("name", "")
    if not _VALID_NAME_RE.match(name):
        logger.warning(f"【技能】{source} 的 name 不合法（{name!r}），已跳过")
        return None
    if not body:
        logger.warning(f"【技能】{source} 正文为空，已跳过")
        return None

    return Skill(
        name=name,
        description=meta.get("description", "").strip(),
        triggers=_parse_triggers(meta.get("triggers", "")),
        body=body,
    )


class SkillService:
    """扫描、缓存、匹配技能。"""

    def __init__(self, skills_dir: Path | None = None) -> None:
        self._dir = skills_dir or _SKILLS_DIR
        # (目录 mtime, 技能元组)：目录里任何文件增删改都会更新 mtime
        self._cache: tuple[float, tuple[Skill, ...]] | None = None

    # ── 加载 ──────────────────────────────────────────────────────────

    def _dir_mtime(self) -> float:
        try:
            return self._dir.stat().st_mtime
        except OSError:
            return 0.0

    def list_skills(self) -> tuple[Skill, ...]:
        """当前可用的全部技能，按名字排序（保证清单顺序稳定，利于提示词缓存）。"""
        mtime = self._dir_mtime()
        if self._cache is not None and self._cache[0] == mtime:
            return self._cache[1]

        skills: list[Skill] = []
        if self._dir.is_dir():
            for path in sorted(self._dir.glob("*.md")):
                try:
                    parsed = parse_skill(path.read_text(encoding="utf-8"), source=path.name)
                except OSError as e:
                    logger.error(f"【技能】读取 {path.name} 失败: {e}")
                    continue
                if parsed is not None:
                    skills.append(parsed)

        skills.sort(key=lambda s: s.name)
        self._cache = (mtime, tuple(skills))
        if skills:
            logger.info(f"【技能】已加载 {len(skills)} 个: {[s.name for s in skills]}")
        return self._cache[1]

    def get(self, name: str) -> Skill | None:
        """按名字取技能。名字来自模型，先做格式校验再查表。"""
        key = (name or "").strip()
        if not _VALID_NAME_RE.match(key):
            return None
        for skill in self.list_skills():
            if skill.name == key:
                return skill
        return None

    # ── 注入 ──────────────────────────────────────────────────────────

    def build_catalog(self) -> str:
        """常驻提示词的技能清单。没有技能时返回空串（保持提示词与原来一致）。"""
        skills = self.list_skills()
        if not skills:
            return ""

        lines = [
            "\n\n## 可用技能",
            "",
            "技能是「做事的口径」，不是工具：工具负责取数，技能规定这件事按什么步骤做、"
            "哪些内容不该写、输出成什么结构。",
            "",
        ]
        lines.extend(skill.catalog_line() for skill in skills)
        lines.extend([
            "",
            "🔴 用法：",
            "- 触发词命中时，技能正文已经随本轮注入，直接照做即可；",
            "- 没命中但确实需要某个技能的完整步骤时，调 `load_skill_tool(name)` 取；",
            "- 技能只讲口径，取数仍然用 `find_notes_tool` / `search_knowledge_tool` / "
            "`get_document_detail_tool`，不要臆造工具。",
        ])
        return "\n".join(lines)

    def match(self, query: str) -> Skill | None:
        """按触发词匹配技能，取**最长**的那个词。

        长词优先的理由：「会议纪要」和「纪要」都配了触发词时，前者更具体；
        短词先命中会把一个明确的请求判成泛化场景。
        """
        text = query or ""
        best: Skill | None = None
        best_len = 0
        for skill in self.list_skills():
            for trigger in skill.triggers:
                if trigger and trigger in text and len(trigger) > best_len:
                    best, best_len = skill, len(trigger)
        return best

    def build_injection(self, query: str) -> str:
        """命中触发词时返回要追加到提示词的块；没命中返回空串。"""
        skill = self.match(query)
        if skill is None:
            return ""
        return f"\n\n<skill name=\"{skill.name}\">\n{skill.body}\n</skill>\n"

    def reset_cache(self) -> None:
        """测试用：强制重新扫描。"""
        self._cache = None


skill_service = SkillService()
