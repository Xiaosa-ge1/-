# 评测脚本说明书

> 状态：🟢 现行 ｜ 最后更新：2026-09-30 ｜ 位置：全部在 `backend/eval/`
> **7 个有 CLI 的入口脚本** + 8 个被调用的模块。
> ⚠️ 命令都在 `backend/` 目录下、用项目 venv 执行（`./.venv/Scripts/python.exe`）。

---

## 1. 一次完整评测的链路

```
generate_corpus      造语料（一次性，已定稿，通常不用重跑）
   ↓
golden_set           从语料反向出题 → 99 条金标（一次性）
expand_golden_set    扩样本 30 → 99（一次性）
   ↓
probe_quota          对话模型配额探活（🔴 每次长跑前必做）
   ↓
cleanup              清评测账号（默认只删 evaluser）
   ↓
seed_corpus          灌语料（走项目自己的写入路径）
   ↓
run_eval             逐条走真实 Agent → report.md / report.json
   ↓
post_cleanup         删掉样本真实创建的笔记（run_eval 内部自动调）
```

---

## 2. 入口脚本（7 个）

| 脚本 | 干什么 | 怎么跑 | 耗时 |
|---|---|---|---|
| `generate_corpus.py` | 按方法论生成评测语料：骨架 → 分主题域生成 → 注入噪声 → 自检（不合格直接报错拒绝入库） | `python -m eval.generate_corpus` | 一次性，分钟级 |
| `golden_set.py` | 从语料**反向出题**生成金标（当前 99 条，seed 42） | `python -m eval.golden_set --seed 42` | 一次性，分钟级 |
| `expand_golden_set.py` | 扩样本：把金标从 30 条扩到覆盖全语料 | `python -m eval.expand_golden_set --plan` / `--generate` / `--write` | 一次性 |
| `probe_quota.py` | 对话模型配额探活（🔴 长跑前置；曾跑一半 403） | `python -m eval.probe_quota --model qwen3.8-flash` | 秒级 |
| `cleanup.py` | 按账号精确清理（默认只删评测隔离账号 `evaluser`） | `python -m eval.cleanup --yes` | 秒级 |
| `seed_corpus.py` | 灌语料：笔记走 `note_service.create_note`、知识库走项目上传路径 | `python -m eval.seed_corpus`（另有 `--list-users` / `--reset-reviews`） | 分钟级 |
| `run_eval.py` | **主入口**：逐条走真实 Agent（真模型 / 真检索 / 真工具），捕获轨迹后算指标 | `python -m eval.run_eval`（`--limit N` 可抽跑） | **≈37 min / 99 条**（实测） |

> 除 `run_eval` 为实测值外，其余耗时为**量级估计**，未逐项计时。

---

## 3. 模块（被调用，无 CLI）

| 文件 | 作用 |
|---|---|
| `corpus_spec.py` | 语料骨架定义（主题域 / 概念 / 配比） |
| `corpus_utils.py` | 语料工具函数（长度分档等） |
| `golden_quality.py` | **金标质量闸门**纯函数（词汇重合度 / 独有 bigram 抽样过滤），被两个出题脚本共用 |
| `judge.py` | 裁判（与生产模型**异源**，默认 `deepseek-v4.1-flash`）；`attach_full_text()` 给裁判喂全文 |
| `metrics.py` | 四层指标计算（口径权威见 `docs/notes/eval-plan.md` §2） |
| `trace.py` | 轨迹捕获（工具调用 / 检索来源 / 引用） |
| `post_cleanup.py` | 从轨迹里 `create_note_tool` 的 `- ID: xxx` **定点删**样本笔记（不用全量 `cleanup`，那会删掉 49 篇语料） |
| `bootstrap.py` | 路径 / 环境引导 |

---

## 4. 结果产物

| 产物 | 位置 | 说明 |
|---|---|---|
| 当前基线报告 | `backend/eval/report.md` / `report.json` | 基线 **C**（笔记分块 + 重排） |
| 历史备份 | `backend/eval/_history/` | A / B / C 三代基线报告、旧金标、作废语料快照 |

**基线 A / B / C 的含义与对比口径**见 `docs/archive/eval-next-steps-log.md` §6.5 / §8 / §9。

---

## 5. 两个易踩的坑

1. **`cleanup` 只数条数 → 「计数还原 ≠ 状态还原」**：`mark_reviewed` 会改复习状态，
   跑完一轮后下轮 `q_064` / `q_065` 必失败。故 `seed_corpus --reset-reviews`
   （upsert 重置）已并入 `run_eval` **跑前自动执行**，并写 `meta.review_reset` 自证。
2. **冒烟输入必须与真实链路同源**：用金标原始问句直接打检索 → 6/8 非空（**假红灯**），
   因为线上先过 Agent 查询改写。照搬原始问句做冒烟会误判。
