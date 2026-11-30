# 死代码审计（2026-09-30）

> 状态：**历史快照（勿当待办）** ｜ 审计：2026-09-30 ｜ 复核：2026-11-18
> 触发：用户质疑「项目里有多少死代码、是不是 AI 改出来的」
>
> 🔴 **2026-11-18 复核：这张清单已经被部分执行，剩余项以
> [`deadcode-cleanup-plan.md`](../decision-tracking/deadcode-cleanup-plan.md) 为准。**
> - 2026-11-16 已清 **A2 清单 20 处 + 2 个死前端端点**（commit `ed8fd2e`，净删 576 行）
> - 本文里的「30 处 / 281 行 / 448 行（4.5%）」是**审计当时**的口径，现在既不是待办数也不是剩余数
> - 仍开的只有三条：A1 `rag_service.py` 整链、A3 剩余端点、A4 六个依赖
> 范围：`backend/app/`（69 个文件 / 10022 行）。`tests/` 与 `eval/` 只作为「引用方」参与判定，不作为被审计对象。

## 1. 结论速览

| 项 | 数值 |
|---|---|
| 完全无人使用的顶层定义（直接死代码，§3.2–§3.5） | **30 处 / 281 行** |
| 整模块孤立（含传递性死代码，§3.1） | **1 个模块 / 167 行**（`app/cache/redis_decorator.py`） |
| 合计死代码量 | **约 448 行 / 10022 行 ≈ 4.5%** |
| **归因：原项目 / 已提交历史** | **32 处 / 32 处 = 100%**（30 个零散定义 + 该模块内 2 个定义） |
| **归因：本轮工作区新增** | **0** |

> **计数口径（可复现）**：零散定义按 AST「定义行数」（`end_lineno - lineno + 1`）计，30 处合计 **281 行**；
> `redis_decorator.py` 整模块按其**文件总行数 167** 计。两数相加 = **448 行**，与 §3 逐条清单一致。
> （2026-09-30 复核：原稿写「32 处 / 约 315 行 + 另约 133 行」无法复现，已按实算值更正，结论量级不变。）

**一句话**：死代码确实不少，但**全部是原项目自带的历史遗留**（初始提交 `9e87204` 与 09-24 的 Agent 化提交），**没有任何一处是本轮（09-25~09-30）改动引入的**。

## 2. 方法与口径

**判定方式**：AST 静态分析（纯标准库，零新增依赖）。
- **定义** = `FunctionDef.name` / `ClassDef.name` / 模块级 `Assign`·`AnnAssign` 的名字
- **使用** = `ast.Name(Load)` + `ast.Attribute.attr` + `Import`/`ImportFrom` 的 `alias` + 字符串常量（覆盖 `__all__` / `getattr` 动态引用）
- **死代码** = 定义存在但「使用集合为空」

**已知局限（结论置信度以此为准）**：
- 静态近似：通过 `getattr(module, 变量名)` 反射调用、或以非字面量拼接名字调用的，会被误判为死。已用「字符串常量也算使用」大幅缓解。
- 只判「定义级」，不判「局部代码块级」（如函数内死分支）。
- 已剔除两类**框架调用**假阳性（见 §4）。

## 3. 真死代码全量清单（30 处定义 / 281 行，另有 1 个整模块 / 167 行）

### 3.1 整模块孤立（1 个）

| 文件 | 行数 | 说明 |
|---|---|---|
| `app/cache/redis_decorator.py` | 167 | **全文件无人 import**。`RedisCache` 类只被同文件的 `cache_with_redis` 使用，而后者也没人用 → 传递性全死。原项目早期的「统一缓存装饰器」，后来各服务各自实现缓存，这套没推广开。内含 2 处注释掉的调试 `print`。 |

### 3.2 未启用的预留能力（7 处）

