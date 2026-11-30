# 项目内部机制（环境 / 链路 / 已知坑）

> 状态：🟢 有效 ｜ 最后更新：2026-11-18（逐条复核过代码）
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

- `LLM_TYPE=OPENAI_COMPAT` → Agent `deepseek-ai/DeepSeek-V4.1-Flash` @ **SiliconFlow**；
  裁判 `qwen3.8-flash` @ `maas.qianwenaiapi.com`（**与 CHAT 不同源**，这是刻意设计）。
  🔴 **两个角色 2026-11-28 对调过**（此前正好相反）：`BASE_URL / API_KEY / MODEL` 三项要一起换，
  key 不跟端点走就 401。接入点历史：maas → DeepSeek 官方（09-30）→ SiliconFlow（10-20，官方 402 停用）→ 对调（11-28）。
  以 `.env` 的 `CHAT_*` / `JUDGE_*` 为准。
- ⚠️ **只切 `LLM_TYPE`，不动 `EMBED_*` / `VISION_*`** —— 改错 embedding 会 401，检索全瘫。
- ⚠️ **「模型名」≠「API 调用名」**：DeepSeek 官方只收 `deepseek-flash` / `deepseek-v4-pro`
  （传 `deepseek-v4.1-flash` 实测 **400**）；而官方元数据里 `name = DeepSeek-V4.1-Flash` → **同一个模型**。
  SiliconFlow 侧反过来要用**全名** `deepseek-ai/DeepSeek-V4.1-Flash`。换网关时必须重对调用名。
- ✅ **思考开关两家都真的生效**（2026-11-28 实测）：`enable_thinking=false` → `reasoning_content` 为空，
  `true` → 数百字推理。所以 `JUDGE_MAX_TOKENS=4096` 是常规兜底，不再是「关不掉只好给足」。
  ⚠️ 但**走 langchain 时看不到 `reasoning_content`**（OpenAI 兼容层丢弃非标准字段），
  开关为 `true` 时日志里照样显示 0 字 —— 要验只能裸 httpx 直调，别拿日志当证据。
- ⚠️ **三处密钥别混**：`CHAT_API_KEY`（SiliconFlow）/ `JUDGE_API_KEY`（maas）/ `RERANK_API_KEY`（SiliconFlow）。
  🔴 重排原本没配 `RERANK_API_KEY`，回退链只退 `JUDGE_API_KEY`；11-28 对调后它拿到 maas 的 key
  去请求硅基流动 → **401，且 `_rerank_items` 静默降级为向量顺序**（白跑一轮 23 分钟评测才发现）。
  现已显式配置，回退顺序也改成 CHAT 优先。

## 三、检索链路（现行 = Agent 链路）

链路：分块写入 → `_recall_k(5)=20` → 笔记侧抓 60 块（`NOTE_RECALL_EXPANSION=3`）
→ **不再按 note_id 去重** → **距离过滤（拒答地基）** → reranker 重排（输入首行补来源标签）
→ `_take_diverse` 按 rerank 分一篇留一条 → 截 5。

- 🔴 **阈值是分源的，不是单一 1.1**（2026-11-18 复核，`source_formatter.py:99-100`）：
  笔记 `NOTE_DISTANCE_CEILING = 1.155`、知识库 `KB_DISTANCE_CEILING = 1.09`。
- 🔴 **席位上限已删除**（2026-11-29）。`MAX_CHUNKS_PER_DOC` 与 `cap_chunks_per_doc` 一起删掉。
  原注释里那句「61 条样本 Recall 80.3%→82.0%，删了会掉回去」被复核推翻：逐样本是 ↑1/↓0，
  纯噪声，拿 1 条差异支撑全局参数站不住。笔记侧那次调用更是空转（`_search_notes` 本就一篇一条）。
  收敛改到**重排之后**按 rerank 分做（`_take_diverse`），因为用向量距离做多样性决策时信息太少，
  rerank 看到的东西比距离多。实测 Recall@5 90.9%→97.0%，文档覆盖 4.70→5.00 篇/条。
- 🔴 **重排输入补来源标签，默认开**（2026-11-30）。首行前加「【我的笔记】/【知识库文档】」，
  因为候选只有「标题 + 正文」时 reranker 分不清来源，实测 11 条样本的第 1 位来源直接就是错的。
  三方对照：关闭 P@1 41 / 只在第一人称开 43 / 全局开 44~45，取全局。回退设 `RERANK_SOURCE_TAG=0`。
