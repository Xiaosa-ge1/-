# 切分内核统一 · 实施细化方案

> 状态：✅ **已完成**（状态标签原写「待拍板」，是**过期标签**） ｜ 创建：2026-09-30 ｜ **重建：2026-10-04**（以 `semantic-chunking-plan.md` 为最终形态标准重写） ｜ **状态订正：2026-10-26**
> 上游：`semantic-chunking-plan.md`（✅ 已拍板：两侧都接 / 粒度 150 / 阈值 0.65 / 上限 400·1000）
> 方案自检记录（只读核对 + 4 处修正 + 2 处新增提醒）见 [`../archive/chunking-unify-log.md`](../archive/chunking-unify-log.md)。
>
> ✅ **落地证据**（2026-10-26 复核）：
> - §9 决策记录写着「**✅ 2026-10-04 已拍板**」（用户原话「全按你推荐的来」）
> - 实现提交：`13d24c8` `refactor(rag): 统一笔记与知识库两侧的切分内核并落地语义分块`
> - `backend/app/rag/chunking.py` 在（14 KB，公共内核）
> - 两侧都只 import 不搬动（C1 决策）：
>   `note_chunker.py` → `from app.rag.chunking import ...`
>   `text_splitter.py` → `from app.rag.chunking import build_char_splitter, semantic_merge, semantic_merge_with_index`
> - 改名同步完成（E 项）：`text_spliter.py` 已不存在，`text_splitter.py` 在
> - 块数实测：笔记 **388 块**（原 128）、知识库 100~125（原 20）
>
> ⇒ **本线无需再拍板**。若要改切分参数，改 `note_chunker.py` 常量 / `chroma.yaml` 即可。

---

## 0. 重建说明（2026-10-04）

**原稿的前提已作废。** 原方案（2026-09-30）目标是「**纯重构，行为逐字节不变**」，
配套前置是「知识库侧补 golden 特征测试」。

`semantic-chunking-plan.md` 拍板后，最终形态已定 =
**细切 150 → 相邻相似度 >0.65 粘回 → 上限 400/1000 + 公共内核**，
**行为是故意变的**。因此本方案重建为：

| | 原稿（作废） | 本稿 |
|---|---|---|
| 目标 | 行为逐字节不变 | **直接建成语义分块的最终形态** |
| 前置 | 知识库补 golden 测试 | ❌ **不需要**（golden 锁死旧行为，与目标矛盾） |
| 保护网 | golden 特征测试 | **输出不变量测试**（见 §8，与参数无关） |
| 与语义分块的关系 | 前置、行为不变 | **同一件事的架构部分**（见 §1） |

## 1. 范围与边界

### 本方案负责（架构）

把两侧切分收敛到**一个内核**，且该内核**自带语义合并能力**：

```
build_char_splitter(size, overlap, separators, keep_separator)   # 构造切分器
merge_short_chunks(chunks, min_length)                          # 短块合并
semantic_merge(chunks, embed_fn, threshold, max_len)            # 语义合并（新）
```

两侧调用同一内核，**参数各自传入**（笔记上限 400 / 知识库上限 1000）。

### 与 `semantic-chunking-plan.md` 的分工

**是同一件事的两半，不该拆成两个项目执行**：

| | 内容 | 归属 |
|---|---|---|
| 细切 150 / 阈值 0.65 / 上限 400·1000 | 三个参数值 + 选它们的实测依据 | `semantic-chunking-plan.md` §3 |
| **内核函数 + 两侧接线 + 接线后的重灌与评测** | 实施 | **本方案** |

> ⚠️ 原稿的「先做纯重构、再做语义分块」两阶段已取消——既然目标是同一个最终形态，
> **一次做完**，避免出现「先统一成 400/1000 的旧行为、再改成 150/0.65」的无谓中间态。
> 这也意味着 §5 影响面从「无线上变化」升级为「行为变更」。

### 非目标

- 不改 `semantic-chunking-plan.md` 已拍板的三个参数（要改先回那份重拍）
- 不动检索链路、Agent 工具、阈值 1.1（阈值重标定是语义分块 §5 的事）
- 不动已入库数据（重灌是执行步骤之一，不是本方案的目标）

## 2. 现状核实（带行号）

### 2.1 两侧的差异

| 项 | 笔记 `note_chunker.py` | 知识库 `text_splitter.py` |
|---|---|---|
| 类 | `RecursiveCharacterTextSplitter` | **同一个类** |
| 当前 chunk_size | `400`（`:23`） | `1000`（`chroma.yaml:8`） |
| 当前 overlap | `0`（`:26`） | `20`（`chroma.yaml:9`） |
| separators | `NOTE_CHUNK_SEPARATORS`（`:35`，硬编码） | `chroma_config['separators']`（`chroma.yaml:10`） |
| keep_separator | **`True`**（`:49`，实测必需） | 默认 **`False`** |
| 短块合并 | 有，`merge_short_chunks(150)`（`:53`） | **无** |
| 语义合并 | **无** | 有 `_optimize_chunks`（`:157`）——🔴 **死代码** |
| 入参/出参 | `chunk_note(str) -> list[str]`（同步纯函数） | `split_documents(list[Document]) -> list[Document]`（异步，保留 metadata） |

> ⚠️ **死默认陷阱**：`AsyncTextSplitter.__init__` 的**形参默认值**是
> `chunk_size=1000` / **`chunk_overlap=200`**，而唯一构造点 `processor.py:35` **全量传参**（取自
> `chroma.yaml`）→ 实际生效的是 **1000 / 20**。**默认的 `200` 从未生效，且与配置不符**。
> 重构时**不要依赖形参默认值**。

### 2.2 调用点（全部）