| 文件:行 | 符号 | 行数 | 说明 |
|---|---|---|---|
| `core/rate_limit.py:57` | `RateLimitMiddleware` | 57 | 中间件类从未挂到 app；**实际生效的是同文件的 `rate_limit` 依赖函数**（路由里大量在用）。 |
| `utils/factory.py:273` | `RerankerModelFactory` | 5 | 原项目的 reranker 工厂，**从未被使用**；真正生效的是 `reorder_service.py`（CrossEncoder）。 |
| `utils/factory.py:282` | `reranker_model` | 1 | 同上，配套的空占位变量。 |
| `services/note_service.py:730` | `get_note_service` | 7 | 单例工厂入口，实际调用方直接 new `NoteService()`。 |
| `services/review_service.py:179` | `get_review_service` | 3 | 同上；模块导出的是 `review_service` 实例。 |
| `utils/vision_service.py:279` | `describe_page` | 23 | 单页多模态描述，实际走批量接口。 |
| `utils/vision_service.py:303` | `describe_page_sync` | 18 | 同上，同步版。 |

### 3.3 重构遗留（Agent 化后未删的旧入口）（1 处）

| 文件:行 | 符号 | 行数 | 说明 |
|---|---|---|---|
| `router/chat_service.py:16` | `handle_agent_query` | 13 | **`chat.py` 实际调用的 6 个 handler 里没有它**（用的是 `handle_rag_query` / `handle_get_session` / `handle_delete_session` / `handle_get_all_sessions` / `handle_get_user_sessions` / `handle_reorder`）。Agent 化改造（`c2072da`）后旧入口被弃用但未删除。 |

### 3.4 重复实现（2 处）

| 文件:行 | 符号 | 行数 | 说明 |
|---|---|---|---|
| `services/note_service.py:34` | `_get_next_interval` | 8 | 艾宾浩斯间隔计算。**`review_service.py:18` 有一份同名实现且在用**（`:87` 调用），这份是副本。 |
| `rag/text_splitter.py:96` | `split_text_sync` | 16 | 知识库切分器里只有它（及其调用链 `_optimize_chunks` 等）用到语义合并，而它本身无调用者。 |

### 3.5 定义了但没用的常量 / 数据模型（20 处）

| 文件:行 | 符号 | 行数 |
|---|---|---|
| `rag/sse_models.py:4/5/6` | `EVENT_RESPONSE` / `EVENT_ERROR` / `EVENT_DONE` | 3 |
| `rag/sse_models.py:61` | `SliceResult.to_dict` | 10 |
| `rag/task_queue.py:60/65/70/79` | `get_completed_count` / `get_total_count` / `is_finished` / `set_finished` | 20 |
| `router/knowledge_service.py:404` | `_calculate_progress` | 6 |
| `agent/agent.py:44` | `subtract_client_response` | 27 |
| `rag/reorder_service.py:170` | `format_reorder_result` | 11 |
| `rag/vector_store.py:124` | `compute_route_score` | 19 |
| `schemas/models.py:32/169/183/188` | `AgentResponse` / `NoteSearchRequest` / `RelatedNotesResponse` / `PageRequest` | 17 |
| `schemas/user_schemas.py:54/60/67/73` | `LoginResponse` / `RegisterResponse` / `ActionResponse` / `UserDetailResponse` | 17 |

> 注：`sse_models.py` 的 `SSEEvent.to_sse` 里把事件名**写死**为 `"progress"`，三个 `EVENT_*` 常量形同虚设 —— 典型「定义了常量但代码里用字面量」。

## 4. 已剔除的假阳性（32 处，不算死代码）

| 类别 | 数量 | 理由 |
|---|---|---|
| FastAPI 路由函数（`chat.py`/`health.py`/`knowledge_router.py`/`note_router.py`/`review_router.py`/`user.py`） | 30 | 通过 `@router.get/post` 装饰器注册，框架按对象注册、不按名字引用，静态扫描必然误报。 |
| LangChain 抽象方法覆写（`empty_retriever.py` 的 `_get/_aget_relevant_documents`） | 2 | 由 `BaseRetriever` 内部回调，属框架调用。 |

## 5. 归因方法与证据

**基准线**：仓库只有 5 个提交 —— `9e87204`（09-05 初始提交 = 原项目）、`c2072da`/`e968fd4`/`b947b67`/`461794e`（09-24）；此后 09-25~09-30 的改动**全部在工作区未提交**。

