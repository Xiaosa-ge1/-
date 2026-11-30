# 文档重组方案 · 分类即目录

> 状态：**待拍板** ｜ 创建：2026-09-30
> 目标：把 `docs/` 从「12 份平铺」改成「**按使用方式分 5 类**」，并把**索引与体检交给脚本**。
> ⚠️ 本文件执行完成后**自身移入 `archive/`**（作为「当时为什么这么整理」的追溯材料）。

---

## 0. 一句话

**分类即目录；索引与体检由脚本生成，不手写** —— 手写必然漂移。

---

## 1. 现状核实（全部实测，非估计）

| 项 | 实测值 |
|---|---|
| `docs/` 根活跃文档 | **12 份**（含 `README.md`）｜ **2198 行** |
| `docs/archive/` | **10 份**（含 `README.md`）｜ 2503 行 |
| **代码注释引用文档** | **24 处**；其中**带 `docs/` 路径的 8 处** —— 移动即断链 |
| 根 `README.md` 引用 docs | **3 处**（`:19` `project_develop` / `:322` `modelscope_model` / `:326` `troubleshooting`） |
| 根 `README.md` 目录树 | `:290-299` 列了 **8 份**（含 README 行），**未含 4 份**（`note-chunking-plan` / `chunking-unify-plan` / `retrieval-consolidation-plan` / `deadcode-audit`） |
| `docs/` 内部相对链接 | `docs/README.md` **14 条**（11 条文档表 + 3 条指向 `archive/`）+ `../README.md` 返回链 4 条 |
| 方案间互引（反引号文本） | 9 处（**不断链**，但移动后语义要同步） |
| 🔴 **已漂移的证据** | `docs/README.md:45` 与 `MEMORY.md:185` 都写「代码注释 **21 处**」→ **实测 24 处**（根 `README.md` 里没有这个数字） |
| ⚠️ 未跟踪文件 | `chunking-unify-plan.md`、`deadcode-audit.md`、`retrieval-consolidation-plan.md`（`git mv` 前**必须先 `git add`**） |

**引用分布明细（24 处）**：`eval-plan.md` 10 ｜ `eval-corpus-generation.md` 4 ｜ `eval-model-swap-plan.md` 4（已归档）｜ `eval-next-steps-plan.md` 2 ｜ `note-chunking-plan.md` 2 ｜ `eval-chain-audit.md` 1 ｜ `eval-golden-set-rebuild-plan.md` 1。

---

## 2. 目标结构

照 interview-coach 的五分类 —— **每个分类就是一个文件夹，看目录就知道属于哪一类**。

```
docs/
├─ README.md                    总索引（分类框架；表格由脚本生成）
├─ guides/          ① 照着做    modelscope_model · troubleshooting · eval-corpus-generation
├─ notes/           ② 读过就够  eval-plan · project_develop · deadcode-audit
├─ tools/           ③ 现行工具  eval-scripts（新建）
├─ decision-tracking/  ④ 唯一入口（待拍板与进行中的方案）
│   ├─ README.md                ← 决策总览：全部待拍板项一页看完
│   ├─ agent-product-plan
│   ├─ eval-next-steps-plan
│   ├─ chunking-unify-plan
│   └─ retrieval-consolidation-plan
└─ archive/         ⑤ 已完结    （现有 10 份 + note-chunking-plan）
```

**五类的语义（写进总索引，用户一眼可判断该不该读）**

| 类 | 一句话 | 什么时候读 |
|---|---|---|
| `guides/` | 现行指南 | 干活前该读，**照着做** |
| `notes/` | 结论与现状 | 读过就够，**不用照着做**，但结论有效 |
| `tools/` | 现行工具说明 | 要用某个脚本时 |
| `decision-tracking/` | 待拍板的事 | 想知道**现在有什么要定** |
| `archive/` | 已完结 | **仅追溯**，别当待办 |

---

## 3. 移动映射表（逐份定去向 + 依据）

