# 评测脚本说明书

> 状态：🟢 现行（2026-11-18 复核）｜ 位置：全部在 `backend/eval/`
> **29 个带 CLI 的入口** + **15 个被调用的模块**（共 44 个 .py）。
> 其中**主链路只有 10 个**（见 §2.1），其余是探针与专项工具（§2.2 / §2.3）——
> 不要以为每个脚本都要跑一遍。
> ⚠️ 命令都在 `backend/` 目录下、用项目 venv 执行（`./.venv/Scripts/python.exe`）。

---

## 1. 一次完整评测的链路

```
generate_corpus      造语料（一次性，已定稿，通常不用重跑）
   ↓
golden_set           从语料反向出题 → 99 条 (v1)
expand_golden_set    扩样本 30 → 99（一次性，v1 收口）
gen_tool_samples     补工具覆盖样本 → +15 条，全量 **114 条**（v2，2026-11-16）
   ↓
probe_quota          对话模型配额探活（⚠️ 只探 CHAT，不探裁判）
   ↓
precheck             开跑前置检查：内存 / 裁判额度（真实探活）/ MySQL+Redis
                     🔴 run_eval 已内置自动调用，不通过直接拒绝启动
   ↓
cleanup              清评测账号（默认只删 evaluser）
   ↓
seed_corpus          灌语料（走项目自己的写入路径）
   ↓
calibrate_threshold   标定距离阈值 🔴 改切分 / 换 embedding 后必做
   ↓
run_eval             逐条走真实 Agent → report.md / report.json
   ↓
post_cleanup         删掉样本真实创建的笔记（run_eval 内部自动调）
```

> 🔴 **红线：不要为了「重跑出题」执行 `golden_set --seed 42`。**
> 它会把 `eval/golden_set.json` **覆盖成 99 条 v1**，丢掉 v2 的 15 条工具样本和
> `golden_set.meta.json` 里的两次修订记录（`golden_set.py:617-621` 直接写盘，无备份）。
> 要重跑先 `cp eval/golden_set.json eval/_history/golden_set.<日期>.json`。

---

## 2. 入口脚本（29 个，分三档看）

### 2.1 主链路（10 个，日常只碰这些）

| 脚本 | 干什么 | 怎么跑 | 耗时 |
|---|---|---|---|
| `generate_corpus.py` | 按方法论生成评测语料：骨架 → 分主题域生成 → 注入噪声 → 自检（不合格直接报错拒绝入库） | `python -m eval.generate_corpus` | 一次性，分钟级 |
| `golden_set.py` | 从语料**反向出题**生成金标 v1（99 条，seed 42）⚠️ 会覆盖现有 114 条，见 §1 红线 | `python -m eval.golden_set --seed 42` | 一次性，分钟级 |
| `expand_golden_set.py` | 扩样本：把金标从 30 条扩到覆盖全语料（v1 收口在 99） | `python -m eval.expand_golden_set --plan` / `--generate` / `--write` | 一次性 |
| `gen_tool_samples.py` | 生成**工具覆盖候选**（v2 那 15 条从这来），人工筛选后入金标 | `python -m eval.gen_tool_samples` | 一次性 |
| `probe_quota.py` | 对话模型配额探活（⚠️ **只探 CHAT**，探不到裁判） | `python -m eval.probe_quota --model deepseek-ai/DeepSeek-V4.1-Flash` | 秒级 |
| `precheck.py` | 🔴 **开跑前置检查**：内存（物理 ≥3.5GB **且** commit 可用 ≥6GB）/ MySQL+Redis 端口 / **重排探活**（真打一次 `/v1/rerank`，防 401 静默降级）/ 裁判额度（**真实打一发 `JUDGE_*`**）。不通过即拒绝开跑 | `python -m eval.precheck`（`--skip-judge` / `--skip-memory` / `--skip-rerank` 可分别跳过；**`--rejudge` 自动跳过内存与重排**） | 秒级 |
| `cleanup.py` | 按账号精确清理（默认只删评测隔离账号 `evaluser`） | `python -m eval.cleanup --yes` | 秒级 |
| `seed_corpus.py` | 灌语料：笔记走 `note_service.create_note`、知识库走项目上传路径。⚠️ **串行灌 + 逐篇等向量排空 + 「每篇必须有向量」自检** —— 向量化是后台任务，灌完就退出会只落一半 | `python -m eval.seed_corpus`（另有 `--list-users` / `--reset-reviews`；账号可用 `EVAL_USER_ID` 环境变量覆盖） | **≈10 min / 49 篇**（实测 11-28，受 embedding 限流约束） |
| `calibrate_threshold.py` | 🔴 **标定距离阈值**：跑真实 Agent 拿它改写后的 query，取**原始距离**（绕阈值过滤），输出正例/负例两组分布与建议阈值。**改切分或换 embedding 模型后必做** | `KMP_DUPLICATE_LIB_OK=TRUE ./.venv/Scripts/python.exe -u -m eval.calibrate_threshold --dump`（`--limit N` = 正负例**各**取 N 条） | **≈19 min / 69 条**（实测 10-04） |
| `run_eval.py` | **主入口**：逐条走真实 Agent（真模型 / 真检索 / 真工具），捕获轨迹后算指标。**内置**：开跑前置检查 → 金标↔库一致性校验 → 旧报告自动归档 → 裁判健康度。⚠️ **内部用 `create_agent(streaming=False)`**（主动选择：评测不关心中间流，且少一层变量）。历史上曾被流式 usage 膨胀逼着关，该问题已在 `app/utils/stream_usage.py` 根治 | `python -m eval.run_eval`（`--limit N` = 正负例**各**取 N 条）/ `--rejudge`（复用轨迹只重算 L2/L3） | **≈23 min / 114 条**（实测 2026-11-28，DeepSeek 非流式；含裁判判定） |