**笔记侧（1 处实际切分）**
- `app/services/note_service.py:116` `chunk_note(sanitize_content(content))` ← 唯一实际调用
- `note_service.py:21,316,366`、`knowledge_search.py:19,244` 只引 `NOTE_RECALL_EXPANSION`（与切分无关）

**知识库侧（2 条路径，都经 `AsyncTextSplitter`）**
- 路径 1（上传）：`processor.py:35` 构造 → `processor.py:165` `await self.spliter.split_documents(document)`
- 路径 2（切片队列）：`knowledge_service.py:65` `store.split_documents_sync(...)`
  → `vector_store.py:493` → `processor.py:79` → `spliter.split_documents_sync(...)`

🔴 **两条路径都走 `split_documents*`（`:70` / `:84`），而 `_optimize_chunks` 只被 `split_text`（`:66`）/
`_optimize_chunks_sync`（`:109` 由 `split_text_sync` 调）调用—— `split_text` 与 `split_text_sync`（`:51` / `:96`）
全项目无调用者。**
这就是语义合并从未生效的原因，也是本方案必须**把它接进 `split_documents` 链路**的原因。

> ⚠️ 另一条**同名但不同源**的路径，别混：`chat.py:42` 的 `/chat/rag/query` → `RagService`（HyDE + 加权融合）
> 也调切分，但那是**前端不可达的阶段一遗留链路**（`endpoints.ragQuery` 无调用方），**不在本方案范围内**。

### 2.3 `_optimize_chunks` 的三个必修点（保留逻辑，修 bug）

原逻辑（判据「相邻块余弦 > 0.7 则粘回」）**正是我们要的**，只是有三个缺陷：

| # | 问题 | 位置 | 修法 |
|---|---|---|---|
| 1 | `chunks[0]` 在空列表时 IndexError | `:167`（同步版 `:113` 同问题） | 前置判空返回 `[]` |
| 2 | `_cosine_similarity` 用 `zip(vec1, vec2)` 累加 → **维度不等时静默算出错误但合法的分数** | `:208`（累加在 `:220`） | 长度不等直接返回 0.0 并记日志（换 embedding 模型必踩） |
| 3 | 累积合并**无长度上限** → 块长可突破 `chunk_size` | `:176`（同步版 `:130` 同问题） | 合并前检查 `len(current)+len(next) <= max_len` |

**决策：保留原逻辑，不重写。** 阈值由 `0.7` 改为 `0.65`（语义分块 §3.2 实测）。
⚠️ **`_optimize_chunks` 与 `_optimize_chunks_sync` 是同一逻辑的两份拷贝**（`:157` / `:113`），
本次一并收敛成内核里的一个函数，两条路径共用。

#### 接线时新暴露的 3 个 bug（原实现里不存在，是「接进真实路径」才有的）

🔴 这三个**都是静默失败 —— 不报错、不抛异常、结果看起来正常**，但写进向量库就是数据损坏：

| # | 问题 | 后果 | 修法 |
|---|---|---|---|
| 4 | 靠「`content + 下一块` 是否以 `content` 为前缀」反推合并块吃了几块 —— **`content + 下一块` 恒为 `content` 的前缀延长，前缀匹配永远成立** | 永远返回「吃光所有块」→ 全部文档被粘成 1 块 | 内核新增 `semantic_merge_with_index`，每项直接返回 `consumed`，不靠字符串猜 |
| 5 | `_rebuild_docs` 沿用首块 `Document` 对象 → `page_content` **还是首块原文** | 合并的后半段直接丢，写进向量库是「块被悄悄截短」 | `Document(page_content=合并后正文, metadata=...)` |
| 6 | `_rebuild_docs` 只取首块 metadata，而 `pdf_multimodal_loader` 给**每一页**都写 `metadata['image_paths']` | **被粘掉的块，其图片永久失联** —— 正文还能检索到，但详情页那几张图永远不显示 | 新增 `_merge_metadata`：`image_paths` 取**并集 + 去重 + 保序**，其余键取第一个有值的 |

> ⚠️ **共同的发现方式**：三个都不是「写测试时想出来的」，而是**测试用例设计错 → 我误判成内核 bug → 顺着查下去才暴露**。
> 如果只用 2 块、只断言「有没有合并」，这三个都测不出来 —— **必须断言「正文内容和图片对不对」**。

### 2.4 测试覆盖

| 侧 | 现有测试 | 评价 |
|---|---|---|
| 笔记 | `tests/test_note_chunking.py`（18 条） | ✅ 覆盖充分，可守住重构 |
| 知识库 | **无** | 🔴 零测试 → **用输出不变量测试补**（见 §8.2），**不用 golden** |

## 3. 目标架构

```
                 app/rag/chunking.py（新增 · 两侧共用）
                 ├── build_char_splitter(size, overlap, separators, keep_separator)
                 ├── merge_short_chunks(chunks, min_length)
                 └── semantic_merge(chunks, embed_fn, threshold, max_len)
                            ▲                        ▲
              ┌─────────────┘                        └─────────────┐
    笔记侧壳（str + 同步）                          知识库侧壳（Document + 异步）
    chunk_note(content, embed_fn=None)            AsyncTextSplitter.split_documents(...)
    细切 150 → merge_short_chunks(150)             细切 150 → semantic_merge
              → semantic_merge(0.65, 400)            （0.65, 1000）
    → list[str]                                   → list[Document]（保留 metadata）
```

**为什么保留两侧外壳**：两侧的进出类型不同（`str` vs `Document`）、同步/异步不同、
`keep_separator` 与短块合并策略不同。统一**最内层**即可，外壳各自保留。

## 4. 改动清单

