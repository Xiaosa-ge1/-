# 分块工具统一 · 实施细化方案

> 状态：**待拍板**（方案自检 ✅ 2026-09-30，见 §10）｜ 创建：2026-09-30 ｜ 上游：本轮代码考古（见 `archive/eval-next-steps-log.md` §10）
> 前置：3c 笔记分块**已完成**（`archive/note-chunking-plan.md` ✅）。本方案**不含**改参数、不含检索链路改动。
> **核心约束：纯重构，两侧切分行为逐字节不变。**

## 1. 背景与目标

**问题**：系统里有**两套分块逻辑**，底层是同一个类，但各自硬编码参数、各自演进。

- 笔记侧 `app/rag/note_chunker.py`（3c 新建）
- 知识库侧 `app/rag/text_spliter.py` → `AsyncTextSplitter`

**目标**：把「切分器构造 + 短块合并」收敛到**一份公共实现**，两侧调用、**参数各自传入**。
收益 = 修 bug 只修一处、行为可对比、测试可共用、参数差异一眼可见。

**非目标（明确不做）**：不改 `chunk_size` 等参数值、不接 BM25、不动检索链路、不动已入库数据。

## 2. 现状核实（带行号）

### 2.1 两套逻辑的实际差异

| 项 | 笔记 `note_chunker.py` | 知识库 `text_spliter.py` |
|---|---|---|
| 类 | `RecursiveCharacterTextSplitter` | **同一个类** |
| chunk_size | `400`（`:23`） | `1000`（`chroma.yaml:8`） |
| chunk_overlap | `0`（`:26`） | `20`（`chroma.yaml:9`） |
| separators | `NOTE_CHUNK_SEPARATORS`（`:35`，硬编码） | `chroma_config['separators']`（`chroma.yaml:10`） |
| keep_separator | **`True`**（`:49`，实测必需） | 默认 **`False`** |
| 短块合并 | 有，`merge_short_chunks(150)`（`:53`） | **无** |
| 语义合并 | 无 | 有 `_optimize_chunks`（`:157`），但见 2.3 **死代码** |
| 入参/出参 | `chunk_note(str) -> list[str]`（同步纯函数） | `split_documents(list[Document]) -> list[Document]`（异步，保留 metadata） |

> ⚠️ **死默认陷阱（自检补）**：`AsyncTextSplitter.__init__` 的**形参默认值**是
> `chunk_size=1000` / **`chunk_overlap=200`**，而唯一的构造点 `processor.py:35` **全量传参**
> （值取自 `chroma.yaml`）→ 实际生效的是 **1000 / 20**。**默认的 `200` 从未生效，且与配置不符**。
> 表中「20」是**实际值**；重构时**不要依赖形参默认值**。

### 2.2 调用点（全部）

**笔记侧（1 处实际切分）**
- `app/services/note_service.py:116` `chunk_note(sanitize_content(content))` ← 唯一实际调用
- `note_service.py:21,316,366`、`knowledge_search.py:19,244` 只引 `NOTE_RECALL_EXPANSION` 常量（与切分无关）

**知识库侧（2 条路径，都经 `AsyncTextSplitter`）**
- 路径 1（上传流程）：`processor.py:35` 构造 → `processor.py:165` `await self.spliter.split_documents(document)`
- 路径 2（切片队列）：`knowledge_service.py:65` `store.split_documents_sync(...)` → `vector_store.py:493` → `processor.py:79` → `spliter.split_documents_sync(...)`

### 2.3 顺手查实的几处既有问题（**本方案不改，仅记录**）

- ⚠️ **`AsyncTextSplitter` 的整个「语义合并」簇是死代码**（自检扩大）：`_optimize_chunks`（`:157`）
  只被 `split_text`（`:51`，async）调用，而 **`split_text` 与 `split_text_sync`（`:96`）全项目
  无任何调用者**（已 grep 全仓）→ 连带 `_optimize_chunks_sync`（`:113`）、`_calculate_similarity`（`:186`）、
  `_calculate_similarity_sync`（`:138`）、`_cosine_similarity`（`:208`）以及 `embedding_model` 形参
  **全部未产生作用**。语义合并从未生效过。
  ⚠️ 顺带记录一个既存小 bug（**本方案不改**）：`_cosine_similarity` 用 `zip(vec1, vec2)` 累加，
  两向量长度不等时会**静默截断**而不报错。
