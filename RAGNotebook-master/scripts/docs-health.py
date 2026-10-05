#!/usr/bin/env python3
"""文档体检 · 引用完整性。

用法（仓库根或任意位置均可）::

    python scripts/docs-health.py

检查三类问题：

  ① **代码引用**：`backend/` `front/src/` 里的注释指向 `docs/xxx.md`（或省略 `docs/`
     前缀的 `archive/xxx.md` 等）时，目标文件是否存在。
  ② **Markdown 链接**：`docs/**/*.md` 与根 `README.md` 里的相对链接是否可达。
  ③ **归档残留**：已归档到 `docs/archive/` 的文档是否仍残留在活跃区。

退出码：``0`` = 全绿；``1`` = 有断裂。

> 为什么要脚本：`docs/README.md` 与 `MEMORY.md` 曾反复手写「代码注释 N 处」这类数字，
> 而且每次都会漂。**手写的数字必然腐化 —— 本脚本实时统计并打印，别再手写。**
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DOCS = REPO / "docs"

# 活跃区：这些目录里的文档应当是「现行」的
ACTIVE_DIRS = [
    DOCS,
    DOCS / "guides",
    DOCS / "notes",
    DOCS / "tools",
    DOCS / "decision-tracking",
]

# 代码里形如 `docs/guides/xxx.md`
CODE_REF = re.compile(r"docs/[A-Za-z0-9_./-]+\.md")
# 代码里省略 `docs/` 前缀的形如 `archive/eval-model-swap-plan.md`
# （前面不能再有 `/` `.` 或单词字符，避免把 `docs/archive/x.md` 重复捕获）
CODE_REF_BARE = re.compile(
    r"(?<![\w./])((?:archive|guides|notes|tools|decision-tracking)"
    r"/[A-Za-z0-9_./-]+\.md)"
)
# Markdown 相对链接 `](./xxx.md)` / `](../xxx.md)`
MD_LINK = re.compile(r"\]\(([^)\s]+\.md)\)")

# 统计口径：代码里对 docs 文档的**引用处数**。
# 用**已知文档名**匹配，因此「带 docs/ 前缀」与「裸文件名」（如 `eval-plan.md`）都算 ——
# 这正是文档 / 记忆里最常被手写的那个「代码注释 N 处」。别手写，读本脚本的输出。
DOC_NAMES = sorted(
    ({p.name for p in DOCS.rglob("*.md")} - {"README.md"}),
    key=len,
    reverse=True,
)
DOC_REF_ANY = re.compile(
    r"(?<![\w-])(" + "|".join(re.escape(n) for n in DOC_NAMES) + r")"
)

SKIP_PARTS = {
    ".venv", "venv", "node_modules", "dist", "__pycache__",
    ".git", "_history", "backup_20260924", "backup_20260925_215824",
    "chromadb.old.220325",
}


def _iter_files(root: Path, suffixes: tuple[str, ...]):
    if not root.exists():
        return
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_PARTS for part in path.parts):
            continue
        if path.suffix in suffixes:
            yield path


def _lines(path: Path):
    return path.read_text(encoding="utf-8", errors="ignore").splitlines()


def main() -> int:
    problems: list[tuple[str, Path, int, str]] = []

    # ① 代码引用 ------------------------------------------------------------
    code_files = list(_iter_files(REPO / "backend", (".py",))) + list(
        _iter_files(REPO / "front" / "src", (".ts", ".tsx"))
    )
    code_ref_hits = 0
    code_ref_names: set[str] = set()
    for path in code_files:
        for lineno, line in enumerate(_lines(path), 1):
            for match in DOC_REF_ANY.finditer(line):
                code_ref_hits += 1
                code_ref_names.add(match.group(1))
            for match in CODE_REF.finditer(line):
                ref = match.group(0)
                if not (REPO / ref).exists():
                    problems.append(("代码引用", path, lineno, ref))
            for match in CODE_REF_BARE.finditer(line):
                ref = match.group(1)
                if not (DOCS / ref).exists():
                    problems.append(("代码引用(省略前缀)", path, lineno, ref))

    # ② Markdown 相对链接 ----------------------------------------------------
    md_files = list(DOCS.rglob("*.md")) + [REPO / "README.md"]
    for path in md_files:
        if not path.is_file():
            continue
        for lineno, line in enumerate(_lines(path), 1):
            for match in MD_LINK.finditer(line):
                link = match.group(1)
                if link.startswith(("http://", "https://", "#", "mailto:")):
                    continue
                target = (path.parent / link).resolve()
                if not target.exists():
                    problems.append(("Markdown 链接", path, lineno, link))

    # ③ 归档残留 ------------------------------------------------------------
    archived = {p.name for p in (DOCS / "archive").glob("*.md")}
    for directory in ACTIVE_DIRS:
        if not directory.exists():
            continue
        for path in directory.glob("*.md"):
            if path.name != "README.md" and path.name in archived:
                problems.append(
                    ("归档残留", path, 0, f"与 archive/{path.name} 同名")
                )

    # 输出 ------------------------------------------------------------------
    if problems:
        print(f"[X] 发现 {len(problems)} 处问题：\n")
        for kind, path, lineno, ref in problems:
            rel = path.relative_to(REPO).as_posix()
            loc = f"{rel}:{lineno}" if lineno else rel
            print(f"  [{kind}] {loc}  ->  {ref}")
        print("\n提示：移动 / 改名文档后应复跑本脚本，直到归零。")
        _print_summary(code_files, md_files, code_ref_hits, code_ref_names)
        return 1

    print("[OK] 文档引用完整性：全绿")
    _print_summary(code_files, md_files, code_ref_hits, code_ref_names)
    return 0


def _print_summary(code_files, md_files, code_ref_hits, code_ref_names) -> None:
    """打印口径统计。**引用处数由脚本实时算出 —— 文档 / 记忆里别再手写这个数。**"""
    print(f"     扫描 代码 {len(code_files)} 个 / Markdown {len(md_files)} 个")
    print(
        f"     代码引用 docs 文档 {code_ref_hits} 处"
        f"（涉及 {len(code_ref_names)} 份；以此为准，勿手写）"
    )


if __name__ == "__main__":
    sys.exit(main())