**新增** `app/rag/chunking.py`：
- `build_char_splitter(size, overlap, separators, keep_separator) -> RecursiveCharacterTextSplitter`
- `merge_short_chunks(chunks, min_length) -> list[str]`（从 `note_chunker.py` **原样搬迁**，纯函数）
- `semantic_merge(chunks, embed_fn, threshold, max_len) -> list[str]`
  —— **注入式**（`embed_fn` 由调用方传入）→ 测试传假实现，**现有 18 条测试无需改动**
- 内核**不 import 任何 embedding 库**（`embed_fn` 由调用方构造）→ 单测可离线跑

**改** `app/rag/note_chunker.py`：
- 🔴 **必须把「细切粒度」与「块长上限」拆成两个独立常量**（见 §7 风险 6）：
  - `NOTE_FINE_CHUNK_SIZE = 150`（细切粒度，新语义）
  - `NOTE_MAX_CHUNK_LEN = 400`（块长上限，新语义）
  - ⚠️ **不得复用 `NOTE_CHUNK_SIZE`** —— 它被 `tests/test_note_chunking.py` 引用（见 §7 风险 6）
- `chunk_note(content, embed_fn=None, threshold=0.65)`，上限取 `NOTE_MAX_CHUNK_LEN`
- 流程：细切 150（`keep_separator=True`）→ `semantic_merge(...)`
- ⚠️ **不做短块合并**（2026-10-04 执行中确认，见 §6 批次 B 的设计缺陷记录）：
  150 粒度下最长块就是 150，短块现象不产生；保留下限 150 反而会取消分块
- ⚠️ `embed_fn=None` 时**跳过语义合并**（退化为纯字符细切；测试走此路径，线上必须传真实函数）

**改** `app/rag/text_splitter.py`（10-04 已完成改名）：
- 细切 150 → `semantic_merge(..., threshold=0.65, max_len=1000)`，
  **接进 `split_documents`（`:70`）/ `split_documents_sync`（`:84`）两条路径**（当前死代码就在这里）
- 删除 `_optimize_chunks`（`:157`）/ `_optimize_chunks_sync`（`:113`）/
  `_calculate_similarity`（`:186`）/ `_calculate_similarity_sync`（`:138`）/ `_cosine_similarity`（`:208`）
  （逻辑迁入公共内核并收敛成一份，bug 一并修掉）
- 参数值从 `chroma.yaml` 读：新增 `fine_chunk_size: 150` / `semantic_merge_threshold: 0.65` / `max_chunk_size: 1000`。
  ⚠️ **原 `chunk_size: 1000` / `chunk_overlap: 20` 语义改变**（见 §7 风险表）——
  新语义下 `fine_chunk_size` 才是细切粒度，`max_chunk_size` 才是最终块长上限

**改** `app/services/note_service.py`：
- `_write_note_vectors`（`:107-138`）传入 `embed_fn`
- ⚠️ **`NoteService` 目前不持有 embed_model**：`__init__`（`:75-85`）只把它交给 Chroma
  （`embedding_function=embed_model`，`:83`）就没留引用 → **需新增 `self._embed_model = embed_model`**
- ⚠️ 写入点在 `asyncio.to_thread` 内 → 模型需已就绪。
  `note_router.py:30` 已有 `await init_manager.note_service_ready.wait()` 闸门，
  且 `background_init.py:87` 构造 `NoteService` 时已传入 embed_model → **不构成新障碍**（已核实）
- ⚠️ **建 Chroma 时传的是 `embed_model` 原对象**（不是懒加载包装器 `_LazyEmbedding`，
  那是 `vector_store.py:42` 独有的）→ 笔记侧拿到的是**真实模型**

🔴 **`embed_fn` 签名：内核要求批量 `(list[str]) -> list[list[float]]`，
而笔记侧只有 `embed_query`（单条）→ 必须包一层适配**：

```python
# 笔记侧（note_service 里加一个薄适配器）
def _embed_batch(texts: list[str]) -> list[list[float]]:
    return [self._embed_model.embed_query(t) for t in texts]
```

⚠️ **两侧的 `embed_fn` 来源不同，别写混**：

| 侧 | 拿到的对象 | 适配方式 |
|---|---|---|
| **笔记** | `NoteService._embed_model` = **真实模型**（`note_service.py:83`） | `embed_query` 是**单条** → 需上面那层批量包装 |
| **知识库** | `VectorStoreService` 传的是 **`_LazyEmbedding` 包装器**（`vector_store.py:42`） | 包装器的 `embed_documents` 本就是**批量** → 直接传 |

⚠️ `_LazyEmbedding` 在**首次调用**时才解析 `init_manager.embed_model`，未就绪会抛
「嵌入模型尚未初始化完成」；`vector_store.py:35` 的 `_get_embed_model` 已处理这个延迟，
知识库侧走 `processor.py:35` 的构造链**同样是懒加载**，与批次 B 的模型就绪闸门同源。

**新增** `tests/test_chunking.py` + `tests/test_semantic_merge.py`：见 §8.2

**不改**：`processor.py` / `vector_store.py` / `knowledge_service.py` 的调用签名；
检索链路、Agent 工具、阈值 `source_formatter.py:23`。

## 5. 影响面

| 维度 | 影响 |
|---|---|
| **线上行为** | 🔴 **变**（写入侧块结构改变）→ 属「较大方案变更」 |
| **数据** | 🔴 必须重灌：笔记 49 篇（128 块 → 约 300~388 块）、知识库 10 篇（20 → 约 100~125 块） |
| **入库成本** | embedding 调用 ×3（笔记）/ ×6（知识库）——细切需 embed 每个候选块 |
| **评测基线** | 🔴 **C 轮作废**，须重跑全量（~37 分钟）后重新定基线 |
| **Layer 3** | 🔴 **不可比**（`snippet` = 该块前 200 字）→ 只看 L1/L2 |
| **阈值 1.1** | ⚠️ **必须重标定**——块细 3 倍 → 距离压缩。3c 已压过一次（拒答样本最小距离 1.067 → 1.052，阈值余量仅 0.05） |
| **门禁** | `ruff` + `pytest`（317 现存 + 新增） |
| **回滚** | `git revert` + 重灌回旧块。⚠️ **不做 env 开关**——数据已是新块形态，关掉也回不去（3c 的处置理由：假开关比没有开关更危险） |

