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
| [`eval-plan.md`](./notes/eval-plan.md) | 🟢 口径有效 / 🟡 数字已更新 | 评测**口径权威源头**（四层指标定义）。⚠️ 被 **12 处 / 7 个文件**的代码注释按**章节号**引用，改内容时别打乱章节编号。2026-11-18 已把样本数 99→114、裁判接入点等就地更正 |
| [`project_develop.md`](./notes/project_develop.md) | 🟡 部分失效 | 项目变迁背景。⚠️ 原文承诺的 `base-rag` / `master` 分支**在远端均不存在**（只有 `main`），已标注，别对外引用 |
| [`project-internals.md`](./notes/project-internals.md) | 🟢 有效（11-18 复核） | **项目内部机制**：环境启动 / 模型配置 / 检索链路 / 向量库 / Agent 链路 / 已知半成品 / 跨模块教训。⚠️ 从 `MEMORY.md` 迁出（该文件超注入上限会被截断），**实现层的事实以本文件为准** |
| [`deadcode-audit.md`](./notes/deadcode-audit.md) | ⚠️ 历史快照（勿当待办） | 2026-09-30 的死代码定义级审计（30 处 / 281 行 + 1 整模块 167 行）。**11-16 已清掉 20 处**，剩余项以 [`deadcode-cleanup-plan.md`](./decision-tracking/deadcode-cleanup-plan.md) 为准 |

| [`work-log-2026-11-28-29.md`](./notes/work-log-2026-11-28-29.md) | 🟢 有效 | 11-28~29 两天的**过程记录与工作方式**（分步自检、指代先确认、「AI 味」的拆解、决策权归用户）。技术结论不在这里，只有「怎么做事」和「做了什么」 |

## ③ [`tools/`](./tools/) · 现行工具说明

| 文档 | 状态 | 作用 |
|---|---|---|
| [`eval-scripts.md`](./tools/eval-scripts.md) | 🟢 有效（11-18 复核） | 评测脚本说明书（**29 个**带 CLI 的入口，其中主链路 10 个 / 专项 6 个 / 探针 13 个）。⚠️ 含一条红线：别用 `golden_set --seed 42` 覆盖现有 114 条金标 |

## ④ [`decision-tracking/`](./decision-tracking/) · 待拍板（唯一入口）