| 现位置 | → 新位置 | 依据 |
|---|---|---|
| `agent-product-plan.md` | **decision-tracking/** | 进行中，P6 落地未完 |
| `eval-next-steps-plan.md` | **decision-tracking/** | 进行中，批次 3 待拍板 |
| `chunking-unify-plan.md` | **decision-tracking/** | 待拍板 A–E |
| `retrieval-consolidation-plan.md` | **decision-tracking/** | 待拍板 A–F |
| `deadcode-audit.md` | **notes/** | 审计已闭环，主体是结论；仅末尾有处置口径待定 |
| `eval-plan.md` | **notes/** | 口径权威源头 —— 读它来**对齐**，不是照着操作 |
| `project_develop.md` | **notes/** | 项目变迁背景 |
| `eval-corpus-generation.md` | **guides/** | 方法论，**照着生成语料** |
| `modelscope_model.md` | **guides/** | 照着配模型下载 |
| `troubleshooting.md` | **guides/** | 照着排障 |
| `note-chunking-plan.md` | **archive/** | 状态 ✅ 已完成（维护规则第 3 条：闭环当场归档） |
| `README.md` | **原地重写** | 升级为五分类总索引 |

---

## 4. 引用同步清单（**改完才允许移动**）

| # | 位置 | 数量 | 处理 |
|---|---|---|---|
| 1 | 代码注释**带 `docs/` 路径** | **8 处** | 逐个改前缀（`knowledge_search.py:343`、`note_chunker.py:9`、`note_service.py:162`、`corpus_spec.py:4`、`corpus_utils.py:28`、`generate_corpus.py:4`、`golden_set.py:4`、`seed_corpus.py:165`） |
| 2a | 代码注释**带 `archive/` 路径**（指向已归档文档） | 6 处 | **不改** —— `archive/` 内部不移动（`eval-model-swap-plan` 4 / `eval-chain-audit` 1 / `eval-golden-set-rebuild-plan` 1） |
| 2b | 代码注释**仅提及文件名**（`eval-plan.md` §2 等） | 10 处 | **不改** —— 无目录前缀，是「指代文档名」不是路径 |
| 3 | 根 `README.md` 链接 | 3 处 | 改 `./docs/xxx.md` → `./docs/guides/xxx.md` |
| 4 | 根 `README.md` 目录树 | `:290-299` | 重画为新结构 |
| 5 | `docs/README.md` | 全量 | 重写 |
| 6 | `modelscope_model.md:76` / `troubleshooting.md:169` | 2 处 | `../README.md` → `../../README.md` |
| 7 | `archive/README.md:4` / `archive/eval-report-*.md:4` | 2 处 | `../README.md` **不变** ✅ |
| 8 | 方案间反引号互引 | 9 处 | 同步文字（不断链，但为准确） |
| 9 | `.workbuddy/memory/MEMORY.md` | 约 6 处 | 更新路径 + **把「21 处」改成脚本口径** |
| 10 | `.workbuddy/memory/2026-09-30.md` | 18 处 | 🔴 **不改** —— append-only 历史日志，改了即篡改 |

---

## 5. 关键设计：索引与体检交给脚本

**参照项目做法**：`02-体检结论.md` 文件头写「由 `node scripts/decision-report.mjs` **自动生成，请勿手改**」—— 这就是「不漂移」的机制。

本项目对应两个脚本产物：

| 产出 | 内容 | 谁生成 |
|---|---|---|
| `docs/README.md` 的**文档表格** | 每份文档的路径 / 状态行 / 行数 / 最后更新 | 脚本扫描头部状态行 |
| `docs/decision-tracking/README.md` 的**待拍板清单** | 从各方案的「待拍板」章节抽标题行 | 脚本扫描章节 |
| **引用完整性体检** | ① 代码注释指向的文档是否存在 ② README 链接是否有效 ③ 已闭环文档是否仍留在活跃区 | 脚本 |
| 🔴 体检脚本本身 | `scripts/docs-health.py`（新建） | — |

**为什么必须脚本化**：README 与 MEMORY 反复手写「21 处」而实测是 **24 处** —— 两份「活的」索引都漂了。这是现成的反面标本。

**脚本落点（待拍板）**：建议 `scripts/docs-health.py`（根级，因为它要同时扫 `backend/` `front/` `docs/`）。

---

## 6. 分批执行（每批独立过门禁、可单独回滚）

| 批 | 做什么 | 边界 |
|---|---|---|
| **0** | `git add` 3 份未跟踪方案 | 纯 git 操作，零风险（**不 add 则 `git mv` 会失败且 `reset` 救不回**） |
| **A** | 建 `guides/` `notes/` `tools/` `decision-tracking/` 目录 + `git mv` 12 份 + 归档 `note-chunking-plan` | 只移动，不改内容 |
| **B** | **同步引用**：8 处代码注释 + 3 处根 README + docs 内部链接 + 目录树 | 与 A 同批做（拆开要反复重改同一处） |
| **C** | 重写 `docs/README.md` 总索引 + 更新 `archive/README.md` + 各文档状态行规范化 | 产出新索引 |
| **D** | 新建 `scripts/docs-health.py` + 固化成 skill `ragnotebook-tdd-workflow` 的文档管理章节 | 新增，不动现有文档 |

**验证（分层，从便宜到贵）**
1. `grep -rn "docs/[a-z-]*\.md"` 全仓 → 应 **0 条断链**
2. `scripts/docs-health.py` 自检 → 全绿
3. `ruff check .` + `pytest tests/ -q` → 沿用 **286 passed**（本轮不动业务代码，仅注释路径）
4. 人工抽查 3 条引用能从代码跳到文件

---

## 7. 风险与回滚

| 风险 | 级别 | 对策 |
|---|---|---|
| 8 处带路径的代码注释断链 | 🔴 高 | **批 B 与批 A 同批完成**；完成即跑 grep 验证 |
| 未跟踪文件 `git mv` 失败 | 🔴 高 | 批 0 先 `git add` |
| docs 内部相对链接断 | 🟡 中 | 全量重写 + 脚本体检 |
| 误改历史日志造成「篡改历史」 | 🟡 中 | 明确：`2026-09-30.md` **不改** |
| 分类归属与用户预期不符 | 🟡 中 | **本轮先拍板映射表**，不先动 |

**回滚**：全部用 `git mv`，回滚 = `git mv` 回原位 + `git checkout` 恢复注释。批 A/B 完成后立即 `git status` 自证。

---

## 8. 待拍板

| | 问题 | 选项 |
|---|---|---|
| **A** | **§3 映射表**是否照此执行？ | A1 照此执行（建议）／ A2 我调整（请指出哪几份） |
| **B** | 是否**新建 `tools/eval-scripts.md`**（评测脚本说明书：7 个入口脚本干什么 / 怎么跑 / 耗时）？ | B1 建（建议，本项目确实缺脚本说明）／ B2 不建，先留空目录 |
| **C** | 是否**归档 `note-chunking-plan.md`**（✅ 已完成）？ | C1 归档（建议，符合维护规则第 3 条）／ C2 暂留 |
| **D** | 体检脚本**落点与范围**？ | D1 `scripts/docs-health.py`，只做「引用完整性」（建议）／ D2 再加「状态行格式校验」／ D3 再加「索引自动生成」 |
| **E** | 是否**同批**把 `eval-plan.md` 的「21 处」等过时数字全部改为脚本口径？ | E1 是（建议）／ E2 只改路径不动数字 |

---

## 9. 不做什么（边界）

- **不动 `archive/` 里现有 10 份文档内容**（只读追溯材料）
- **不动历史日志** `2026-09-30.md`
- **不动任何业务代码**（只改注释里的路径字符串）
- **不合并任何文档** —— 本方案只做「归位」，合并是另一件事（待确认后单独立项）