## 6. 执行步骤（建议分 3 批，每批独立过门禁）

| 批次 | 内容 | 门禁 | 线上行为 |
|---|---|---|---|
| **A** | 建 `chunking.py`（内核 + 不变量测试，**不接线**） | `pytest` + `ruff`；笔记 18 条测试**含义不变**地全绿 | **无** |
| **B** | 笔记侧接线 | 同上 + 离线跑 49 篇验证不变量 + 打印实际块数 | **变**（需重灌） |
| **C** | 知识库侧接线（含把语义合并接进真实链路） | 同上 + 离线跑 10 篇 | **变**（需重灌） |

**接线后**（两批都完成后）：

```
1. 标定阈值 1.1（约 30 分钟，不跑全量）
2. 全量评测（~37 分钟）→ 重新定基线
3. 🔴 专项观察：NOTE_RECALL_EXPANSION 的覆盖下降（见 §7 风险 2）
   —— 若召回掉了，须先排除「候选池覆盖不足」再判定「切分改坏了」
4. 🔴 同步观察 RERANK_RECALL_MULTIPLIER / RERANK_MIN_RECALL 是否仍合适（见 §7）
```

### ✅ 阈值已重标定（2026-10-04 23:05，实测 19 分钟 / 69 条）

脚本：`backend/eval/calibrate_threshold.py`（本次新建）· 报告：`backend/eval/calibration_report.json`

| 组 | 旧标定（09-25，400 粒度） | **新标定（细切 150 + 合并 0.65）** |
|---|---|---|
| 正例（标准来源那一块） | 0.35 ~ 1.00 | **0.310 ~ 1.075**（中位 0.680） |
| 负例（最小距离） | 1.18 ~ 1.32 | **1.009 ~ 1.421**（中位 1.171） |
| 两组关系 | **完全分离**，余量 0.18 | **重叠 0.066** |

**结论：阈值维持 1.1，不改。** 依据：阈值取 1.05 / 1.08 / 1.10 / 1.12 / 1.15 的结果
**完全相同**（负例误判 2/8、正例漏判 0/60）→ 1.1 落在平坦区中部，改动无意义。

🔴 **重叠的 3 条正例**是**短泛词**（q_015「读到一半的书 阅读进度」1.040、q_020「月末收口」1.020、
q_038「书末索引」1.075）—— 不是切分损坏。
🔴 **压到 1.009 的负例**是 q_076/q_080「微前端架构 Module Federation」——
语料里确实没有该主题，但**语义上离「前端缓存」很近**，属**语料留白区设计偏软**。
真解法是让留白区主题离语料更远（改语料），不是调阈值。

> 标定脚本自身踩的坑已记入 `docs/tools/eval-scripts.md` §5-3（负例会「静默消失」，连踩两次）。
> 旧标定数据在 `source_formatter.py` / `test_relevance_filter.py` 中**均已更新**，
> `docs/archive/` 下的历史记录按规矩不回改。

### ✅ 重灌已完成（2026-10-04 23:13）

`cleanup --yes`（只清 evaluser，admin 的 49 块未动）→ `seed_corpus`

| 侧 | 改造前 | 改造后 | 上限校验 |
|---|---|---|---|
| **笔记** | 128 块（400 粒度） | **289 块**（纯细切 388 → 粘掉 99） | 最长**正好 400**，超 400 者 **0** |
| **知识库** | 20 块（1000 粒度） | **108 块** | 最长 991，超 1000 者 **0** |

笔记块长分布：min 5 / p25 82 / 中位 116 / p75 145 / max 400，其中 **67 块落在 151~400**（合并产物）。

> 🔴 **首次重灌踩到的坑（已修 + 已加回归测试）**
>
> 第一轮重灌出来是 **388 块、最长块 150** —— 那正是**纯细切**的数字，**语义合并根本没跑**。
> 根因：只改了 `note_chunker.chunk_note`，**漏改调用侧** ——
> `note_service.__init__` 过去不持有 `embed_model`（`Chroma` 只拿它做 `embedding_function`、不对外暴露），
> `_write_note_vectors` 也没传 `embed_fn`。
>
> **通用判据**：**块数 == 纯细切数 且 最长块 == 粒度 ⇒ 合并一定没跑**。
> 这类失败**不报错、不告警**，只能靠「块数与离线实测对不对得上」发现 ——
> 本项目的保护网当时只有单测（用的是假 service），**没有一条断言覆盖「真实链路是否传了 embed_fn」**。
> 已加 `test_write_note_vectors_传了模型就一定走语义合并` 锁住。
>
> ⚠️ 另：`seed_corpus --reset-reviews` 与灌语料是**互斥分支**（只重置不灌），
> 正确顺序是「先灌语料 → 再 reset」。

### ✅ 批次 A 执行完成（2026-10-04，含 §9 六项全部拍板）

