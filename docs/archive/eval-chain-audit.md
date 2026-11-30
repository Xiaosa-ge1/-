# 评测链路审计（2026-09-27 · 修正版）

> ⚠️ 修正说明：本文件初版**只读了代码、没读 `docs/` 下的评测方案文档**，
> 导致把方案里早已定义好的口径（异源裁判、Recall@5/MRR/P@1/抗干扰率、标题比对键）
> 当成"新发现的问题"重复报告，并误判了候选样本"未入库"的性质。
> 本版以「**方案已定义 vs 代码已实现**」的对照为主线重写，增量部分单列。

---

## 一、方案文档（此前漏读）

| 文档 | 作用 |
|---|---|
| `eval-plan.md` | **主方案**：两模型职责分离、四层指标口径、五步执行流程、风险表、预算与停止条件 |
| `eval-corpus-generation.md` | 语料生成方法论 + 金标格式 + 三条硬约束 |
| `eval-sample-expansion.md` | 扩样本考点清单（30 → 66 条） |
| `eval-candidates-review.md` | 36 条候选的审核清单（**尚未入库**，待人工过目） |
| `eval-report-2026-09-24.md` | 上一轮结论报告 |

---

## 二、方案已定义 vs 代码已实现

### 已落地 ✅

| 方案条目 | 实现位置 | 核对结果 |
|---|---|---|
| 语料生成：先定骨架 → 分域生成 → 噪声 → 硬自检 | `corpus_spec.py` / `generate_corpus.py` | 骨架含跨域交叉、留白区、长度不均；自检不过关抛错拒绝入库 |
| 金标：从文档反向出题 | `golden_set.py` | `seed=42` 可复现 |
| 比对键用 `ground_truth_title`（非 UUID） | `golden_set.json` | **18 条检索型样本的 gt 与 distractor_titles 全部齐全** |
| Layer 1 工具调用正确性（4 个指标） | `metrics.py` | 口径与方案一致 |
| Layer 3 幻觉引用（确定性判定，不交 LLM） | `find_out_of_range_citations` | 与方案一致，有测试锁死 |
| Layer 3 引用支持率（**裁判必须看正文**，防盲判） | `judge_citations`，snippet 上限 600 字 | 与方案风险表 #2 一致 |
| 来源只认 `ToolMessage` | `trace.py` | 模型自写的 `[n]` 被排除 |
| 执行流程③ 冒烟 | `run_eval --limit N` | 可用 |

### 未落地 ❌（**方案自己已列入"未完成"，不是新问题**）

| 方案条目 | 代码现状 | 出处 |
|---|---|---|
| **裁判换异源 `deepseek-v4.1-flash`** | `judge.py` 仍用 `agent_factory._create_chat_model` → **qwen3-max，同类相判** | `eval-plan.md` §1 + §6「未完成」 |
| **Layer 2 检索质量：Recall@5 / MRR / P@1 / 抗干扰率** | `metrics.py` **无任何检索指标**；比对数据齐备但无消费代码 | `eval-plan.md` §2 + §6「未完成」 |
| **Layer 4 答案正确性**（要点覆盖，simple 不进分母） | 无 | `eval-plan.md` §2 |
| 执行流程② 裁判自检（打印裁判实际看到的 prompt 供人工核对） | 无对应脚本 | `eval-plan.md` §3 |
| distractor 样本扩充（现仅 4 条） | 仍 4 条 | `eval-plan.md` §6 |
| 沉淀型 `create_note` 样本（现 0 条） | 候选里有 3 条，**待审核未入库** | `eval-plan.md` §6 |

**结论：`eval-plan.md` 的质量很高，四层指标口径、风险对策、停止条件都是可执行的。
当前的问题不是"没方案"，而是"方案里的 Layer 2/4 与异源裁判还没写代码"。**

---

## 三、增量发现（方案与报告均未覆盖）

### 🔴 P0 · 阻断：评测账号 `evaluser` 的数据已不存在

09-25 清库重灌时，语料被灌到了 `admin`（`1a73ddbb...`），
`evaluser0000000000000001` 名下 **0 篇笔记**。