- ⚠️ 知识库检索 `_search_knowledge_base`（`knowledge_search.py:263`）用 `k=top_k` **未放大**，
  而笔记侧有 `NOTE_RECALL_EXPANSION=3`。
- ⚠️ `app/rag/text_spliter.py` **文件名拼写错误**：`spliter` 少一个 `t`（正确 `splitter`）。
  类名 `AsyncTextSplitter` 与内部 `self.splitter` 均**拼写正确，只有文件名错**。见 §8-E。
- ⚠️ **词根不统一**：知识库用 `split*`、笔记用 `chunk*`（`note_chunker.py` / `chunk_note`），
  同一件事两个词。见 §8-C。

### 2.4 测试覆盖（**关键风险**）

| 侧 | 现有测试 | 评价 |
|---|---|---|
| 笔记 | `tests/test_note_chunking.py`（18 条） | ✅ 覆盖充分，可守住重构 |
| 知识库 | **无** | 🔴 **零测试** —— 重构无保护网 |

> 门禁现状（2026-09-30 **复核实测**）：`ruff check .` 全绿 + `pytest tests/ -q` **286 passed**。
> 全仓 `grep -rn "AsyncTextSplitter\|text_spliter\|split_documents" backend/tests/` **无命中** → 零测试属实。

## 3. 要改什么

> ⚠️ **公共模块的路径与命名尚未拍板**（见 §8-C，建议 C1 = 复用并改名 `text_splitter.py`）。
> 本文其余章节凡写「公共工具模块」，**实际路径以 §8-C 的拍板结果为准**。

**新增** 公共工具模块（路径见 §8-C）：
- `build_char_splitter(size, overlap, separators, keep_separator) -> RecursiveCharacterTextSplitter`
  —— 收敛「构造切分器」这一件事（**同一个类，只是构造参数显式化**）
- `merge_short_chunks(chunks, min_length) -> list[str]` —— 从 `note_chunker.py` **原样搬迁**（纯函数）
- **纯字符切分，不含任何 embedding / 语义合并逻辑**（`_optimize_chunks` 一类不进内核，见 §8-B）
- 两侧参数常量的**声明位置**见 §8-D（若选 D1，知识库参数仍留在 `chroma.yaml`，不"集中"到代码）

**改** `app/rag/note_chunker.py`：
- `chunk_note` 内部改为调用公共模块的 `build_char_splitter(NOTE_CHUNK_SIZE, NOTE_CHUNK_OVERLAP, NOTE_CHUNK_SEPARATORS, keep_separator=True)`
- 参数值、`merge_short_chunks` 行为**完全不变**；`NOTE_RECALL_EXPANSION` 等常量**留在本文件**（检索用，与切分无关）

**改** `app/rag/text_spliter.py`：
- `AsyncTextSplitter.__init__` 内部改用 `build_char_splitter(..., keep_separator=False)`
- **保持**：仍传 `chroma_config` 的值、仍不合并短块、仍不动 `_optimize_chunks`
- 公开签名（`split_documents` / `split_documents_sync` / `split_text`）不变

**新增** `tests/test_async_splitter.py`：
- **前置特征测试（golden）**：对固定输入记录块数 + 每块字符数 + 首尾字符，作为重构后的断言基准

**不改**：`note_service.py`、`processor.py`、`knowledge_service.py`、`vector_store.py`（调用签名不变）。
**不动数据**：不重灌、不改已入库向量。

## 4. 为什么这么改

- 两套逻辑**已在事实上重复**（同一个类、同样的构造姿势），只是没人写明；
- 参数差异（400 vs 1000、True vs False、合并 vs 不合并）是**有意为之**（笔记短、知识库长），
  不该被"统一"掉 —— 所以要**统一实现、不统一参数**；
- 知识库侧零测试，直接重构风险高 → **先补 golden 特征测试**，把现有行为钉死再动。

### 4.1 为什么不是「让笔记直接复用 `AsyncTextSplitter`」

**先澄清**：两者底层**已经是同一个类** —— 两处 import 完全相同
（`note_chunker.py:19` 与 `text_spliter.py:6` 均为 `from langchain_text_splitters import RecursiveCharacterTextSplitter`）。
差别只在外壳，而外壳不通用：