| 项 | 结果 |
|---|---|
| **内核** | 🔴 **新增 `app/rag/chunking.py`** —— `build_char_splitter` / `merge_short_chunks` / `semantic_merge` / `cosine_similarity`。**不 import 任何 embedding 库**（向量经 `embed_fn` 由调用方注入）→ 单测离线可跑、两侧都能接 |
| **bug 修复** | 原 `_optimize_chunks` 三个 bug 随逻辑迁入内核时修掉：空列表 IndexError、`zip` 维度不等静默算出错误分数、累积合并无上限 |
| **测试** | 新增 `tests/test_chunking.py` **29 条**，覆盖三个 bug 各自的回归 + 5 条输出不变量 |
| **E 改名** | ✅ `text_spliter.py` → **`text_splitter.py`**（`git mv`）。⚠️ **实际引用点 3 处**，比本方案原先记的多 1 处：`processor.py:10`、`README.md:232`、**`docs/notes/deadcode-audit.md:65`**（最后这处是执行时才发现的） |
| **F1 形参** | ✅ `AsyncTextSplitter.__init__` 的 `chunk_size` / `chunk_overlap` **默认值删掉改必传**（原默认 `200` 与 `chroma.yaml` 的 `20` 不符） |
| **门禁** | ✅ `pytest` **346 passed**（317 + 29）· `ruff All checks passed!` · `docs-health.py` 全绿（代码 162 / MD 29 / 引用 26 处 8 份） |
| **线上行为** | ✅ **未变**（内核尚未被任何生产代码 import） |

**批次 B 起点**：把 `note_chunker.py` 与 `text_splitter.py` 改为调用 `app/rag/chunking.py`，
笔记侧同时按 §4 拆 `NOTE_FINE_CHUNK_SIZE` / `NOTE_MAX_CHUNK_LEN` 两个常量。

### ✅ 批次 B 执行完成（2026-10-04）

| 项 | 结果 |
|---|---|
| **笔记侧接线** | `note_chunker.py` 改为调用内核：**细切 150 → 语义合并（0.65 / 上限 400）** |
| **常量拆分** | ✅ `NOTE_FINE_CHUNK_SIZE = 150`（细切）+ `NOTE_MAX_CHUNK_LEN = 400`（上限），**未复用 `NOTE_CHUNK_SIZE`** |
| **短块合并** | 🔴 **移除**（详见下方「执行中发现的设计缺陷」） |
| **测试** | `test_no_tiny_fragments` **重写为两条**（含义已变）：`test_chunk_count_equals_fine_split`（块数 == 纯细切块数）+ `test_no_chunk_exceeds_fine_split_size`（块长 ≤ 细切粒度）。**18 条全绿** |
| **门禁** | ✅ `pytest` **347 passed** · `ruff All checks passed!` |
| **输出不变量** | ✅ 49 篇真实语料实测**五条全过**（内容不丢 / 不超上限 / 无空块 / 块长≤粒度 / 确定性）。**块数 388**，与语义分块 §3.1 实测**完全吻合** |

#### 🔴 执行中发现的设计缺陷（已修，参数与拍板值无关）

**原 `NOTE_CHUNK_MIN_LENGTH = 150` 与新的细切粒度 150 撞了** → 1:1 比例使**所有块都被判为过短而并回一块**，
1006 字的长笔记实测退化成 **1 块 992 字**（等于取消分块），3 条现有测试直接红。

| 短块下限（细切 150） | 总块数 | 超 400 的块 |
|---|---|---|
| 0（不做短块合并） | **388** | 0 |
| 100 | 236 | 3 |
| **150（原值）** | **50** | 32 |

**根因**：短块下限是为「400 粒度下长段落被切出的尾巴」设的（实测 22 个 <100 字碎块）。
150 粒度下**最长块就是 150**（实测：最短 5 / p25 75 / 中位 107 / **最长 150**），
「碎块」这个现象**不再产生** —— 每块本身就是完整的一小段。

⚠️ **「碎块向量信息量低、白占候选位」是 400 粒度下的结论，不能直接套到 150 粒度**（我犯了这个错，
用户当场指出：「本身就会有碎块，定上限兜着不就行了」）。**改粒度后凡涉及阈值的参数都必须重测。**

**处置**：移除短块合并（`NOTE_CHUNK_MIN_LENGTH` 保留常量名、值改 0，因测试 import 它）。
块长上限由 `NOTE_MAX_CHUNK_LEN` 兜底。函数 `merge_short_chunks` 留在内核中
（锁契约 + 知识库侧可能需要），⚠️ **但它现在无人调用** —— 批次 C 后若仍未接入，应连测试一并删除。

**批次 C 起点**：改 `text_splitter.py` —— 细切 150 → `semantic_merge(0.65, 1000)`，
**接进 `split_documents` / `split_documents_sync` 两条真实路径**（当前死代码在那里）。

**批次 C 实际完成（2026-10-04）**：

- ✅ 两条真实路径都接上（`processor.py:167` 上传流程 / `knowledge_service.py:65` 切片队列）
- ✅ 旧死代码簇 `_optimize_chunks` / `_optimize_chunks_sync` / `_calculate_similarity*` / `_cosine_similarity`
  全删（逻辑迁入内核，三个 bug 随迁入修掉）
- ✅ `chroma.yaml` 拆出 `chunk_size:150`（细切）/ `max_chunk_size:1000`（上限）/ `semantic_merge_threshold:0.65`
- ✅ 新增 `tests/test_text_splitter.py` 24 条 —— 知识库侧**从零测试变成有保护网**
- 🔴 **抓到 3 个会静默污染向量库的真 bug**（见 §2.3 补充）
- 门禁：`pytest` **371 passed** · `ruff` 全绿 · `docs-health` 全绿

🔴 **批次 C 自检额外抓到的第 3 个 bug（改 content 之后才发现）**：
`_rebuild_docs` 只取首块 metadata，而 `pdf_multimodal_loader` 给**每一页**都写
`metadata['image_paths']`（`pdf_multimodal_loader.py:59,196,366`）→ **被粘掉的块，其图片永久失联**
（正文还在、能检索到，但详情页那几张图永远显示不出来，**且不报错**）。
修法：新增 `_merge_metadata`，`image_paths` 取**并集 + 去重 + 保序**，其余键取第一个有值的。
已补 6 条测试锁住（含「无图时 loader 写的是 `None` 而非 `[]`」这个细节）。

