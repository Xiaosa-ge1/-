# 归档文档索引

> 本目录存放**已闭环 / 已失效**的文档，**只读，不再更新**。
> 当前有效的文档见 [`../README.md`](../README.md)。
>
> 归档时间：2026-09-30（两轮）。第一轮：docs/ 根目录从混放收敛；
> 第二轮：docs/ 改为**五分类目录结构**（见 [`docs-reorg-plan.md`](./docs-reorg-plan.md)）。
> ⚠️ 本目录内的引用**不随文档移动而更新**，它们是「当时的事实」，改了就是篡改历史。

## 已闭环（任务完成，仅作追溯）

| 文档 | 闭环日期 | 一句话结论 |
|---|---|---|
| [`agent-optimization-report.md`](./agent-optimization-report.md) | 2026-09-24 | Agent 化改造实施终版：结构改造 / 工具集 / 中间件 / 溯源 / 沉淀五项全落地，72 passed |
| [`agent-refactor-tdd-plan.md`](./agent-refactor-tdd-plan.md) | 2026-09-24 | Agent 化 TDD 实施计划，P0–P6 全部完成 |
| [`eval-chain-audit.md`](./eval-chain-audit.md) | 2026-09-27 | 评测链路审计；其 P0「evaluser 数据不存在」已解决、P1「未加载 reranker」已修。⚠️ **代码 1 处注释引用本文** |
| [`eval-model-swap-plan.md`](./eval-model-swap-plan.md) | 2026-09-29 | 换模型 + 语料重建 + 样本扩容；§8 决策确认全部 ✅。⚠️ **代码 4 处注释引用本文** |
| [`eval-golden-set-rebuild-plan.md`](./eval-golden-set-rebuild-plan.md) | 2026-09-29 | 金标重建 + Layer 2 检索指标（Step 6/7）；实产 99 条。⚠️ **代码 1 处注释引用本文** |
| [`eval-next-steps-log.md`](./eval-next-steps-log.md) | 2026-09-30 | 从 `eval-next-steps-plan.md` 剥离的执行记录与自检（原 §5–§7）+ 已完成项细则（§0 / §1 / 项 1 / 项 2 / 项 3 实现要点 / 项 5）。含基线 A/B/C 对比 |
| [`note-chunking-plan.md`](./note-chunking-plan.md) | 2026-09-30 | 笔记分块（3c）实施细化方案；Recall@5 73.8% → 82.0%。⚠️ **代码 2 处注释引用本文** |
| [`chunking-unify-log.md`](./chunking-unify-log.md) | 2026-09-30 | 从 `chunking-unify-plan.md` 剥离的 §10 方案自检（只读核对 12 处行号 + 4 处修正 + 2 处新增提醒） |
| [`docs-reorg-plan.md`](./docs-reorg-plan.md) | 2026-09-30 | **文档重组方案**（分类即目录）；已执行完毕，留作「当时为什么这么整理」的追溯材料 |

## 已失效（被新方案取代，勿采信其中数字）

| 文档 | 失效日期 | 原因 |
|---|---|---|
| [`eval-report-2026-09-24.md`](./eval-report-2026-09-24.md) | 2026-09-25 | 旧语料 + 旧模型下的评测结论，与现结果不可比 |
| [`eval-candidates-review.md`](./eval-candidates-review.md) | 2026-09-28 | 旧语料候选清单（36 条，命中率 23%），已被定稿金标取代 |
| [`eval-sample-expansion.md`](./eval-sample-expansion.md) | 2026-09-28 | 旧语料的脚本输出快照（66 条），已被金标重建（99 条）取代 |

## 已作废（正文已删除，只留处置记录）

> 2026-10-26 与 2026-11-17 处置。这些线**没有做完就停了**（或结论不采信），所以不算「已闭环」，
> 正文也不再保留（避免被后来的自己当成待办捡起来，或把旧结论当成事实）。要追溯原文见
> git 历史，最后一份版本在处置日之前。

| 线 | 涉及文档（已删） | 处置 | 一句话理由 |
|---|---|---|---|
| 切分统一 | `chunking-unify-plan.md`、`semantic-chunking-plan.md` | ✅ 交付完毕 | 公共内核 `chunking.py` 已上线（细切 150 → 0.65 粘回 → 上限笔记 400 / 知识库 1000），参数全部实测过。**它不是待办，是已完成** —— 删的是「方案壳子」，代码与测试都在 |
| 检索回退 | `retrieval-regression-plan.md` | 🔴 关闭 | 要修的「E 相对 C 的回退」**从未被证实**：Agent 会改写重试直到检索到东西 ⇒ query 与库不独立，「换库对照」分离不出库的效应。且当前指标已全面反超 E 基线（Recall@5 81.97% vs 78.69%、拒答 100% vs 50%、MRR 0.652 vs 0.606、引用支持率 86.88% vs 68.9%）⇒ **修一个不存在的问题** |
| 分层架构 | `retrieval-architecture-plan.md`、`retrieval-architecture-ops.md` | 🟡 不做 | 上游动机已失效；唯一可能对上当前缺口的卖点是「父块当答案证据」，但 2026-10-26 的编号归因表明**缺口不在证据长度**（编号连续的样本引用支持率已 92.00%，其中 medium 92.9% / multi_source 97.1%）⇒ 治不了那 5–6pt，却要付全量重灌的代价 |
| 检索关键词通道（BM25） | `retrieval-consolidation-plan.md`、`retrieval-consolidation-log.md` | 🟡 结论作废 | **2026-11-17 用户判定：这条线此前的结论不采信，正文已删。** 机制仍在代码里（`BM25_ENABLED`，**默认关**）。重做前必须重新论证，**不要引用旧结论** |

⚠️ **将来若想重做分层架构**：不要沿用「修回退」这个动机，它已被证伪。要重新论证，
并先读本条 —— 它当时的三个产物（父块 / 子块 / 元数据）里，`md_structure.py` 与
`test_layered_chunking.py` **代码仍在**（Step 1 已落地、未接线），只是没有采用。

---

**为什么归档**：这些文档描述的任务已经结束，其中的基线数字、样本量、模型名
**大多已被后续工作取代**。留着会误导（例如 `eval-sample-expansion.md` 写「66 条」，
实际最终是 99 条）。需要追溯当时决策过程时再回来查。