| 障碍 | 说明 |
|---|---|
| 接口不匹配 | `AsyncTextSplitter` 进出都是 `list[Document]`（LangChain 文档对象、带 metadata）；笔记需要 `str → list[str]`，硬套要先包成 Document 再拆 |
| 同步 vs 异步 | 它的方法是 `async`；笔记写入点（`_write_note_vectors`）本就在 `asyncio.to_thread` 里跑，同步纯函数更直接 |
| 默认参数**相反** | 它 `keep_separator=False`（笔记必需 `True`）、`overlap=20`（笔记 `0`）—— 复用它就得覆盖一串默认值，或改它的默认值 = **改知识库行为** |
| 夹带无用物 | 它自带的死代码语义合并（`_optimize_chunks`）、Document 包装，笔记都用不上 |

→ 所以本方案统一的是**最内层**（构造切分器 + 短块合并），**不是外壳**：
知识库保留「Document + 异步」壳，笔记保留「str + 同步」壳，两边共用同一个内核。

## 5. 影响面

| 维度 | 影响 |
|---|---|
| 线上行为 | **无**（参数不变、切分结果不变） |
| 数据 | **无**（不重灌、不重跑） |
| 门禁 | `ruff` + `pytest`（286 现存 + 新增知识库测试） |
| 回滚 | `git revert`（不涉及数据，**无需备份**） |
| 连带 | 无调用方签名变更 |

## 6. 分步执行计划（建议分 3 批）

| 批次 | 内容 | 边界 |
|---|---|---|
| **A** | 建公共工具模块（路径见 §8-C）+ 知识库 **golden 特征测试** | 只新增，不改任何现有行为 |
| **B** | 笔记侧 `note_chunker` 改为调用公共工具 | 用现有 18 条测试守；`ruff` + `pytest` 应仍 286+ |
| **C** | 知识库 `AsyncTextSplitter` 改为调用公共工具 | 用 A 的 golden 测试守；确认逐字节一致 |

**每批独立跑门禁**，A/B/C 之间行为不变，可任意顺序回滚。

## 7. 风险与回滚

| 风险 | 等级 | 处置 |
|---|---|---|
| 知识库切分结果被无意改变 | 🔴 高（原本无测试） | **A 批先补 golden 特征测试**，C 批以它为门禁 |
| 误把 `keep_separator` 统一 → 知识库块内容变 | 🟡 中 | 参数**显式传入**，两侧各自保留（`True`/`False`） |
| `separators or default_separators` 兜底逻辑搬错 → **静默改知识库分隔符** | 🟡 中 | golden 测试在 C 批捕获；重构时保留原兜底语义 |
| 重构后 `Document.metadata` 丢失 | 🟡 中 | 知识库仍走 `split_documents`，metadata 复制逻辑不变 |
| （记录，不改）`_cosine_similarity`（`:208`）`zip` 长度不等时静默截断 | 🟢 低 | 死代码路径，不影响线上 |
| ~~误触发 `_optimize_chunks`~~ | — | **本设计下不可能**：两侧壳各自保留，笔记侧触不到它 → 非风险（自检降级） |

**回滚**：整体 `git revert`；无数据变更，无需重灌。

## 8. 待拍板选项（**请勿替我决定**）

- **A. 范围**：
  - A1（建议）**只做纯重构** —— 两侧参数维持现状，行为逐字节不变，不重灌不重跑；
  - A2 顺带把知识库的 `keep_separator` / 短块合并 / overlap **向笔记看齐** → **行为变更**，
    需重灌 10 篇 + 重跑评测（等于给知识库也做一次"3c"）。
- **B. 死代码 `_optimize_chunks`**：B1 原样保留（本方案默认）／ B2 删除（减少误导）／ B3 接入（**行为变更，另立项**）。
- **C. 公共模块位置与命名** —— 现状是**同一件事用了两个词根**（知识库 `split*` / 笔记 `chunk*`），
  这正是"看起来像两套东西"的原因之一。三种收法：
  - **C1（建议）把 `text_spliter.py` 改名为 `text_splitter.py`**（顺手修正拼写，见 E），
    公共内核（构造切分器 + 短块合并）并入其中，笔记侧改为 import 它。
    → 一个文件、名字正确、无重复；代价是 **2 处引用要改**（`processor.py:10`、`README.md:232`）。
  - C2 新建 `app/rag/text_chunker.py` 装公共内核，`text_spliter.py` **原样不动**（拼写错误保留）。
    → 零改名，但两个文件并存、词根仍不统一。
  - C3 新建 `text_chunker.py` **且**把 `text_spliter.py` 改名修拼写（两件事都做）→ 最彻底，改动面最大。