- ⚠️ **不能设块数上限**（静默截断会丢数据）。
- ⚠️ **Markdown 小标题作分隔符已证伪**。
- 🔴 **`_search_notes` 的 `top_k` 同时控制抓取量与返回量**（`items[:top_k]`）→
  用它**看不到「抓 60 块的真实覆盖」**；要数覆盖必须直调
  `notes_store.similarity_search_with_score(...)`（不过阈值、不截断）。
- ⚠️ reranker **不改 `score`**，另加 `rerank_score`；`RERANK_ENABLED` 默认开。
- 🔴 **候选不截断**：`RERANK_CANDIDATE_LIMIT = 40`（等于两源召回上限）。曾按「取前 10」截断，
  三指标全面倒退（Recall 90.9%→81.8%）—— 候选按向量距离排序，同篇的相似块连在一起，
  前 10 条往往只覆盖 3-4 篇。
- 🔴 **两条链路**：长文链路（HyDE + `EnsembleRetriever` 加权融合）**前端不可达** = 阶段一遗产，
  **不是「坏掉」**；`EnsembleRetriever` **无分数**，与「按距离阈值过滤」的根本前提冲突。
  ⚠️ 旧版此处写「`vector_store.py:116` 未传 `preprocess_func` → BM25 中文空转」——
  **已修**（`knowledge_search.py:839` 传了 `tokenize_zh`），但 `BM25_ENABLED` 仍默认 `0`，
  线上不跑这条通道。

## 四、知识处理与向量库

- 两个 collection（`notes_collection` / `rag_collection`），**共用** `data/chromadb`。
- 笔记向量 id = `{note_id}__c{index}`；**必须先 `delete(where={"note_id"})` 再写**，否则留孤儿向量。
- 🔴 知识库**写库前必须 `assign_chunk_ids`**（`source_formatter.py:339`，签名已加 `user_id`），
  否则 Chroma 自动生成 uuid → `source_id` 退化成临时路径 → **二级取全文必失败**。
- ✅ `chunk_id` **含 `user_id`**（`derive_chunk_id`，2026-10 起）：`processor.py:212` 与
  `knowledge_service.py:94` 两处调用都传了 `user_id` ⇒ 两个账号灌同一份文件不会互相覆盖。
  ⚠️ 旧版此处写「只由内容 md5 派生、不含 user_id、线上未修」，**已过期**（2026-11-28 复核）。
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
- **记忆写入与晋升**：`remember` 一律先落 `l2`；易变性按 `kind` 推断
  （`root_cause` / `decision` → `low`，`trap` / `refuted_hypothesis` → `medium`，T3 强制 `medium`）
  —— `low` 是进 L1 的唯一钥匙，读取 ≥3 次后由 `promote()` 补位，L1 上限 8 条 / 300 字。
  **`source` 不由模型选**（2026-11-20）：工具参数已砍掉，对话里得到的一律算 `agent`。
  改前实测三次全部误标 `external` → `T3` → 写进去了也永远进不了 L1。
  提示词写「四类自动记录 + 先 `recall` 查重」，**没有每轮条数上限** ——
  原「一轮最多 1 条」实测对模型无约束力（三件事照样记 3 条），
  且等于逼模型替用户判断哪几条不重要。
  「记一下」按内容分流：坑/结论 → 记忆，状态/灵感 → 碎片。
- ⚠️ **无独立查询改写**（只靠提示词让模型自行换词，且提示词已收紧为**最多重试 1 次**）；
  **无 checkpointer**（每次新建无状态 Agent，历史从 MySQL **全量**读出、无窗口截断）。
- SSE 5 类：`response` / `sources` / `suggestion` / `error` / `done`。
- ⚠️ LangGraph 坑：`wrap_*_call` 必须 `async def` + `await handler(request)`；
  **ContextVar 跨不过子任务边界** → 来源回传用「渲染 / 解析 roundtrip」；
  **来源只认 `ToolMessage`**（模型自写 `[1]` 是幻觉）；`sources` SSE 的**字段名是 `items`**。
