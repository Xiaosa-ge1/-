# 云笔迹 · 文档地图

> **分类即目录** —— 看目录就知道属于哪一类，不用读内容判断。
> 已闭环 / 已失效的文档在 [`archive/`](./archive/)（只读追溯）。
> 维护规则见文末 —— **改文档前先读，尤其是第 5 条。**

## 五分类（怎么用）

| 目录 | 一句话 | 什么时候读 |
|---|---|---|
| [`guides/`](./guides/) | 现行指南 | 干活前该读，**照着做** |
| [`notes/`](./notes/) | 结论与现状 | 读过就够，**不用照着做**，但结论有效 |
| [`tools/`](./tools/) | 现行工具说明 | 要用某个脚本时 |
| [`decision-tracking/`](./decision-tracking/) | 待拍板与进行中的方案 | 想知道**现在有什么要定** |
| [`archive/`](./archive/) | 已完结 | **仅追溯**，别当待办 |

---

## ① [`guides/`](./guides/) · 现行指南（照着做）

| 文档 | 状态 | 作用 |
|---|---|---|
| [`eval-corpus-generation.md`](./guides/eval-corpus-generation.md) | 🟢 有效 | 语料生成的**方法论**（五条原则、反向出题、自检红线） |
| [`modelscope_model.md`](./guides/modelscope_model.md) | 🟢 有效 | 模型下载与配置（根 README 引用） |
| [`troubleshooting.md`](./guides/troubleshooting.md) | 🟢 有效 | 故障排除（根 README 引用） |

## ② [`notes/`](./notes/) · 结论与现状（读过就够）

| 文档 | 状态 | 作用 |
|---|---|---|
| [`eval-plan.md`](./notes/eval-plan.md) | 🟢 有效 | 评测**口径权威源头**（四层指标定义）。⚠️ 被 10 处代码注释按**章节号**引用，改内容时别打乱章节编号 |
| [`project_develop.md`](./notes/project_develop.md) | 🟢 有效 | 项目变迁背景（阶段一「纯 RAG 对话服务」→ 阶段二 Agent） |
| [`project-internals.md`](./notes/project-internals.md) | 🟢 有效 | **项目内部机制**：环境启动 / 模型配置 / 检索链路 / 向量库 / Agent 链路 / 已知半成品 / 跨模块教训。⚠️ 从 `MEMORY.md` 迁出（该文件超注入上限会被截断），**实现层的事实以本文件为准** |
| [`deadcode-audit.md`](./notes/deadcode-audit.md) | ✅ 审计完成 | **死代码审计**：30 处定义 / 281 行 + 1 个整模块 / 167 行（≈448 行，4.5%）；归因 **100% 原项目遗留，本轮新增 0**。⚠️ 处置口径待拍板 |
| [`citation-audit.md`](./notes/citation-audit.md) | ✅ 缺口已闭合 | **29 条不支持引用逐条核对 + 修复**：0 条是模型编造；17 条是引用账本缺陷（详情全文未入清单 / 编号不唯一）、7 条判定不稳定、5 条口径问题。裁判按 `index` 合并候选后 86.88% → **94.12%**（同轨迹重判，两次一致） |

## ③ [`tools/`](./tools/) · 现行工具说明

| 文档 | 状态 | 作用 |
|---|---|---|
| [`eval-scripts.md`](./tools/eval-scripts.md) | 🟢 有效 | 评测脚本说明书（9 个入口脚本干什么 / 怎么跑 / 耗时） |

## ④ [`decision-tracking/`](./decision-tracking/) · 待拍板（唯一入口）