- **D. 知识库参数存放**：D1 维持 `chroma.yaml`（现状）／ D2 迁到代码常量（与笔记一致，但属**配置变更**）。
- **E. 文件名拼写修正**：`app/rag/text_spliter.py` **文件名拼错了**（`spliter` 少一个 t，正确为 `splitter`）；
  类名 `AsyncTextSplitter` 与内部 `self.splitter` 均**拼写正确，只有文件名错**。
  引用点仅 **2 处**：`processor.py:10`（唯一代码 import）+ `README.md:232`（目录树注释）；
  另有同名图片 `images/text_spliter.png`。→ 改不改请拍板（属**改动**，不在纯重构范围内）。

## 9. 验证方案

1. **门禁**：`cd backend && ./.venv/Scripts/python.exe -m pytest tests/ -q` + `ruff check .`
2. **golden 一致性**：A 批产出的知识库测试，C 批后必须全绿。
   ⚠️ **判据强度（自检补）**：只记「块数 + 每块长度 + 首尾字符」**不构成「逐字节一致」** ——
   块内中间内容变了同样能通过。要真正钉死行为，golden 必须记录**每块完整内容的 `sha256`**；
   §5/§6/§7 中「逐字节不变」的承诺**以该 hash 为准**。
3. **笔记侧回归**：现有 `test_note_chunking.py` 18 条必须全绿
4. **不跑全量评测**（纯重构不改变链路行为；若选 A2 则必须重跑）

## 10. 方案自检记录（2026-09-30，只读核对 + 回填）

**核对方式**：逐条打开被引用的文件，比对行号与断言；门禁实测；全仓 grep 验证引用点。

**① 对账通过（方案与代码一致）**：表中所有行号均**实测命中** ——
`note_chunker.py:19/23/26/31/35/49/53`、`chroma.yaml:8/9/10`、`text_spliter.py:6/51/96/157`、
`note_service.py:21/107/116/316/366`、`knowledge_search.py:19/244/263/271`、
`processor.py:10/35/79/81/165`、`knowledge_service.py:65`、`vector_store.py:493`、`README.md:232`。
调用点分类（笔记 1 处实际切分 / 知识库 2 条路径）**全部属实**；知识库零测试、笔记 18 条测试属实。

**② 本次修正的 4 处（客观错误/表述不清，已回填）**：
1. 🔴 **文件名前后不一致** —— §3/§6 原把公共模块**写死**为 `text_chunker.py`，而 §8-C 尚未拍板
   且**建议 C1（`text_splitter.py`）**。→ 改为「路径以 §8-C 为准」，消除自相矛盾。
2. 🟡 **§3 「两侧参数常量集中声明」预设了 §8-D 选 D2**（代码常量）。→ 加注 D1 时知识库参数仍在 `chroma.yaml`。
3. 🟡 **死代码范围被低估** —— 原只指 `_optimize_chunks`，实为**整个相似度簇 + `embedding_model` 形参**
   （`split_text`/`split_text_sync` 全项目无调用者）。→ 已扩大并补 `_cosine_similarity` 的 `zip` 截断 bug。
4. 🟡 **验证判据过弱** —— 原以「块数+长度+首尾字符」当逐字节判据。→ §9 改为要求**每块 sha256**。

**③ 本次新增的 2 处提醒**：
- **死默认陷阱**：`AsyncTextSplitter` 形参默认 `chunk_overlap=200` 与实际值 `20` 不符且从未生效（§2.1 注）。
- **风险表降级 1 行、新增 2 行**：删去「误触发 `_optimize_chunks`」（本设计下不可能），
  补「`separators or default_separators` 兜底搬错」与「`zip` 静默截断」（§7）。

**④ 未改动**：拍板项 §8（A–E）**原样保留**；代码**一行未动**；未做任何实现性修改。
