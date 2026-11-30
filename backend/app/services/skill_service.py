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

import hashlib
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
    """一个技能的元信息与正文。

    `title` 是给人看的中文短名（「周报」），只出现在界面上；
    `name` 是给模型和工具用的英文键（`weekly-report`），别混用 ——
    清单里必须显示 name，否则模型调 `load_skill_tool` 时没有可写的参数。
    """

    name: str
    title: str
    description: str
    triggers: tuple[str, ...]
    body: str

    def catalog_line(self) -> str:
        """清单里的一行：名字 + 一句话 + 触发词。"""
        if self.triggers:
            return f"- **{self.name}**：{self.description}（触发：{' / '.join(self.triggers)}）"
        return f"- **{self.name}**：{self.description}"


@dataclass(frozen=True)
class SkillOverride:
    """用户对某个内置技能的个性化改造（整份快照，不是差异）。

    `enabled=False` 只表示「不自动出现」（不进清单、不参与触发词匹配），
    用户仍然可以在对话框里手动选它 —— 所以它不是删除。
    """

    description: str
    triggers: tuple[str, ...]
    body: str
    enabled: bool = True
    #: 保存这份覆盖时，内置正文的指纹。用来判断模板是否已经更新过（只用于展示）
    template_hash: str = ""


def template_hash(body: str) -> str:
    """内置正文的指纹，用来判断用户改的那份是否落后于模板。"""
    return hashlib.sha1(body.strip().encode("utf-8")).hexdigest()[:12]


def parse_triggers(raw: str) -> tuple[str, ...]:
    """触发词支持中英文逗号、顿号、竖线分隔。

    公开给覆盖层复用 —— 用户改的触发词和 md 里的必须按同一套规则切，
    否则「周报、汇报」在一边是两个词、在另一边是一个词。
    """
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
        # 没写 title 就退回英文名：界面会难看一点，但不会崩，也不影响模型
        title=meta.get("title", "").strip() or name,
        description=meta.get("description", "").strip(),
        triggers=parse_triggers(meta.get("triggers", "")),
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

    def effective(
        self,
        overrides: dict[str, SkillOverride] | None = None,
        include_disabled: bool = False,
    ) -> tuple[Skill, ...]:
        """内置技能叠加用户覆盖后的**生效列表**（默认不含被关掉的）。

        覆盖是「整份快照」而不是差异：用户在编辑器里看到的就是最终正文，
        存回来也是完整一份，所以这里直接替换，不需要逐字段合并。

        覆盖找不到对应内置技能时**忽略** —— 否则一个被删掉的内置技能
        会被历史数据复活，而它的正文已经没人维护了。
        """
        base = self.list_skills()
        if not overrides:
            return base

        merged: list[Skill] = []
        for skill in base:
            ov = overrides.get(skill.name)
            if ov is None:
                merged.append(skill)
                continue
            if not ov.enabled and not include_disabled:
                continue
            merged.append(Skill(
                name=skill.name,
                # 标题不随覆盖变化：改名字会让「咦，我改的那条怎么没了」变成常态
                title=skill.title,
                # 描述只用于展示，留空就沿用内置的；但触发词不兜底 ——
                # 用户把触发词删光是一个明确意图，不该被悄悄补回去
                description=ov.description or skill.description,
                triggers=ov.triggers,
                body=ov.body,
            ))
        return tuple(merged)

    def get(
        self,
        name: str,
        overrides: dict[str, SkillOverride] | None = None,
        respect_enabled: bool = True,
    ) -> Skill | None:
        """按名字取技能。名字来自模型，先做格式校验再查表。

        `respect_enabled=False` 给「用户从对话框手动选中」用：
        关掉的技能不进清单，但用户点了就必须生效。
        """
        key = (name or "").strip()
        if not _VALID_NAME_RE.match(key):
            return None

        for skill in self.effective(overrides, include_disabled=not respect_enabled):
            if skill.name == key:
                return skill
        return None

    # ── 注入 ──────────────────────────────────────────────────────────

    def build_catalog(self, overrides: dict[str, SkillOverride] | None = None) -> str:
        """常驻提示词的技能清单。没有技能时返回空串（保持提示词与原来一致）。"""
        skills = self.effective(overrides)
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

    def match(
        self,
        query: str,
        overrides: dict[str, SkillOverride] | None = None,
    ) -> Skill | None:
        """按触发词匹配技能，取**最长**的那个词。

        长词优先的理由：「会议纪要」和「纪要」都配了触发词时，前者更具体；
        短词先命中会把一个明确的请求判成泛化场景。

        只看生效列表 —— 用户关掉的技能不该再被触发词唤起。
        """
        text = query or ""
        best: Skill | None = None
        best_len = 0
        for skill in self.effective(overrides):
            for trigger in skill.triggers:
                if trigger and trigger in text and len(trigger) > best_len:
                    best, best_len = skill, len(trigger)
        return best

    def build_injection(
        self,
        query: str,
        overrides: dict[str, SkillOverride] | None = None,
    ) -> str:
        """命中触发词时返回要追加到提示词的块；没命中返回空串。"""
        skill = self.match(query, overrides)
        if skill is None:
            return ""
        return f"\n\n<skill name=\"{skill.name}\">\n{skill.body}\n</skill>\n"

    def build_forced(
        self,
        name: str,
        overrides: dict[str, SkillOverride] | None = None,
    ) -> str:
        """用户在对话框里手动选中技能时，直接注入它的正文。

        和触发词注入的区别只有两点：不看触发词、**不看开关**。
        用户点了就说明这一轮要用它，开关管的是「默认要不要自动用」。
        名字不存在时返回空串 —— 前端选中后被后台删掉也不该报错。
        """
        skill = self.get(name, overrides, respect_enabled=False)
        if skill is None:
            return ""
        return f"\n\n<skill name=\"{skill.name}\">\n{skill.body}\n</skill>\n"

    def reset_cache(self) -> None:
        """测试用：强制重新扫描。"""
        self._cache = None


skill_service = SkillService()
