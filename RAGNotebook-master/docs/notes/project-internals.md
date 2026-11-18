# 项目内部机制（环境 / 链路 / 已知坑）

> 状态：🟢 有效 ｜ 最后更新：2026-10-05
> 作用：承载**实现层**的事实与坑。原先挤在 `.workbuddy/memory/MEMORY.md` 里，
> 而那个文件**超注入上限会被截断**（10-05 出过事故）→ 明细迁到这里，记忆只留索引。
> ⚠️ **口径 / 决策不在这里**：口径看 [`eval-plan.md`](./eval-plan.md)，
> 待拍板看 [`../decision-tracking/README.md`](../decision-tracking/README.md)，
> 评测脚本看 [`../tools/eval-scripts.md`](../tools/eval-scripts.md)。

## 一、环境与启动

- 仓库 remote `https://github.com/Xiaosa-ge1/-.git`；**git 根在外层** `E:\RAGNotebook-master`，
  代码在**内层同名目录**（git 内路径带 `RAGNotebook-master/` 前缀）。
- 栈：FastAPI + LangGraph / React 19 + Vite / MySQL + Redis + ChromaDB。
- 启动 `start_rag.bat`（幂等：Redis 6379 → 后端 8000 → 前端 3001）：
  - ⚠️ **MySQL 3306 不在其中，必须自己先起**
  - ⚠️ 入口是 **`main:app`**（不是 `app.main:app`），须在 `backend/` 下执行
  - ⚠️ **前端是 3001，不是 3000**；账号 `admin/admin1234`
  - 探针 `/health/live`、`/health/ready` —— ⚠️ **HTTP 200 不代表健康，要看 body 里的 `code`**
- 门禁三件套（缺一不可）：
  ```bash
  cd backend
  ./.venv/Scripts/python.exe -m pytest tests/ -q
  ./.venv/Scripts/python.exe -m ruff check app/ eval/ tests/
  ./.venv/Scripts/python.exe ../scripts/docs-health.py
  ```
- ⚠️ **Git Bash 的 PATH 常损坏** → bash 前先 `export PATH="/usr/bin:/bin:/mingw64/bin:$PATH"`。
- ⚠️ **重排后端可切换**（2026-11-05）：`RERANK_PROVIDER=local|api|off`。
  默认 `api` + `openai` 协议 + **`Qwen/Qwen3-Reranker-8B`**（硅基流动 `/v1/rerank`）。
  实测全量初始化后进程 RSS **约 0.94G**（此前 local 模式约 3.5G）。
  🔴 换后端**不需要重标** `RELEVANCE_DISTANCE_CEILING`：重排分数只用于排序
  （`knowledge_search._rerank_items`），拒答用的是向量距离，两者无关。
- ⚠️ **纯文本重排的 `query` 传字符串**，不是 `{"image": ...}`——那是
  `Qwen3-VL-Reranker` 的多模态入参格式，抄错会静默降质。
- ⚠️ 仅 `local` 模式加载 reranker 需 `KMP_DUPLICATE_LIB_OK=TRUE`（Windows OpenMP 冲突），实测走 CUDA。
- ⚠️ 本环境 `wmic` / PowerShell 取数不可用 → 内存要靠 `GlobalMemoryStatusEx`（实现见 `eval/precheck.py`）。

## 二、模型配置

- `LLM_TYPE=OPENAI_COMPAT` → Agent `qwen3.8-flash` @ `maas.qianwenaiapi.com`；
  裁判 `deepseek-flash` @ **DeepSeek 官方**（**与 CHAT 不同源**，这是刻意设计）。
- ⚠️ **只切 `LLM_TYPE`，不动 `EMBED_*` / `VISION_*`** —— 改错 embedding 会 401，检索全瘫。
- ⚠️ **「模型名」≠「API 调用名」**：官方只收 `deepseek-flash` / `deepseek-v4-pro`
  （传 `deepseek-v4.1-flash` 实测 **400**）；而官方元数据里 `name = DeepSeek-V4.1-Flash` → **同一个模型**。
- ⚠️ **官方端点关不掉思考** → `JUDGE_MAX_TOKENS=4096` 兜底（思考吃 token，给小了会截断成空返回）。
- ⚠️ **CHAT / JUDGE 共用同一 key** → 额度绑在一起。`probe_quota` 探到 200 **不代表裁判有额度**。

## 三、检索链路（现行 = Agent 链路）

链路：分块写入 → `_recall_k(5)=20` → 笔记侧抓 60 块（`NOTE_RECALL_EXPANSION=3`）
→ 按 `note_id` 去重取最小距离块 → **阈值 1.1 过滤（拒答地基）** → reranker 重排 → 截 5。

- ⚠️ **不能设块数上限**（静默截断会丢数据）。
- ⚠️ **Markdown 小标题作分隔符已证伪**。
- 🔴 **`_search_notes` 的 `top_k` 同时控制抓取量与返回量**（`items[:top_k]`）→
  用它**看不到「抓 60 块的真实覆盖」**；要数覆盖必须直调
  `notes_store.similarity_search_with_score(...)`（不过阈值、不截断）。