### 2.2 专项工具（6 个，按需跑）

`build_focus_map.py`（要点映射）· `build_key_points.py`（Layer 4 要点库）·
`memory_eval.py` / `memory_llm_eval.py`（记忆机制 / 模型级评测）·
`compare_libraries.py`（两套库对比）· `controlled_retrieval.py`（受控检索冒烟，无 argparse）

### 2.3 探针（13 个，一次性诊断，结论**不进基线**）

`probe_ambiguous_gold` · `probe_bm25_admission` · `probe_bm25_overlap` ·
`probe_citation_mapping` · `probe_determinism_long` · `probe_evidence_expansion` ·
`probe_gold_quality` · `probe_layer4_judge_bias` · `probe_layer4_prompt` ·
`probe_merge_strategy` · `probe_rerank_degradation` · `probe_retrieval_trace` · `probe_vector_space`

> ⚠️ 探针的输出**只能当线索**，不能当结论写进决策：样本量小、口径与主链路不同。
> 2026-10-26 那批 BM25 结论就是探针推出来的，后来被判定不可信并删除（见 archive/README）。

> 除 `run_eval` / `calibrate_threshold` 为实测值外，其余耗时为**量级估计**，未逐项计时。

---

## 3. 模块（15 个，被调用，无 CLI）

| 文件 | 作用 |
|---|---|
| `corpus_spec.py` | 语料骨架定义（主题域 / 概念 / 配比） |
| `corpus_utils.py` | 语料工具函数（长度分档等） |
| `golden_quality.py` | **金标质量闸门**纯函数（工具存在性 / 语义一致 / 新样本必须写理由），被出题与校验脚本共用 |
| `judge.py` | 裁判（与生产模型**异源**，`qwen3.8-flash` @ **阿里云 maas**，2026-11-28 起；此前是 DeepSeek @ SiliconFlow，两个角色对调过）；`attach_full_text()` 给裁判喂全文 |
| `metrics.py` | 四层指标计算（口径权威见 `docs/notes/eval-plan.md` §2） |
| `trace.py` | 轨迹捕获（工具调用 / 检索来源 / 引用 / token） |
| `timing.py` | 耗时分解（ttft / llm / tools / overhead），只读回调、不改主链路 |
| `post_cleanup.py` | 从轨迹里 `create_note_tool` 的 `- ID: xxx` **定点删**样本笔记（不用全量 `cleanup`，那会删掉 49 篇语料） |
| `bootstrap.py` | 路径 / 环境引导 |
| `sampling.py` | **金标抽样**（`sample_by_kind` 正负例各取 N 条 + `assert_both_kinds` 缺任一类即抛）——`calibrate_threshold` 与 `run_eval` 共用，根治「取前 N 条把尾部负例丢掉」 |
| `report_io.py` | 报告落盘辅助：`archive_report()`（写前自动归档旧报告到 `_history/`）+ `config_fingerprint()`（记录切分参数 / 重排开关） |
| `key_points.py` / `focus_points.py` | Layer 4 要点与关注点的数据结构 / 生成辅助 |
| `probe_determinism.py` | 确定性探针的公共实现（`probe_determinism_long` 走它） |
| `__init__.py` | 包标记 |

