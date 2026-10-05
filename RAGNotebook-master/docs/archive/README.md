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
| [`retrieval-consolidation-log.md`](./retrieval-consolidation-log.md) | 2026-09-30 | 从 `retrieval-consolidation-plan.md` 剥离：§8 拍板选项原文 + §9 方案自检 + §10.1–§10.5 执行记录与两轮评测 + §11 三轮自检 |
| [`chunking-unify-log.md`](./chunking-unify-log.md) | 2026-09-30 | 从 `chunking-unify-plan.md` 剥离的 §10 方案自检（只读核对 12 处行号 + 4 处修正 + 2 处新增提醒） |
| [`docs-reorg-plan.md`](./docs-reorg-plan.md) | 2026-09-30 | **文档重组方案**（分类即目录）；已执行完毕，留作「当时为什么这么整理」的追溯材料 |

## 已失效（被新方案取代，勿采信其中数字）

| 文档 | 失效日期 | 原因 |
|---|---|---|
| [`eval-report-2026-09-24.md`](./eval-report-2026-09-24.md) | 2026-09-25 | 旧语料 + 旧模型下的评测结论，与现结果不可比 |
| [`eval-candidates-review.md`](./eval-candidates-review.md) | 2026-09-28 | 旧语料候选清单（36 条，命中率 23%），已被定稿金标取代 |
| [`eval-sample-expansion.md`](./eval-sample-expansion.md) | 2026-09-28 | 旧语料的脚本输出快照（66 条），已被金标重建（99 条）取代 |

---

**为什么归档**：这些文档描述的任务已经结束，其中的基线数字、样本量、模型名
**大多已被后续工作取代**。留着会误导（例如 `eval-sample-expansion.md` 写「66 条」，
实际最终是 99 条）。需要追溯当时决策过程时再回来查。