| 文档 | 状态 | 作用 |
|---|---|---|
| [`README.md`](./decision-tracking/README.md) | 🟢 现行 | **决策总览** —— 全部待拍板项一页看完 |
| [`agent-product-plan.md`](./decision-tracking/agent-product-plan.md) | 🟡 P0–P6 已闭环 / **数据表已过期** | Agent 化产品方案。⚠️ 表里的 96.97% / 94.12% / 抗干扰 75.76% 是 99 条旧口径，**11-17 实测为 72.8% / 91.56% / 64.86%**；「max_iterations 5→8」「最多 2 次重试」也已被代码推翻 |
| [`eval-next-steps-plan.md`](./decision-tracking/eval-next-steps-plan.md) | 🟡 批次 11 完成 / 3 项仍开 | 评测后续修正项。⚠️ §0「当前基线」是 **10-26 的历史值**，不要当现状；3d 混合检索（未做）、受控 A/B（未做）、precheck 阈值硬编码（未改）仍是开口 |
| [`model-and-tag-plan.md`](./decision-tracking/model-and-tag-plan.md) | 🟢 **已实施**（11-15） | 标签系统（聚合/归一化/筛选/检索）与自定义对话模型（Base URL + 模型名，切换免重启） |
| [`skill-system-plan.md`](./decision-tracking/skill-system-plan.md) | 🟢 **两期已实施**（11-15） | Agent 技能：清单常驻、正文按需（`app/skills/*.md` + `load_skill_tool`）；二期加用户覆盖层——可改造、可开关、对话框里可手选，仍不开自建 |
| [`review-and-summary-plan.md`](./decision-tracking/review-and-summary-plan.md) | 🟢 **已实施**；11-22 默认全不复习；**11-23 今日足迹 + 提示词可改** | 复习开关与每日总结：默认全不复习、逐篇开关（列表+编辑器）；今日足迹（统计+时间线+写想法按钮）；小结提示词用户可覆盖 |
| [`knowledge-base-plan.md`](./decision-tracking/knowledge-base-plan.md) | 🟢 **已实施**（11-23） | 知识库两列布局 + 文件夹树：文档归属单独两表（不写 Chroma metadata）、删夹不删文档、拖拽归夹；共享/订阅与原文件预览明确不做 |
| [`plan-and-agent-safety-plan.md`](./decision-tracking/plan-and-agent-safety-plan.md) | 🟢 **已实施**（11-27） | 计划页：并发去重（唯一索引）、拖动只改顺序不改时间、去顺延、到点闹钟（无开始时间也能开）；回顾：14 天未打开自动提醒；Agent：轮数/token/时间上限、工具异常 `status=error`、副作用工具 `confirmed`、外部内容 `<untrusted>` |
| [`browser-and-study-plan.md`](./decision-tracking/browser-and-study-plan.md) | 🟢 **已实施**（11-27） | 内置浏览器：**嵌在主窗口里的子窗体** + 左侧可开合历史栏 + 右侧自动隐藏工具条与选区浮条（AI 解读/翻译/记笔记/复制），单气泡互斥；网页正文入知识库（带来源、同址覆盖）；区域截屏存笔记；润色与出题要求由用户在设置/面板自定义 |
| [`deadcode-cleanup-plan.md`](./decision-tracking/deadcode-cleanup-plan.md) | 🟡 **清单待拍板**（10-29） | 死代码处置：A 类可删约 700 行；C 类 14 项看着像死代码但不能删 |
| [`desktop-packaging-plan.md`](./decision-tracking/desktop-packaging-plan.md) | 🟡 **方案待拍板**（10-29） | 桌面打包：数据本地、推理走 API、用户自填 Key；核心代价是换掉本地 reranker |
| [`voice-assistant-plan.md`](./decision-tracking/voice-assistant-plan.md) | 🟢 **V1–V3 已落地**；11-16 唤醒音与断句；**11-25 静默结束 + 意图应答 + 本地记录 + 思考中打断** | 语音输入与碎片记录：唤醒词、流式播报、断网补传；权威章节是 §8（最新 §8.17） |

> 📦 **2026-11-18 归档四份**：`feature-optimization-plan`、`memory-system-plan`、`mcp-browser-plan`、
> `citation-audit` —— 均已闭环，正文移入 [`archive/`](./archive/)；未做完的尾巴移交
> [`notes/project-internals.md`](./notes/project-internals.md) §六。
>
> 📌 **2026-10-26**：原「切分统一 / 检索回退 / 分层架构」三条线一并处置 —— 分别
> 交付完毕、关闭、不做，**正文已删除**，结论留档在
> [`archive/README.md`](./archive/README.md#已作废正文已删除只留处置记录)。

## ⑤ [`archive/`](./archive/) · 已完结（仅追溯）

见 [`archive/README.md`](./archive/README.md) —— 每份一句话结论 + 闭环 / 失效日期。

---

## 结果产物（不在本目录）

- 评测报告：`backend/eval/report.md` / `report.json`（**最近一轮 = 2026-11-17 20:57，114 条**）。
  它才是「当前数字」的唯一出处；历史基线 **E**（78.69%）在
  `backend/eval/_history/report.E-newchunk-baseline.*`，旧基线 **C**（400 粒度）在
  `report.C-baseline-before-bm25.*` —— 两者都**不是**活跃基线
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
   ⚠️ **历史教训**：本规则原来写「代码注释 **21 处**」，后来写「**24 处**」，
   2026-11-18 实测已是 **37 处 / 涉及 10 份** —— 手写的数字必然漂移，**只脚本口径可信**。
6. **一律 `git mv`**；移动前先确认文件已被跟踪（`git ls-files docs/`），
   **未跟踪的先 `git add`** —— 未跟踪文件没有版本历史，移错 / 删错 `git reset` 救不回来。