### ✅ 批次 C 执行完成（2026-10-04）

| 项 | 结果 |
|---|---|
| **接线** | 🔴 `split_documents`（上传）/ `split_documents_sync`（切片队列）**两条真实路径都接上了语义合并** —— 这是本次最核心的修复（原实现的合并是死代码） |
| **旧死代码** | `_optimize_chunks` / `_optimize_chunks_sync` / `_calculate_similarity*` / `_cosine_similarity` **全部删除**（逻辑已在内核） |
| **配置** | `chroma.yaml` 拆出 `chunk_size: 150`（细切）/ `max_chunk_size: 1000`（上限）/ `semantic_merge_threshold: 0.65`，并加注释说明**语义已变** |
| **测试** | 新增 `tests/test_text_splitter.py` **18 条** —— 知识库侧从**零测试**到有保护网 |
| **门禁** | ✅ `pytest` **365 passed**（347 + 18）· `ruff All checks passed!` · `docs-health.py` 全绿（代码 163 / MD 29 / 引用 29 处 9 份） |

#### 🔴 执行中抓到的两个真 bug（都会静默污染向量库）

**① 靠字符串反推「合并块吃掉了原序列几块」—— 必错**

我最初写 `_consumed_count`，用「`content + 下一块` 是否以 `content` 为前缀」来判定边界。
但 `content + 下一块`**恒为** `content` 的前缀延长 → 前缀匹配永远成立 → 恒返回「吃光所有块」。

**处置**：改为让内核直接返回索引 —— 新增 **`semantic_merge_with_index`**，
每项带 `consumed`；`semantic_merge` 是它的薄包装。知识库侧改用带索引的版本。

**② `_rebuild_docs` 沿用首块 `Document` → 合并后的正文丢了**（更严重）

`result.append(docs[cursor])` 保留了首块的 `Document` 对象 —— 它的 `page_content` 还是**首块原文**，
合并的后半段**直接丢了**。写进向量库就等于「块被悄悄截短」，且不报错。

**处置（初版，已被下条推翻）**：改为 `Document(page_content=item["content"], metadata=dict(首块 metadata))` ——
正文用合并后的，metadata 取首块的。测试只锁了「取首块」，**没锁图片**。

**第 3 个 bug（修完上面两个后，自检时才抓到的）**：
`pdf_multimodal_loader` 给**每一页**都写 `metadata['image_paths']`（`:59,196,366`），
而上面那版处置仍只取首块 metadata → **被粘掉的块，其图片永久失联**（正文能检索到，
但详情页那几张图永远不显示，**且不报错**）。

**最终处置**：新增 `_merge_metadata`，`image_paths` 取**并集 + 去重 + 保序**（其余块无图时不凭空造键；
`pdf_multimodal_loader.py:59` 无图时写的是 `None` 而非 `[]`，已一并处理），
其余键取第一个有值的。补 6 条测试锁住。

> ⚠️ 这三个 bug 都是**「测试用例设计错」→ 我误判成「内核 bug」→ 顺着错下去**才暴露的。
> 若当初只用 2 块、只测「有没有合并」，这三个都测不出来 ——
> **必须断言「正文内容和图片对不对」**，只断言「块数变了」会漏掉全部三个。

> 🔴🔴 **本文档已被 `semantic-chunking-plan.md` 取代**（两份曾各自修订、**互相分叉**，
> 依据用户级记忆的「文档铁律」保留留档、不再更新）。**执行结果与后续决策一律看那份。**

**批次 A/B/C 全部完成；重灌、标定、全量评测均已于 10-05 执行完毕** —— 结果见
`semantic-chunking-plan.md` 的状态行与「执行结果」段。

> 下文「下一步（尚未开始）」为**历史记录**，已过时。

⚠️ **B / C 必须分批**（单变量归因，3c 的做法）。但两侧的**评测**可以只在最后一起跑一次
——前提是 B/C 的重灌之间不插入评测，否则中间态无意义。

⚠️ **批次 A 的测试要求特别说明**：`test_note_chunking.py` 现有 18 条里，
`test_chunk_size_is_bounded` / `test_no_tiny_fragments` **锁的是当前实现的数值**。
批次 A 只新增内核、不接线，所以这 18 条**必须原样全绿且不改断言**；
到批次 B 接线时，才因常量拆分而需要**保持断言含义不变**地调整（拆常量，不改判据）。

## 7. 风险