**判定**：对每一处死代码，执行 `git show HEAD:<file> | grep <symbol>`：
- 符号已在 `HEAD` → **原项目 / 已提交历史**
- 符号不在 `HEAD` → **本轮工作区新增**

**结果**：32/32 全部命中「HEAD 已有」。脚本对 64 处（含假阳性）逐项输出归因，`本轮新增 = 0`。

**交叉验证**：死代码所在文件绝大多数**根本不在 `git status` 的改动列表**中（如 `redis_decorator.py`、`rate_limit.py`、`sse_models.py`、`task_queue.py`、`text_spliter.py`、`vector_store.py`、`chat_service.py`、`vision_service.py`、两个 `schemas`），即工作区与 `HEAD` 逐字节一致。

## 6. 死代码的四种成因（原项目视角）

1. **预留能力未启用** —— 写了通用组件但没推广（统一缓存、限流中间件、reranker 工厂、单例工厂），实际各写各的。
2. **重构遗留** —— Agent 化（`c2072da`）把检索下沉为工具后，旧的服务层入口（`handle_agent_query`）没清。
3. **重复实现** —— 同一逻辑写了两次，只保一处（复习间隔、reranker 工厂 vs `reorder_service`）。
4. **先定义后弃用** —— pydantic 响应模型、SSE 事件常量、队列统计方法：定义了，接口演进后没人用。

> 这是「快速迭代的稳定项目」的典型包袱，而非代码风格冲突的产物。

## 7. 诚实的补充：我碰过的文件里有未清理项（共 3 处，均非我引入）

| 文件:行 | 符号 | 我做了什么 | 是否我引入 |
|---|---|---|---|
| `agent/agent.py:44` | `subtract_client_response` | 我改过 `agent.py`（换 OpenAI 兼容协议） | ❌ 不是。原项目为 Tongyi SDK 写的补丁（`HEAD:34` 已有注释说明），换协议后更无用，但我没删。 |
| `utils/factory.py:273` | `RerankerModelFactory` | 我改过 `factory.py`（新增 `build_openai_compat_chat_model`） | ❌ 不是。`HEAD:191` 已存在；我 3b 接 reranker 走的是 `reorder_service`，没复用它。 |
| `services/note_service.py:34` | `_get_next_interval` | 我改过 `note_service.py`（3c 分块） | ❌ 不是。`HEAD:33` 已存在，是 `review_service.get_next_interval` 的副本。 |

**结论**：这 3 处是「我动过的文件里本来就有的死代码，我没有顺手清理」—— 属于**清理缺失**，不属于**引入**。

## 8. 建议（待拍板，本轮不实施）

死代码本身不影响运行（这也是它能长期留存的原因），但会误导后续判断。可选的处置口径：

- **方案 A（保守）**：只记录，不动。理由：删任何一处都要确认无动态引用，收益是"整洁"而非"正确性"。
- **方案 B（低风险清理）**：只删**整模块孤立 + 零动态引用可能**的项 —— 目前只有 `app/cache/redis_decorator.py`（全文件无人 import，可整体删除）。1 个文件、167 行、零调用点。
- **方案 C（分批清理）**：按 §3 的 4 类分批，每批独立过门禁（`ruff` + `pytest`）、可单独回滚。风险点是 §3.5 的 pydantic 模型需确认无「按字符串序列化」的隐式依赖。

> 另可考虑（与本轮结论无关的**既有隐患**）：`app/cache/redis_decorator.py:41/45` 与 `app/db/db_config.py:84` 有注释掉的代码（`ruff ERA001`），以及 `app/rag/retrievers/empty_retriever.py` 的 `_cosine_similarity` 用 `zip` 比较两向量、长度不等会静默截断（该隐患已随分块工具统一一并核实，原方案文档已移除，详见代码本身与 `tests/test_text_splitter.py`）。

## 9. 本次审计的产物与清理

- 临时扫描脚本 `backend/_deadcode_scan.py`（v1→v3，修正了 2 个自身缺陷）**已删除**，不留在仓库。
- 本报告为唯一交付物。审计全程**只读**，未修改任何代码文件。