- ⚠️ reranker **不改 `score`**，另加 `rerank_score`；`RERANK_ENABLED` 默认开。
- 🔴 **两条链路**：长文链路（HyDE + `EnsembleRetriever` 加权融合）**前端不可达** = 阶段一遗产，
  **不是「坏掉」**；`vector_store.py:116` **未传 `preprocess_func`** → BM25 中文空转；
  且 `EnsembleRetriever` **无分数**，与「阈值 1.1」的根本前提冲突。

## 四、知识处理与向量库

- 两个 collection（`notes_collection` / `rag_collection`），**共用** `data/chromadb`。
- 笔记向量 id = `{note_id}__c{index}`；**必须先 `delete(where={"note_id"})` 再写**，否则留孤儿向量。
- 🔴 知识库**写库前必须 `assign_chunk_ids`**（`source_formatter.py:151`），
  否则 Chroma 自动生成 uuid → `source_id` 退化成临时路径 → **二级取全文必失败**。
- ⚠️ `chunk_id` 只由内容 md5 派生、**不含 user_id** → 同语料灌两个账号会互相覆盖。
  评测侧已修，**线上未修**。
- ⚠️ `ALIYUN_ACCESS_KEY_SECRET` 三处共用（embedding / vision / 旧分支）。

## 五、Agent 链路

- = LangChain `create_agent`（LangGraph 运行时）：`model` ↔ `tools` 条件路由，
  **无工具调用即结束**；⚠️ **不是手写 StateGraph**。兜底 `ToolCallLimitMiddleware(run_limit=10)`。
- **20 个工具**（以 `AgentFactory._get_default_tools()` 为准）：检索 2（`search_knowledge_tool` /
  `find_notes_tool`）+ 取全文 + 今日回顾 / 标记复习 + 笔记增改删合并 4 + 碎片 + 关联推荐 +
  计划 4 + 记忆 3（`remember`/`recall`/`forget`）+ 当前时间 + 技能加载。
  - 🔴 **两个检索工具按「要内容还是要条目」分**（2026-11-17 改定）：
    要**内容 / 引用**（讲了什么、结论、怎么做）→ `search_knowledge_tool`（top-k 片段 + `[n]`），
    哪怕能指名到篇也优先它，一步就够；
    要**条目 / 数量 / 定位**（哪几篇、几篇、取全文、改删合并）→ `find_notes_tool`
    （SQL 全量 + 计数 + `note_id` + 末尾来源行）。「能不能指名到篇」只决定 `find_notes` 是否可行。
    两者**共用同一张本轮编号表**（`configurable.source_index`），可串联：定位 → 取全文。
    `find_notes_tool` 取代了只给统计的 `get_note_stats_tool`（2026-11-05）。
- ⚠️ **无独立查询改写**（只靠提示词让模型自行换词 ≤2 次）；**无 checkpointer**
  （每次新建无状态 Agent，历史从 MySQL **全量**读出、无窗口截断）。
- SSE 5 类：`response` / `sources` / `suggestion` / `error` / `done`。
- ⚠️ LangGraph 坑：`wrap_*_call` 必须 `async def` + `await handler(request)`；
  **ContextVar 跨不过子任务边界** → 来源回传用「渲染 / 解析 roundtrip」；
  **来源只认 `ToolMessage`**（模型自写 `[1]` 是幻觉）；`sources` SSE 的**字段名是 `items`**。

## 六、已知半成品 / 未做

- ❌ **未做**：主动推送与定时提醒 · 中文全文搜索 · 改删笔记工具 · **Layer 4 答案正确性** · 部署。
- ⚠️ **半成品**：**docx 解析有缺陷**（`utils/file_handler.py:132-144` 用 `TextLoader` 读二进制 docx）·
  编辑器图片插入无入口 · `/note/assist/stream` 后端有前端无 · 限流默认关 ·
  `GET /chat/sessions` 无 user 过滤。

## 七、死代码

- 审计结论见 [`deadcode-audit.md`](./deadcode-audit.md)：30 处 / 281 行 + `redis_decorator.py` 167 行
  ≈ **448 行（4.5%）**，**100% 原项目遗留、本轮新增 0**；处置口径**待拍板**。
- ⚠️ 该扫描器的两个坑：`ast.alias` 不是 `Name`；相对导入解析不了。

## 八、两条跨模块教训

- 🔴 **别把「我没改」说成「它没有」**（同类已第五次）→ **断言缺失前必须把调用链 grep 到底**
  （含 `vector_store`、`services/`、`utils/`）；**对 API 要「实际调用」验证**，不能只看 `/models` 列表。
- 🔴 **「接线完成」≠「接线正确」**：切分改造首次重灌后块数 = 纯细切数、最长块 = 粒度，
  说明**合并根本没跑** —— 根因是漏改调用侧。
  **判据：块数 == 纯细切数 且 最长块 == 粒度 ⇒ 合并一定没跑。**