| 风险 | 等级 | 处置 |
|---|---|---|
| **🔴 现有 18 条测试会「静默失去意义」** | **高** | `test_chunk_size_is_bounded` 断言 `len(chunk) <= NOTE_CHUNK_SIZE + NOTE_CHUNK_MIN_LENGTH`、`test_no_tiny_fragments` 断言 `>= NOTE_CHUNK_MIN_LENGTH`，**两者都 import 了 `NOTE_CHUNK_SIZE`**（`test_note_chunking.py:18-20`）。若细切粒度复用该常量 → 断言跟着变成 `150+150`，**测试还在跑但已不测「块长失控」**。**处置：拆成 `NOTE_FINE_CHUNK_SIZE` / `NOTE_MAX_CHUNK_LEN` 两个常量**（§4 已改） |
| **🔴 召回池覆盖不足 → 召回被压低且难归因** | **高** | `NOTE_RECALL_EXPANSION = 3` 是 3c 时按「128 块」定的，抓 60 条覆盖 47%。块数变约 300~388 后，**同样 60 条只覆盖约 15%**。症状与「切分改坏了」完全一样 → **必须单独观察**。处置见 §6 批次 C 后的专项对比（可临时调大该倍数做 A/B，⚠️ 但调它会同时改变基线，须记录） |
| **阈值 1.1 失效导致拒答崩** | 🔴 高 | 重灌后**先标定再跑全量**（语义分块 §9-E1 已拍板） |
| **冒烟输入不同源** | 🔴 高 | ⚠️ **不能用金标原句验拒答**——Agent 会改写 query（3c 踩过，结论是假红灯）。有效做法是**同输入下对照**距离分布 |
| **内容被切丢** | 🔴 高 | `keep_separator=True` 必需（3c 实测关掉会丢）；见 §8.2 不变量（⚠️ 判据已按 `sanitize_content` 修正，见风险 8） |
| **embedding 调用量是 2N 不是 N** | 🟡 中 | 细切得 embed 每个候选块算相似度，**写入时 Chroma 再 embed 一次** → 笔记侧约 128→**600+ 次**、知识库 20→**250 次**（云端出网）。⚠️ 可能撞 DashScope 速率限制；**批次 B/C 前先确认配额与限流**，必要时缓存相邻块向量 |
| 误合并把不同主题粘一起 | 🟡 中 | 上限 400/1000 硬约束 + 阈值取 p75 而非 p80 |
| 粒度改 300 会让 0.65 失效 | 🟡 中 | 语义分块 §3.2 已记录漂移趋势；改粒度必须重测分布 |
| `chroma.yaml` 参数语义变更 | 🟡 中 | 原 `chunk_size: 1000` 语义是「最终块长」，新方案里 `fine_chunk_size` 才是细切粒度、`max_chunk_size` 才是上限 → ⚠️ **必须在 yaml 加注释**，否则后来人按旧语义理解会调错 |
| **`sanitize_content` 与「内容不丢」判据冲突** | 🟡 中 | 写入链路是 `chunk_note(sanitize_content(content))`（`note_service.py:116`），而 `sanitize_content` 会改内容（`\n{3,}`→`\n\n`、双空格→单空格）。⚠️ 判据必须是「拼接 == **sanitize 后**的原文」而非原输入——§8.2 已按此修正，否则该断言在**当前代码上就会失败** |
| `AsyncTextSplitter` 形参默认值与配置不符 | 🟡 中 | 构造点全量传参，**不依赖默认值**；建议顺手把默认值改成与 yaml 一致或直接去掉（§9-F） |
| **重排常数可能需同步调** | 🟡 中 | `RERANK_RECALL_MULTIPLIER = 4` / `RERANK_MIN_RECALL = 20`（`knowledge_search.py:385-386`）是在 128 块结构下调出来的，块数 ×3 后可能不合适。⚠️ 调它会同时改变基线 → **评测时一并观察，先不动** |
| **单篇块数会显著上升** | 🟢 低 | 无块数上限保护（3c 明确删除，见 `archive/note-chunking-plan.md` §2），实测 400 粒度下最多 8 块/篇；150 粒度下预计 20+ 块/篇。⚠️ 块数上限会截断内容 = 静默丢数据，**仍不设上限**，改为在重灌日志里打印实际块数核对 |
| embedding 调用翻倍拖慢入库 | 🟢 低 | 见上方「2N」条目 |
| 归因被污染 | 🟡 中 | B/C 分批；一轮只动一侧 |

## 8. 验证

### 8.1 门禁

1. `cd backend && ./.venv/Scripts/python.exe -m pytest tests/ -q`（现 317 passed）+ `ruff check .`
2. `python scripts/docs-health.py`（文档改动后必跑）

### 8.2 输出不变量测试（**替代 golden test**）

🔴 **不要求「知识库侧补 golden 特征测试」**：golden 的作用是锁死**现有行为**，
而本方案**故意改变行为**（20 块 → 约 100 块）——锁死旧行为与目标直接矛盾。

对 **49 篇笔记 + 10 篇知识库文档全集**断言：

| 不变量 | 判据 |
|---|---|
| **内容不丢** | 空白归一后「所有块拼接」== **`sanitize_content(原文)`**（🔴 不是原输入——写入链路是 `chunk_note(sanitize_content(content))`，`note_service.py:116`；`sanitize_content` 会把 `\n{3,}`→`\n\n`、双空格→单空格。用原输入做判据**在当前代码上就会失败**） |
| **不超上限** | 无块长度 > `max_len`（400 / 1000） |
| **无空块** | 所有块 `strip()` 后非空 |
| **无超短块** | 除「整篇本来就短」外，无 < 150 字的块 |
| **确定性** | 同一输入跑两次结果完全一致 |

**这五条与参数取值无关**——将来改粒度/阈值/上限仍必须满足，比 golden test 更耐用。

### 8.3 验收

1. §8.2 五条不变量全过（两侧、全集）
2. **重灌后核对块数**：笔记约 300~388（原 128）、知识库约 100~125（原 20）
3. **标定阈值 1.1**（约 30 分钟，不跑全量）
4. **全量评测**（~37 分钟）与 C 轮对照；**L3 标注不可比**；报告记录新阈值与依据

## 9. 决策记录（✅ 2026-10-04 已拍板）

| 项 | 拍板结果 |
|---|---|
| **A. 范围** | ✅ **A1** 按 §3 目标架构一次建成（内核含语义合并 + 两侧接线），不做无谓中间态 |
| **B. 死代码 `_optimize_chunks`** | ✅ **B1 保留逻辑、迁入公共内核、修三个 bug**（阈值 0.7 → 0.65）——不丢弃已有工作 |
| **C. 公共模块位置** | ✅ **C1** 新建 `app/rag/chunking.py`，两侧文件保留各自外壳、**只 import 不搬动**（改动面最小、零改名风险） |
| **D. 参数存放** | ✅ **D1** 知识库侧新增参数进 `chroma.yaml`（与现状一致），笔记侧常量留在 `note_chunker.py` |
| **E. 拼写修正** | ✅ **改** —— `app/rag/text_spliter.py` → `text_splitter.py`（顺手修 `spliter` 少一个 `t`） |
| **F. `AsyncTextSplitter` 形参默认值** | ✅ **F1** 删掉 `chunk_size` / `chunk_overlap` 两个形参改为**必传** —— 从根上杜绝「默认值与配置不符」 |

