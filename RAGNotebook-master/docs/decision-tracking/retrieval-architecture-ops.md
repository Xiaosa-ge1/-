# 切分 / 检索分层改造 · 操作篇

> 状态：🟡 **待放行**（与设计篇同步；上游动机已失效，见下） ｜ 创建：2026-10-05 22:20 ｜ **状态订正：2026-10-26**
> **本篇回答「怎么落地、什么时候测、什么时候停」。为什么这么做见 [`retrieval-architecture-plan.md`](./retrieval-architecture-plan.md)。**
> 测试三级（T0 / T1 / T2）的定义与纪律在**设计篇 §4**，本篇只引用不重复。
>
> ⚠️ **放行前必读（2026-10-26 订正）**：
> ① 上游 `retrieval-regression-plan.md` 已订正为「**改造动机未被证实 → 建议关闭**」
>    ⇒ **不要沿用上游那个已被证伪的归因来论证本方案**；
> ② 但本篇要解决的问题**仍然存在**（「四件事挤在同一个块上，改一个必损另一个」）——
>    它是**架构问题**而非指标问题，当前指标已反超 E 基线，**没有指标层面的压力**去放行；
> ③ 本方案**涉及大规模语料重灌**（父块/子块/元数据三层重建），成本高、周期长 ⇒
>    **不应在没有明确收益预期时启动**；
> ④ 若将来要做：**先重新论证动机**，再按本篇的执行纪律走。

## 🔴 执行纪律（先读）

1. **每一步做完必须停下呈报结果，接到明确放行才进下一步。**（用户 2026-10-05 22:19 定）
2. 每步只允许做一个变量。任何「顺便改一下」都会让这一步的数字失去归因力。
3. 每步的**回归红线**：`cd backend && ./.venv/Scripts/python.exe -m pytest tests/ -q` **不能退**（现基线 **456 passed**），`ruff check app/ eval/ tests/` 全绿。
4. 每步都要能一键回滚；回滚方式写在每步表格里。

---

## Step 1 · 分层内核（纯离线，线上零变化）

| 项 | 内容 |
|---|---|
| **目标** | 引入 Markdown 结构解析 + 父子双层切分，产出带结构的结果 |
| **改哪些文件** | 新增 `app/rag/md_structure.py`；扩展 `app/rag/chunking.py`（新增 `split_parents` / `split_children`）。🔴 **不改 `semantic_merge` 现有契约** |
| **做什么** | ① 解析正文标题树 ② 按标题边界切 parent（上限 400-600）③ parent 内细切 child（150，overlap 10-15%）④ 每项附 `heading_path` / `char_start` / `char_end` / `parent_idx` ⑤ `chunk_note()` 退化为薄封装 |
| **何时测什么** | 🟡 **先写红灯** `tests/test_layered_chunking.py`（设计篇 §4 的四条不变量）→ 实现 → 转绿**（T0，秒级）** → 再跑回归红线 |
| **出口** | 新增测试绿 **且** `test_chunking.py` / `test_note_chunking.py` 全绿 **且** 456 不退 |
| **🛑 停下** | 呈报：四条不变量的通过情况 + 新增测试数 + 父/子块数与平均块长预览（本步不灌库，只跑函数） |
| **回滚** | 删两个新文件即回滚，线上零影响 |

---

## Step 2 · 写入侧接线 + 落独立试验库

| 项 | 内容 |
|---|---|
| **🔴 硬门禁** | **先快照活跃基线**：`backend/data/chromadb`（9.6 MB）→ `data/chromadb_e_snapshot`。**没有快照不许动任何写入代码** |
| **改哪些文件** | `app/services/note_service.py:111-147`（`_write_note_vectors`） |
| **做什么** | ① metadata 增 `parent_id` / `heading_path` / `char_start` / `char_end` ② 另外把 child / parent 两路写入**独立 collection** `notes_child` / `notes_parent`（落 `data/chromadb_cmp`） |
| **🔴 红线** | 线上仍写 `notes_collection`，**`doc_type` 保持 `"note"` 不变** ⇒ 检索行为本步不变（设计篇 §3 问题 2） |
| **如何重灌** | `cleanup --yes` → `seed_corpus`（**只动 evaluser**，不碰 admin）。⚠️ `--reset-reviews` 与灌语料**互斥**，顺序必须先灌再 reset |
| **何时测什么** | **T0** + 回归红线 + 抽查：两新库块数、父/子比例、无损性（T0 四条） |
| **出口** | 两新库块数符合预期 · 兼容路径（`chunk_note`）仍绿 · 456 不退 |
| **🛑 停下** | 呈报：`notes_child` / `notes_parent` / `notes_collection` 三者的块数与平均块长 + 快照位置 |
| **回滚** | 删 `data/chromadb_cmp` 下两库 + `git checkout` 写入侧代码；快照可整体还原 E 库 |

---

## Step 3 · 三方对照 + 拍板检索单元