- 🔴 **MCP（浏览器）六个坑**（2026-11-15 实测；原 [`../archive/mcp-browser-plan.md`](../archive/mcp-browser-plan.md) §5，该文已归档）：
  ① `/sse` 只是旧版兼容层，正式端点是 **`/mcp`**（Streamable HTTP）—— 能握手、`initialize` 也成功，
  第三步 `notifications/initialized` 才报 400，最容易误判成自己的 client 有 bug；
  ② POST 必须同时声明 `Accept: application/json, text/event-stream`，否则 406；
  ③ `initialize` 返回的 `Mcp-Session-Id` 每个后续请求都要带；
  ④ server 只监听 `[::1]`，用 `127.0.0.1` 连不上（项目其他服务都是 IPv4，沿用习惯会以为服务没起）；
  ⑤ **系统代理会劫持 localhost**：连不存在的端口返回 **502** 而不是连接被拒 → client 必须 `trust_env=False`；
  ⑥ profile 锁：第二次启动报 `Browser is already in use` → 必须带 `--isolated`。

## 六、已知半成品 / 未做

> 🔄 **2026-11-18 逐条复核**：下面这张表原来列了 9 项，其中 5 项已完成，已划掉并给证据；
> 剩下的才是真开口。**别拿旧版清单当待办**。

- ❌ **仍未做**：主动推送与定时提醒（无业务实现）· 中文全文搜索（无 FULLTEXT/MATCH，`find_notes` 仍 `LIKE`）·
  桌面打包部署（`desktop-packaging-plan.md` 仍待拍板）· 限流默认关 ·
  `merge_notes_tool` 仍是按序拼接（无智能整合）·
  **`get_document_detail_tool` 无长度上限**（`agent_tools.py:230-265` 直接返回全文，长文会吃满上下文）·
  **`GET /memory/audit/queue` 待复核队列未做**（`memory_router.py` 只有 6 个接口）·
  记忆 `kind` 无强校验（只 `[:32]` 截断）。
  > 后三项来自已归档的 `feature-optimization-plan.md` 3.3 与 `memory-system-plan.md` §13.4，
  > 2026-11-18 逐条核实仍成立，移交本节继续跟。
- ✅ **已完成（原列在半成品里，2026-11-18 核实）**：
  - ~~改删笔记工具~~ → `update_note_tool` / `delete_note_tool` / `merge_notes_tool` 均已注册（`agent.py:139-145`）
  - ~~Layer 4 答案正确性~~ → 已接入（`report.layer4`，2026-11-17 判 18 条）
  - ~~docx 解析缺陷~~ → `utils/file_handler.py:184-227` 改用 `python-docx`
  - ~~编辑器图片插入无入口~~ → `/note/upload/image` + `TiptapEditor.tsx:503` 已接
  - ~~`/note/assist/stream` 后端有前端无~~ → `endpoints.ts:48` + `notes.ts:assistStream` 已接
  - ~~`GET /chat/sessions` 无 user 过滤~~ → 路径已带 `user_id`，`chat_service.py:24-28` 校验 403

## 七、死代码

- ⚠️ **本节数字已过期，别引用**：原写「30 处 / 281 行 + `redis_decorator.py` 167 行 ≈ 448 行（4.5%）」，
  那是 2026-09-30 的定义级扫描快照。**2026-11-16 已清掉 A2 清单（20 处）与两个死前端端点**
  （commit `ed8fd2e`，净删 576 行），剩余项以
  [`deadcode-cleanup-plan.md`](../decision-tracking/deadcode-cleanup-plan.md) §3 为准
  （A1 `rag_service.py` 357 行 / A3 剩余端点 / A4 六个依赖，均仍待拍板）。
- ⚠️ 历史快照见 [`deadcode-audit.md`](./deadcode-audit.md)（**只作证据，不是待办清单**）。
- ⚠️ 该扫描器的两个坑：`ast.alias` 不是 `Name`；相对导入解析不了。

## 八、两条跨模块教训

- 🔴 **别把「我没改」说成「它没有」**（同类已第五次）→ **断言缺失前必须把调用链 grep 到底**
  （含 `vector_store`、`services/`、`utils/`）；**对 API 要「实际调用」验证**，不能只看 `/models` 列表。
- 🔴 **「接线完成」≠「接线正确」**：切分改造首次重灌后块数 = 纯细切数、最长块 = 粒度，
  说明**合并根本没跑** —— 根因是漏改调用侧。
  **判据：块数 == 纯细切数 且 最长块 == 粒度 ⇒ 合并一定没跑。**