而 `run_eval.py` 用 `EVAL_USER_ID` 检索，`eval-report-2026-09-24.md` §2
也以"隔离用户 evaluser：35 篇笔记 + 6 篇知识库文档"为前提。
**现在直接跑评测，前提已经塌了**：

| 指标 | 会变成 | 性质 |
|---|---|---|
| 正确拒答率 | 0% → **100%** | **假变好**（库里真没有，4 条 no_answer 全部"正确拒答"） |
| 检索型 18 条的来源 | 全部为空 | 引用支持率随之崩 |
| 工具选择准确率 | 仍 100% | 不受影响（工具还是被调） |

这是我清库时没意识到评测链路依赖该账号造成的，**属于我引入的问题**。

**恢复方式**（`seed_corpus.py` 默认就灌隔离账号，无需改代码）：

```bash
cd backend && ./.venv/Scripts/python.exe -m eval.seed_corpus
```

与 admin 那份并存不冲突——检索按 `user_id` 隔离，正是隔离设计要的状态。

### 🟠 P1 · 评测没加载 reranker，链路与线上不一致

`ensure_initialized(need_reranker=False)` 是默认值，`run_eval.py` 调用时没传 True
→ 评测全程**不等重排序模型**；而线上 FastAPI 启动会加载它。

证据：`report.json` 的 `meta.init.reranker_ready = false`。

后果：评测链路 ≠ 线上链路，既低估线上效果，也**无法回答「reranker 到底有没有用」**
（`eval-corpus-generation.md` §1 说"reranker 看不出价值（粗排已经够好）"，
但那个判断是在**没开 reranker** 的链路上得到的，不成立）。

修法：`run_eval` 改调 `ensure_initialized(need_reranker=True)`，并对齐线上的 top_k / 阈值参数。

### 🟡 P2 · 报告口径停在 Layer 1/2，与方案的四层结构未对齐

`report.md` 只渲染 Layer 1 + Layer 2(judge)，没有方案 §2 的检索质量层与答案正确性层。
这是上表"未落地"的自然结果，但**读报告的人会以为这就是全部指标**，
建议在报告里显式留出未实现层的占位与说明。

---

## 四、撤回的初版结论

| 初版说法 | 更正 |
|---|---|
| "四重同源 qwen3-max 是结构性问题" | 方案 §1 **已明确要求裁判换 deepseek 并说明理由**；报告 §6 也已如实标注"同模型 = 上界估计"。属**已知未完成**，非新发现 |
| "完全没有检索层指标，检索指标并不存在" | **口径已在 `eval-plan.md` §2 完整定义**，且 `ground_truth_title` / `distractor_titles` 数据齐备，只差代码。准确说法是"未实现"，不是"不存在" |
| "36 条候选从未入库 → 85% 语料未覆盖" | `eval-candidates-review.md` 明确写了"**尚未入库**"，是**刻意等人工过目**的审核环节，不是遗漏 |
| "要算召回必须先把 expected_source_ids 换成标题" | 比对键 `ground_truth_title` **早已就绪（18/18）**，方案 §4 风险表 #5 也早已规定用标题。抓错了字段 |
| "拒答 0% 根因是检索无相关性阈值" | 报告 §3 定位得更准：**双源各自 min-max 归一化 → 每源 top-1 恒为 1.0 → 分数阈值失去绝对意义**，因此"无相关结果"这一状态无法表达 |

---

## 五、建议的下一步（按方案既定顺序）

1. **恢复 `evaluser` 语料**（P0，一条命令）
2. **实现 `eval-plan.md` §2 的 Layer 2 检索指标**（数据已就绪，纯代码）
3. **接通异源裁判 `deepseek-v4.1-flash`**（破"运动员兼裁判"）
4. **评测加载 reranker** 并对齐线上参数（本次增量发现）
5. 审核并入库 36 条候选（覆盖双源检索、`create_note`）
6. 修报告 §5 的两个产品缺陷（取全文失效、双源合并排序）