---

## 4. 结果产物

| 产物 | 位置 | 说明 |
|---|---|---|
| 最近一轮报告 | `backend/eval/report.md` / `report.json` | 现为 **2026-11-17 20:57 那一轮**（114 条）。⚠️ 每次写前**自动归档**旧报告到 `_history/`，不再覆盖即丢失 |
| 活跃基线 + 历史备份 | `backend/eval/_history/` | **当前基线 = 11-17 这轮**：工具 **72.8%**（83/114）/ 拒答 **8/8** / Recall@5 **86.9%**（53/61）/ MRR **0.642** / P@1 约 **50.8%** / 抗干扰 **64.86%** / 全文支持率 **91.56%**（141/154）/ Layer4 要点覆盖 70.8%。历史基线 **E**（新切分首轮）= `report.E-newchunk-baseline.*`（78.69% / 0.6062 / 47.54% / 拒答 4-8 / 68.9%），**已不是活跃基线**；旧基线 C（400 粒度）= `report.C-baseline-before-bm25.*` |

**报告新增字段**：`judge_health`（裁判失败率 >20% 标「L3 不可信」）· `meta.config`（配置指纹）·
`meta.golden_consistency`（金标标题在库里的覆盖率）· `failure.type`（失败归因）· `tokens`（多轮累计）·
`latency_detail`（ttft / llm / tools）。

**基线 A / B / C 的含义与对比口径**见 `docs/archive/eval-next-steps-log.md` §6.5 / §8 / §9。
⚠️ 旧版此处写「E 轮与 C 的差异归因见 `chunking-unify-log.md`」——**那句是错的**：
该文件只有 39 行，没有任何 E/C 归因内容，已于 2026-11-18 改为指向 `eval-next-steps-log.md`。

---

## 5. 四个易踩的坑

1. **`cleanup` 只数条数 → 「计数还原 ≠ 状态还原」**：`mark_reviewed` 会改复习状态，
   跑完一轮后下轮 `q_064` / `q_065` 必失败。故 `seed_corpus --reset-reviews`
   （upsert 重置）已并入 `run_eval` **跑前自动执行**，并写 `meta.review_reset` 自证。
2. **冒烟输入必须与真实链路同源**：用金标原始问句直接打检索 → 6/8 非空（**假红灯**），
   因为线上先过 Agent 查询改写。照搬原始问句做冒烟会误判。
3. 🔴 **抽样的负例会「静默消失」**（2026-10-04 连踩两次）：
   `should_refuse` 的 8 条在 `golden_set.json` 里集中在**数组尾部**（q_074~q_081），
   所以①「取前 N 条」②在已抽样结果上再切一刀 —— 两种写法都会把负例全丢掉，
   **且不报错**，只表现为「负例组无数据」。
   已修：抽样统一走 **`eval/sampling.py`**（`sample_by_kind` 按类别各取 N 条 +
   `assert_both_kinds` 缺负例**直接抛异常**），`calibrate_threshold` 与 `run_eval` 共用同一套。
   **判据**：跑完先看报告里两类样本是否都在，再看阈值结论。
4. 🔴🔴 **前置条件不查 = 白跑**（2026-10-05，加起来白等一个多小时）：
   - **内存不足** → 加载 reranker 崩：原生路径报 `OSError 1455 页面文件太小`，
     走 `CrossEncoder` 则被 C++ 层吞成 **Segmentation fault（退出码 139）**。
     实测物理可用 2.0GB / commit 可用 4.2GB 时必崩（加载 2.27GB 模型峰值要 6~8GB commit）。
   - **裁判额度耗尽** → 跑完才发现 L3 全是废数据（实测 111 次 `402 Insufficient Balance`，
     片段口径只判了 49/99）。⚠️ **`probe_quota` 只探 CHAT**，而裁判走的是**另一个端点**
     （CHAT @ maas 网关 / JUDGE @ **SiliconFlow**）→ **探到 200 不代表裁判有额度**。
   已修：新增 **`eval/precheck.py`**，`run_eval` 启动时自动跑（内存 / 裁判真实探活 / MySQL+Redis），
   不通过**直接拒绝启动**；报告新增 `judge_health`（失败率 >20% 标「L3 不可信」）。