| 项 | 内容 |
|---|---|
| **前置** | 🔴 **先把对照脚本从 `%TEMP%` 落库**（现在是临时脚本，不可复现）。建议 `backend/eval/compare_libraries.py` + 单测 |
| **三方** | ① `notes_collection`（现成·E：150 + 语义合并）② **`notes_cmp400`（现成·C：纯 400 连续切 / 128 块）** ③ `notes_parent`（Step 2 产出·按标题父块） |
| **不做什么** | ✅ 用户定：**不预先灌 `notes_pure150` 第四库**。先跑完三个，解释不了时再临时提 |
| **怎么切** | 由 `NOTE_RETRIEVE_UNIT` 开关选 collection，默认 `child` |
| **何时测什么** | **T1**：49 条笔记题 × 两套 query（C 轮 / E 轮 `search_attempts[].query`）＋ **8 条 `should_refuse` 负例的最小距离** |
| **出口** | 两套 query **结论同号** **且** 负例拒答边界不恶化 → 才允许改默认值 |
| **🛑 停下** | 呈报三库对照表（进前 5 / 49、平均名次、负例最小距离区间），**并给出是否改 `NOTE_RETRIEVE_UNIT` 默认值的建议**，等你拍板 |
| **回滚** | 默认值不改即可，代码零改动 |

---

## Step 4 · BM25 先建（4a / 4b 必须分开）

🔴 **纪律：这两个子步分别做、分别测、分别呈报。** 同批会变成两个变量，重蹈以往覆辙。

### 4a · `heading_path` 进 BM25 索引

| 项 | 内容 |
|---|---|
| **改哪个文件** | `app/rag/retrievers/hybrid_retriever.py:65-77`（`_get_all_documents` 构造 `Document` 时把 `heading_path` 拼进 `page_content`） |
| **✅ 省钱点** | Step 2 已把 `heading_path` 写进 metadata ⇒ **这里无需重灌** |
| **何时测什么** | **T1**（`BM25_ENABLED` 开关对照）+ `tests/test_bm25_note_search.py` 不退 |
| **出口** | 有增量才保留，否则维持 `BM25_ENABLED=0` |
| **🛑 停下** | 呈报：开关前后 T1 数字 |
| **回滚** | `BM25_ENABLED=0` 即回纯向量 |

### 4b · 修 RRF 退化

| 项 | 内容 |
|---|---|
| **改哪个文件** | `app/rag/knowledge_search.py:526`（`_bm25_note_hits` 的 `exclude_note_ids`）—— 它使两路 key 永不相交 ⇒ RRF 的「共识加分」从不触发 |
| **何时测什么** | **T1**（开关对照）+ 回归红线 |
| **出口** | 有增量才保留，否则回滚该改动 |
| **🛑 停下** | 呈报：修改前后 T1 数字，并给出「两路命中的 note_id **交集大小**」这个可观测指标（修改前恒为 0） |
| **回滚** | 单独 revert 该文件这一处 |

---

## Step 5 · 读取侧接线（返回父块）

| 项 | 内容 |
|---|---|
| **5a 做什么** | **返回父块**：命中的 child → 按 `parent_id` 取 parent 正文当 snippet。改点 `knowledge_search.py:292`（调 `build_source_item` 处）。🔴 **只换返回内容，排序依据不动**（判决实验已证用父块排序无效） |
| **不做什么** | ⚠️ `NOTE_RECALL_EXPANSION` **本轮保持 3 不动**（用户定）· ⚠️ `heading_path` **进 reranker 输入本轮不做** |
| **何时测什么** | **T1**（不得低于改造前）+ `test_knowledge_search.py` / `test_rerank_search.py` 不退 |
| **出口** | T1 不低于改造前 · 456 不退 |
| **🛑 停下** | 呈报：T1 数字 + snippet 长度分布变化（这是本步唯一指望改善的东西） |
| **回滚** | 加 `PARENT_RETURN_ENABLED` 开关，一关即回 |

---

## Step 6 · 阈值重标定 + 全量评测出新基线

| 项 | 内容 |
|---|---|
| **为什么必须标定** | Step 2 / 5 改变了被嵌入的文本（多了 overlap / 换了 parent）⇒ **距离分布变了 ⇒ 1.1 不再自动有效** |
| **6a 顺序** | `calibrate_threshold`（~19 min，`KMP_DUPLICATE_LIB_OK=TRUE`）→ 若最佳区间**仍含 1.1 则不动** |
| **6b 前置检查** | 四项缺一不可：① `probe_quota` ② embedding 出网 ③ 目录可写 ④ **commit 可用 ≥ 6 GB**（加载 reranker 峰值要求） |
| **6c 跑评测** | ~37 min。🔴 **必须 `> logfile 2>&1` 落盘**，不可用 `| tail`；**不能在受限沙箱跑** |
| **何时测什么** | **T2 全量**（本方案唯一一次） |
| **出口** | Recall@5 ≥ **78.69%**（E）**且** 引用支持率 > **68.9%** |
| **🔴 归档纪律** | `report.json` 是「最近一轮」≠ 基线；**归档前先核对数字再标名**（有把 D 当 C 的前科） |
| **🛑 停下** | 呈报全套指标对照表（L1/L2/L3）+ 是否归档为新基线，**并把 Step 5 遗留的候选池覆盖率一并报出** |
| **回滚** | 整体可由 Step 2 的快照还原 |

---

## 附：每步呈报清单（照着给，别自由发挥）

每步停下时至少给出这四项：

1. **改了哪些文件**（带行号）
2. **跑了什么测试**（T0 / T1 / T2 + 回归红线的结果）
3. **数字**：与上一步 / 与 E 基线对照
4. **下一步要不要做**：给建议，但不自行开始