> 用户原话：「全按你推荐的来」。

### E 项的连带改动（改名时必须同步，漏一处即断链）

| # | 位置 | 改什么 |
|---|---|---|
| 1 | `app/rag/document_handler/processor.py:10` | `from app.rag.text_spliter import AsyncTextSplitter` → `text_splitter` |
| 2 | `README.md:232` | 目录树里的 `text_spliter.py` → `text_splitter.py` |
| 3 | `app/rag/text_spliter.py` 内部 | 文档字符串 / 注释里若自称 `spliter` 一并改 |

⚠️ 改名用 `git mv`（文件已被跟踪）。改完 `git ls-files | grep text_spliter` 确认无残留、
`grep -rn "text_spliter" --include=*.py --include=*.md .` 应只命中**未跟踪的历史材料**（如 `images/text_spliter.png`）。

### 执行顺序（拍板后展开）

```
批次 A  建 app/rag/chunking.py（内核 + 不变量测试，不接线）   ← 线上行为不变
        + E 项改名 + F 项删形参
批次 B  笔记侧接线（细切 150 → 短块合并 → 语义合并 0.65/400）
批次 C  知识库侧接线（细切 150 → 语义合并 0.65/1000）
接线后  标定阈值 1.1 → 全量评测 → 重新定基线
```

**参数不再讨论**（语义分块 §3 已拍板）。执行中若发现参数需要变，**停下重新确认**。

## 10. 记录

### 与语义分块方案的关系

`semantic-chunking-plan.md`（已拍板）与本方案的关系：

- **参数**（150 / 0.65 / 400·1000）以语义分块 §3 为准，**本方案不重复论证、不改动**；
- **架构与实施**（内核函数、两侧接线、接线后的重灌与评测）以本方案为准；
- 两份文档**合并执行**，不再分两阶段。

### 重建时的自检修正（2026-10-04）

重建后逐条核对行号与事实，修正 8 处：

| # | 错处 | 修正 |
|---|---|---|
| 1 | `_cosine_similarity` 标 `:220` | 实际**函数定义在 `:208`**，`:220` 是里面的累加语句 |
| 2 | 只提 `_optimize_chunks` 一个函数有 bug | **`:113` `_optimize_chunks_sync` 是同逻辑的第二份拷贝**，三个 bug 都有 → 一并列出并收敛成一份 |
| 3 | 死代码行号写成 `text_spliter.py:65,109` | 实际：调用点在 `:66`（`split_text` 内）与 `:109`（`split_text_sync` 内）；`split_documents*` 在 `:70` / `:84` |
| 4 | 只说「`NoteService` 传入 embed_fn」 | 漏了关键一步：**它现在不持有 embed_model**（`__init__:75-85` 只交给 Chroma 就丢），**需新增 `self._embed_model`** |
| 5 | 门禁写「笔记 18 条测试全绿」 | 🔴 **漏判**：细切粒度若复用 `NOTE_CHUNK_SIZE`，`test_chunk_size_is_bounded` / `test_no_tiny_fragments` 的断言会**跟着常量变成新值 → 静默失去意义**。处置 = 拆两个常量（§4 已改） |
| 6 | 完全没提召回池覆盖 | 🔴 **漏判**：`NOTE_RECALL_EXPANSION=3` 按 128 块定的，块数 ×3 后同样抓 60 条的**覆盖率从 47% 掉到约 15%** → 召回被压低且症状与「切分改坏」同形。已列为 🔴 高风险（§7） |
| 7 | 写「embedding 调用 ×3」 | 🔴 **算少**：`semantic_merge` 要 embed 每个候选块，**Chroma 写入时再 embed 一次** → 实际是 **2N**（笔记约 600+ 次、知识库约 250 次）。已修正并补「先确认配额/限流」 |
| 8 | 不变量写「拼接 == 原文」 | 🔴 **判据本身会失败**：写入链路是 `chunk_note(sanitize_content(content))`（`note_service.py:116`），`sanitize_content` 会改内容。判据已改为「== **sanitize 后**的原文」（§8.2） |

**补充的现状核实**（重建时新查到的，原稿没有）：

- 🔴 `RagService`（`chat.py:42` → `/chat/rag/query`）也调切分，但那是**前端不可达的阶段一遗留**，
  **不在本方案范围** —— 避免后来人以为漏改了它
- ⚠️ 笔记侧 Chroma 拿的是**真实 embed_model**（`note_service.py:83`），
  而知识库侧 Chroma 拿的是**懒加载包装器** `_LazyEmbedding`（`vector_store.py:42`）——
  两侧取 `embed_fn` 的方式不同，接线时各自处理
- ⚠️ `RERANK_RECALL_MULTIPLIER=4` / `RERANK_MIN_RECALL=20`（`knowledge_search.py:385-386`）
  是在 128 块结构下调出来的，块数 ×3 后可能需同步调 → 已列为观察项（**先不动**，调它会改基线）
- ✅ 已核实 `text_spliter.py` 里**确实没有** `merge_short_chunks` / `min_length`（知识库侧无短块合并，原表无误）
- ✅ 已核实**无块数上限保护**（3c 明确删除，`archive/note-chunking-plan.md` §2）→ 块数上限会截断内容，**仍不设**，改为打印实际块数核对

> 🔴 **这 8 条里 4 条（5/6/7/8）是我写方案时没想到的**，共同点：**都在「照抄现有参数」时漏想一步后果**。
> 与 10-04 早些时候在语义分块上的四次错判断同源——**先跑数据/先查实现，别凭直觉落笔。**