| 文档 | 状态 | 作用 |
|---|---|---|
| [`README.md`](./decision-tracking/README.md) | 🟢 现行 | **决策总览** —— 全部待拍板项一页看完 |
| [`agent-product-plan.md`](./decision-tracking/agent-product-plan.md) | ✅ P6 **7/7 达标** | Agent 化产品方案（P0–P6 全部闭环；引用支持率 94.12%） |
| [`eval-next-steps-plan.md`](./decision-tracking/eval-next-steps-plan.md) | ✅ 批次 11 完成 | 评测后续修正项（全部 11 个批次已闭环） |
| [`retrieval-consolidation-plan.md`](./decision-tracking/retrieval-consolidation-plan.md) | ✅ 已验完 → **判定不合并** | 检索能力收编与长文链路退役（过程见 `archive/retrieval-consolidation-log.md`） |
| [`model-and-tag-plan.md`](./decision-tracking/model-and-tag-plan.md) | 🟢 **已实施**（11-15） | 标签系统（聚合/归一化/筛选/检索）与自定义对话模型（Base URL + 模型名，切换免重启） |
| [`skill-system-plan.md`](./decision-tracking/skill-system-plan.md) | 🟢 **两期已实施**（11-15） | Agent 技能：清单常驻、正文按需（`app/skills/*.md` + `load_skill_tool`）；二期加用户覆盖层——可改造、可开关、对话框里可手选，仍不开自建 |
| [`mcp-browser-plan.md`](./decision-tracking/mcp-browser-plan.md) | 🟢 **已实施**（11-15） | MCP 第一层：浏览器读网页。只放行 1 个工具（官方 25 个、schema 22238 字符 → 1386，省 94%）；进程由后端自管，就绪前不注入工具与提示词 |
| [`memory-system-plan.md`](./decision-tracking/memory-system-plan.md) | 🟢 **已实施并评测**（11-12） | Agent 记忆：四层 L0–L3、`purpose`/`trust_level`/双时态、3 个工具、设置页面板；审计不落库 |
| [`review-and-summary-plan.md`](./decision-tracking/review-and-summary-plan.md) | 🟢 **已实施**；11-12 月历与每日文本 | 复习开关与每日总结：按分类/标签/关键词的用户级默认规则、`review_logs` 流水、月历热力图 |
| [`feature-optimization-plan.md`](./decision-tracking/feature-optimization-plan.md) | 🟢 **批次 1、2 已完成**（11-07） | 功能层优化：今日回顾可用性、计划模块（`plan_rules` 重复计划、拖动排程）、Agent 工具能力 |
| [`deadcode-cleanup-plan.md`](./decision-tracking/deadcode-cleanup-plan.md) | 🟡 **清单待拍板**（10-29） | 死代码处置：A 类可删约 700 行；C 类 14 项看着像死代码但不能删 |
| [`desktop-packaging-plan.md`](./decision-tracking/desktop-packaging-plan.md) | 🟡 **方案待拍板**（10-29） | 桌面打包：数据本地、推理走 API、用户自填 Key；核心代价是换掉本地 reranker |
| [`voice-assistant-plan.md`](./decision-tracking/voice-assistant-plan.md) | 🟢 **V1–V3 已落地**（11-09） | 语音输入与碎片记录：唤醒词、流式播报、断网补传；权威章节是 §8 |

> 📌 **2026-10-26**：原「切分统一 / 检索回退 / 分层架构」三条线一并处置 —— 分别
> 交付完毕、关闭、不做，**正文已删除**，结论留档在
> [`archive/README.md`](./archive/README.md#已作废正文已删除只留结论)。

## ⑤ [`archive/`](./archive/) · 已完结（仅追溯）

见 [`archive/README.md`](./archive/README.md) —— 每份一句话结论 + 闭环 / 失效日期。

---

## 结果产物（不在本目录）

- 评测报告：`backend/eval/report.md` / `report.json`（**最近一轮 E**；活跃基线 **E** 的备份在
  `backend/eval/_history/report.E-newchunk-baseline.*`；旧基线 **C**（400 粒度）在 `report.C-baseline-before-bm25.*`）
- 历史产物（备份、旧金标、作废报告）：`backend/eval/_history/`

---

## 维护规则

1. **一份文档一个主题**，禁止同一件事占两份文档（反面案例：`agent-product-plan.md`
   与已归档的 `agent-optimization-report.md` 曾大面积重叠）。
2. **活文档头部必须有状态行**：
   `状态：进行中 / 已闭环 ｜ 最后更新：YYYY-MM-DD ｜ 下一步：xxx`。
3. **任务闭环后当场归档**：状态改「已闭环」→ 移入 `archive/` → 在 `archive/README.md`
   补一行结论。失效文档则移入并在文件头部加 `⚠️ 已失效` 标注。
4. **方案与执行记录分离**：同一份文档出现 3 个以上「执行记录 / 自检」章节就拆分，
   方案留 `decision-tracking/`、记录剥成 `xxx-log.md` 进 `archive/`。
5. 🔴 **移动 / 改名文档前必须先跑体检脚本**，**别再手写引用数**：
   ```
   python scripts/docs-health.py
   ```
   它会扫出**代码注释 / README 链接 / docs 内部相对链接**里所有指向不存在文档的引用；
   移动前记下、移动后复跑确认归零。
   ⚠️ **历史教训**：本规则原来写「代码注释 **21 处**」，实测已漂到 **24 处** ——
   手写的数字必然漂移，**只脚本口径可信**。
6. **一律 `git mv`**；移动前先确认文件已被跟踪（`git ls-files docs/`），
   **未跟踪的先 `git add`** —— 未跟踪文件没有版本历史，移错 / 删错 `git reset` 救不回来。
