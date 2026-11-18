# 死代码处置清单（2026-10-29 复核）

> 状态：🟡 **部分执行** —— 2026-11-16 已清 A2 清单与两个死前端端点（见 §7），A1 / A3 剩余 / A4 依赖仍待拍板
> 原始状态：本文只做清点，代码零改动
> 范围：`backend/app/` 71 个模块、`front/src/` 全部 ts/tsx、`pyproject.toml` 40 项直接依赖
>
> 🔴 **2026-11-18 复核：清点基数已变，A1/A3/A4 仍未执行。**
> - 范围：`backend/app` 现 **101 个 .py**（原 71）、`pyproject.toml` 现 **41 项直接依赖**（原 40）
>   ⇒ 这张表**可能漏项**，动手前必须重扫，不要照单执行。
> - 三条判定已被代码推翻：① L100「活跃 prompt 只有 3 个」—— `prompt.yaml` 现 **7 个键**，
>   `daily_summary_prompt` / `write_assistant_prompt` 都在用；② L95「`reorder_prompt` 零引用」——
>   该键**早已删除**，条目作废；③ L119「`torch` 被 `reorder_service.py` 真实使用」——
>   重排已切 API，该文件现无 torch 引用，**torch 能不能删要重新判**。
> - 「约 700 行 + 6 依赖 + 180M」仍是**预测不是实测**（11-16 清 A2 实删 576 行）。
> 关系：**接续** [`../notes/deadcode-audit.md`](../notes/deadcode-audit.md)（2026-09-30 审计），**不替代**它。
> 那份留作历史快照（含归因证据），本文是它的可执行处置版。

---

## 0. 为什么不能直接用 09-30 那份

那份审计做的是**定义级**扫描：一个符号有没有被任何地方引用。它做得很干净（32 处、归因 100% 是原项目），但留下三个空白：

| 空白 | 后果 | 本文怎么补 |
|---|---|---|
| 不判**链路可达性** | 某个类被 import 了、符号算"活"，但它的唯一入口没人调用 | 补「路由 → service → 模型」的可达性检查 |
| 不判**依赖与资源** | `unstructured`、`torchvision` 这类装了没用的包完全看不到 | 补 pyproject 直接依赖的逐个引用核对 |
| 行号已过期 29 天 | 直接照着删会删错行（`factory.py:273` 现在在 363） | 全部重新测量 |

§7 有逐项对照表。

---

## 1. 结论速览

| 类别 | 项数 | 规模 | 处置 |
|---|---|---|---|
| **A 可删** | 4 组 | 约 **700 行**代码 + 6 个直接依赖 | 建议删，见 §3 |
| **B 待补** | 5 项 | 后端完整、前端未接 | 要么接上要么放弃，见 §4 |
| **C 保留** | 14 项 | 看着像死，删了会坏 | **不要动**，见 §5 |
| **D 合并** | 3 对 | 同一逻辑两处实现 | 合并不是删，见 §6 |

**一句话**：真正能删的是「一整条旧架构 + 一堆零引用定义 + 一批装了没用的包」，处理完约减 700 行、减 6 个直接依赖；但**有 14 项长得像死代码、实际不能删**，照 §5 的清单放过。

---

## 2. 判定方法

三条线并行，任一条命中才进 A 类：

1. **符号级**：AST 提取全部 `def` / `class` / 模块级赋值，检查名字在全项目（`app` + `main.py` + `eval`）出现次数，仅定义处 = 零引用。
2. **链路级**：从 `main.py` 的 `include_router` 出发，看每个 HTTP 入口 → service 方法 → 模型实例是否形成完整可达链；再对照前端是否真的发这个请求。
3. **依赖级**：读 `pyproject.toml` 的 dependencies，逐个核对源码里有无对应的 `import`。字符串引用（SQLAlchemy 的 `mysql+aiomysql`、FastAPI 的 multipart）单独判，不算零引用。

**已知局限**（沿用旧审计）：静态近似，`getattr` 反射、动态拼名会被误判为死；只判定义级，不判函数内死分支。

---

## 3. A 类：可删

### A1. 整文件（1 个，357 行）

| 文件 | 行数 | 为什么死 |
|---|---|---|
| `app/rag/rag_service.py` | **357** | 全项目唯一 import 是 `router/chat_service.py:8`；该类只被 `handle_rag_query`（`:32`）实例化；而 `handle_rag_query` 只挂在 `/chat/rag/query`（`chat.py:42`）；前端 `endpoints.ts:15` 定义了 `ragQuery` 常量却**零引用、零字符串直写** ⇒ 整条链无入口 |

**这条链里包含什么**：`_init_chain()` 的摘要链（1 次 chat 调用）、`generate_hypothetical_document()` 的 HyDE（1 次 chat 调用）、`retrieve_document()`、`initialize_retriever()`。全部随之失效。

⚠️ 删前必须确认：**有没有人用 curl / Postman 调过 `/chat/rag/query`**。如果有，它对你就是活的，只能标「未接入前端」。

### A2. 死函数 / 死方法（19 行表格，约 362 行）

> ⚠️ **2026-11-16 已执行本表绝大多数条目**（含后来因入口删除而失效的 `reorder_documents`）。逐项现状以 §7 为准，本表保留当时的判断依据。

| 位置 | 符号 | 约行数 | 补充 |
|---|---|---|---|
| `utils/factory.py:363` | `RerankerModelFactory` | 5 | 零实例化，`generator()` 直接 `return None` |
| `utils/factory.py:370-373` | `chat_model` / `embed_model` / `reranker_model` / `vision_model` 四个模块级全局 | 4 | 全项目零 `from ... import` 引用，只是看起来像单例 |
| `rag/reorder_service.py:128` | `ReorderService.reorder_documents` | 79 | 唯一调用方是 `chat_service.handle_reorder`（`/chat/reorder`），前端零调用。**真正跑的重排走 `knowledge_search._rerank_items`，只借用本类的 `.model` 属性** |
| `rag/reorder_service.py:207` | `format_reorder_result` | 14 | 零调用 |
| `utils/vision_service.py:279` | `describe_page` | 23 | 实际走批量版 `describe_pages_batch` |
| `utils/vision_service.py:303` | `describe_page_sync` | 18 | 同上 |
| `core/rate_limit.py:57` | `RateLimitMiddleware` | 57 | 从未挂载（`main.py:39` 是注释掉的 `# app.add_middleware(...)`）；实际生效的是同文件的 `rate_limit` 依赖函数 |
| `rag/task_queue.py:60/65/70/79` | `get_completed_count` / `get_total_count` / `is_finished` / `set_finished` | 24 | `TaskQueue` 本体在用（`knowledge_service.py:16`），四个统计方法零调用 |
| `rag/vector_store.py:124` | `compute_route_score` | 19 | 零调用 |
| `router/knowledge_service.py:406` | `_calculate_progress` | 6 | 零调用（进度改走别的实现） |
| `services/note_service.py:55` | `_get_next_interval` | 9 | **`review_service.py:18` 有同名实现且在用**（`:87`），这份是副本 |
| `services/note_service.py:794` | `get_note_service` | 7 | 调用方直接 `NoteService()` |
| `services/review_service.py:179` | `get_review_service` | 3 | 模块导出的是 `review_service` 实例 |
| `router/chat_service.py:16` | `handle_agent_query` | 13 | `chat.py` 实际用的 6 个 handler 里没有它 |
| `rag/text_splitter.py:108` | `split_text_sync` | 16 | 零调用 |
| `db/redis_config.py:72/81` | `get_redis_cache_str` / `get_redis_cache_json` | 18 | 两个包装函数零调用 |
| `rag/sse_models.py:4-6, 61` | `EVENT_RESPONSE` / `EVENT_ERROR` / `EVENT_DONE` + `SliceResult.to_dict` | 13 | 三个常量形同虚设（`to_sse` 把事件名写死为 `"progress"`），`to_dict` 零调用 |
| `schemas/models.py:32/169/183/188` | `AgentResponse` / `NoteSearchRequest` / `RelatedNotesResponse` / `PageRequest` | 17 | 四个 pydantic 模型零引用 |
| `schemas/user_schemas.py:54/60/67/73` | `LoginResponse` / `RegisterResponse` / `ActionResponse` / `UserDetailResponse` | 17 | 同上 |

⚠️ `schemas` 那 8 个模型删前需确认：FastAPI 的 `response_model=` 若按字符串引用（前向引用）会漏判。已确认这些类名在 `app` 内出现次数均为 1（仅定义处），可以删。

### A3. 死资源（4 个 prompt + 3 个前端常量）

| 资源 | 状态 |
|---|---|
| `app/config/prompt.yaml` → `rag_summary_prompt` | 仅 `rag_service.py:18` 使用，随 A1 一起失效 |
| `app/config/prompt.yaml` → `reorder_prompt` | **零引用**，只在 `prompt_loader.py:15` 的注释里被提到 |
| `app/config/prompt.yaml` → `report_prompt` | 唯一引用是 `prompt_loader.py:37` 的 `if __name__ == '__main__'` 调试行 |
| `app/config/prompt.yaml` → `write_assistant_prompt` | 见 §4，取决于写作助手去留 |
| `front/src/api/endpoints.ts` → `ragQuery` / `reorderDocuments` / `getAllSessions` | 三个常量零引用（同名的路径字符串也不存在） |

**活跃的 prompt 只有 3 个**：`main_prompt`、`auto_tag_prompt`、`review_question_prompt`。
（`autocomplete_prompt` 已于 2026-11-06 随内联补全一并删除。）

### A4. 死依赖（6 项，其中 3 项体积可观）

| 包 | 实测体积 | 依据 |
|---|---|---|
| `unstructured[all-docs]` | 本体 6.2M，但连带 `spacy` **85M** + `onnxruntime` **36M** + `matplotlib` **20M** 等，合计 **150M+** | 全项目**零 import**。PDF 走 PyMuPDF、docx/pptx 走 python-docx/pptx，都不经过它 |
| `torchvision` | **26M** | 零 import。视觉理解走 API（qwen-vl-max），本地不需要 |
| `torchaudio` | **7.2M** | 零 import。项目无音频能力 |
| `langchain-dashscope` | 小 | 零 import。`dashscope` 是直接用的 |
| `pypdf` | 小 | 零 import。PDF 全程 `fitz`（PyMuPDF） |
| `requests` | 小 | 零 import。HTTP 走 `httpx` / `aiohttp` |

**另两项建议移位而非删除**：

- `langgraph-cli[inmem]` —— 开发期 CLI，运行时不需要，移到 dev 依赖组
- `accelerate` —— 只被 `torch` 生态用，随 rerank 方案一起决定（见 §5）

🔴 **`torch` 不在 A 类**。它现在被 `sentence-transformers` 真实使用（`reorder_service.py:108`），去留取决于「rerank 换不换 API」，那是
[`desktop-packaging-plan.md`](./desktop-packaging-plan.md) 的 P2，不是死代码问题。**两份文档不要混着做。**

---

## 4. B 类：后端有、前端没接（做完一半的功能）

这四个接口在后端都是完整的，前端**不调用也没有字符串直写**。它们不是死代码，是**未完成的功能**。

> ✅ `/note/assist/stream` 已于 2026-11-06 接入（编辑器选中文本 → BubbleMenu → 扩写/缩写），
> 已从本表移出；剩余四项仍待处置。

| 接口 | 后端位置 | 前端 | 接上的成本 |
|---|---|---|---|
| `/note/{id}/export` | `note_router.py:323` | 零调用 | 中。需要确认导出格式与下载交互 |
| `/user/refresh-token/` | `user.py:151` | 零调用 | **低但优先级高**：现在 token 过期只能重新登录 |
| `/knowledge/md5/clear` | `knowledge_router.py:76` | 零调用 | 低。管理类操作，可选 |
| `/knowledge/images/all/{md5}` | `knowledge_router.py:243` | 零调用 | 低。批量取图，可选 |

🔴 **写作助手最可惜**：`write_assistant_prompt` 有完整模板、`assist_stream` 支持扩写/缩写两种动作、SSE 也是通的，只差前端一个入口。**它同时也是「对话模型 7 个调用点」里唯一的闲置项——接上就从 4 个活跃调用点变 5 个。**

> 另有一处**该用常量却写了字面量**：`front/src/pages/AIChat.tsx:302` 直接写 `'/chat/agent/query/stream'`，绕过 `endpoints.agentQueryStream`。这不影响运行，但改接口时要改两处。

---

## 5. C 类：看着像死，其实不能删

**这一节是本文最重要的部分。** 静态扫描会把下面这些全报成死代码，但它们都是活的。

| 项 | 为什么不能删 |
|---|---|
| `ChatModelFactory` / `EmbedModelFactory` / `VisionModelFactory` | 被 `background_init.py:61` 实例化，产物 `init_manager.chat_model` 服务 3 个后台功能（打标签、写作、复习题）。**删了这 3 个功能全挂**（内联补全已于 2026-11-06 移除，原为 4 个） |
| `agent._create_chat_model`（`agent.py:129`） | Agent 主对话的唯一模型来源。与上面**重复但不冗余**，见 §6 |
| `agent._NormalizedTongyi`（`agent.py:31`） | 修 Tongyi SDK 流式 `tool_calls` 的补丁。当前 `LLM_TYPE=OPENAI_COMPAT` 走不到，但切回阿里云官方接口时必须 |
| `ChatModelFactory` 的 ALIYUN / OLLAMA 分支 | 配置可切换，删了就没退路 |
| `EmptyRetriever._get_relevant_documents` / `_aget_relevant_documents` | LangChain `BaseRetriever` 的抽象方法覆写，框架回调，静态扫描必然误报 |
| `processor.py:60/79` 的 `pdf_loader` / `pdf_loader_sync` | 纯文本回退。正常路径 `md5_hex` 和 `user_id` 必然有值会走多模态，但这是兜底分支 |
| `aiomysql` | 通过 URL 字符串 `mysql+aiomysql://`（`db_config.py:15`）引用，不 import |
| `python-multipart` | FastAPI 解析文件上传表单的运行时依赖，不 import |
| `python-magic` / `python-magic-bin` | 文件类型嗅探，`file_handler` 间接使用 |
| `rank-bm25` | `langchain_community` 的 `BM25Retriever` 内部依赖，不 import |
| `passlib` + `bcrypt` | 密码哈希（`auth_utils.py:25` 的 `CryptContext(schemes=["bcrypt", ...])`），bcrypt 是它的后端 |
| `email-validator` | `pydantic[email]` 的 `EmailStr` 运行时校验依赖 |
| `PIL` / `imagehash` | 视觉侧感知哈希去重（`vision_service.compute_image_hash`） |
| `uvicorn` | 启动命令 `uvicorn main:app` 调用，`launcher.py` 也 import |

---

## 6. D 类：重复实现（合并不是删）

| 重复对 | 差异 | 合并建议 |
|---|---|---|
| `factory.ChatModelFactory` ↔ `agent._create_chat_model` | 后者多两件事：接受 `custom_model`、ALIYUN 分支返回 `_NormalizedTongyi` | 可合，统一到 `_NormalizedTongyi`（它是子类，行为超集）。**但 `top_p=0.7` 两处都绕过 `_default_sampling`，合并时不要"顺手"改成 0.9**——那会改变 4 个后台功能的输出风格，属于行为变更 |
| `note_service._get_next_interval` ↔ `review_service.get_next_interval` | 逻辑完全相同，`INTERVALS = [1,2,4,7,15,30]` 也各存一份 | 删前者（A2 已列），只留 `review_service` 那份 |
| `knowledge_search._predict_rerank_scores` ↔ `ReorderService.reorder_documents` | 同一 CrossEncoder 两种调法；前者在 `knowledge_search.py:580` 直接 `import torch` 调 `model.predict`，绕过后者的异常处理与 thinking_callback | 不合并。前者是热路径（只要分数），后者是接口封装（要完整结果）。**但如果删掉 `reorder_documents`，这条"重复"自动消失** |

---

## 7. 与 09-30 审计的逐项对照

| 旧审计条目 | 现状 | 说明 |
|---|---|---|
| `app/cache/redis_decorator.py`（167 行，整模块孤立） | ✅ **已删除** | 目录已不存在。旧审计的「方案 B」已被执行 |
| `RerankerModelFactory` | ✅ **已删除** | 行号 `273` → **`363`** |
| `reranker_model` 全局变量 | ✅ **已删除** | 行号 `282` → **`372`**，现共 4 个全局变量 |
| `describe_page` / `describe_page_sync` | ✅ **已删除** | 行号未变（279 / 303） |
| `get_note_service` / `get_review_service` | ✅ **已删除** | 730 → **794** / 179 未变 |
| `handle_agent_query` | ✅ **已删除** | `chat_service.py:16` 未变 |
| `_get_next_interval` | ✅ **已删除** | 34 → **55** |
| `split_text_sync` | ✅ **已删除** | 96 → **108** |
| `format_reorder_result` | ✅ **已删除** | 170 → **207** |
| `compute_route_score` | ✅ **已删除** | 124 未变 |
| `_calculate_progress` | ✅ **已删除** | 404 → **406** |
| `task_queue` 四个方法 | ✅ **已删除** | 60/65/70/79 未变 |
| `EVENT_*` 三个常量 + `to_dict` | ✅ **已删除** | 4/5/6、61 未变 |
| `schemas` 8 个 pydantic 模型 | ✅ **已删除** | 行号全部未变 |
| `RateLimitMiddleware` | ✅ **已删除** | `rate_limit.py:57` 未变 |
| `subtract_client_response` | ⚠️ **旧审计判错了** | 它是 `_NormalizedTongyi` 的方法覆写，由 Tongyi SDK 内部回调 ⇒ **框架调用，不是死代码**。只是当前配置走不到 |
| **旧审计完全没发现的四类** | — | ① `rag_service.py` 整条链路死（定义级扫描看不见）② 4 个死 prompt ③ 6 个死依赖 ④ 5 个后端有前端没接的接口 |

**旧审计的空白不是执行不力，是口径限制**：定义级扫描天然看不到「被 import 但无人调用」和「装了但没 import」。

---

## 8. 建议执行批次

按风险从低到高，每批独立可回滚。

| 批次 | 内容 | 验证 | 风险 |
|---|---|---|---|
| **B1** | A2 全部 19 行死函数 + A3 的 3 个 prompt 键 + 3 个前端常量 | `ruff check` + `pytest` + 前端 `tsc --noEmit` | **极低**。全部零引用 |
| **B2** | A4 的 6 个依赖（先动 `unstructured` / `torchvision` / `torchaudio`） | 重建 venv → 上传 PDF/docx/pptx 各一份 → 检索一次 → 跑一遍 `app` 启动 | **低**。若报 import 错误说明漏判，回滚 `pyproject.toml` 即可 |
| **B3** | A1 删 `rag_service.py` + `rag_summary_prompt` + `/chat/rag/query` 路由 + `handle_rag_query` | 需先确认无外部调用 → 全站冒烟（登录/问答/笔记/知识库） | **中**。删的是活接口，但无人调用 |

**不建议一次做完。** B1 和 B2 之间没有依赖，可以合并成一批；B3 必须单独做，因为它删的是「能返回 200 的接口」。

**B2 的量化收益**：`unstructured` 连带 150M+、`torchvision` 26M、`torchaudio` 7.2M ⇒ 约 **180M**，这直接落在
[`desktop-packaging-plan.md`](./desktop-packaging-plan.md) 的安装包体积账上。**但注意：打包方案里 `torch` 的 3.9G 才是大头，那要靠换 rerank，不是靠本文。**

---

## 9. 待拍板

| # | 问题 | 选项 | 建议 |
|---|---|---|---|
| 1 | `/chat/rag/query` 有没有外部调用方 | ① 没有，按 B3 删 ② 有，标「未接入前端」保留 | 先确认再动。删了无法恢复语义（只能从 git 找） |
| 2 | 写作助手（`/note/assist/stream`）接上还是删掉 | ① 接前端（后端零改动，约一个浮层） ② 后端一起删 | ~~**建议接上**~~ → **已定：接上并完成（11-06）**，编辑器 BubbleMenu 两个按钮 |
| 3 | `/note/{id}/export`、`/knowledge/md5/clear`、`/knowledge/images/all` 三个 | ① 都删 ② 都保留待接 | 可先保留，不占运行成本，只是"看起来有功能其实没有" |
| 4 | 死依赖清理的时机 | ① 现在做 ② 等 P2（rerank 换 API）一起做 | **建议分开**。改依赖影响启动，改 rerank 影响评测基线，两个一起做会分不清是谁的问题 |
| 5 | `ChatModelFactory` 与 `_create_chat_model` 要不要合并 | ① 合 ② 保持 | 保持也可以。合了以后加设置页只需改一处，收益在未来 |

---

## 10. 验证方式

每条都要能独立跑，不依赖上一条：

```bash
# 符号级：确认删除后无残留引用
grep -rn "RerankerModelFactory\|format_reorder_result\|describe_page_sync" backend/app

# 链路级：确认接口还活着（B3 之前）
curl --noproxy '*' -X POST http://127.0.0.1:8000/chat/rag/query \
  -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
  -d '{"query":"测试"}'

# 依赖级：确认没有漏判的 import
cd backend && .venv/Scripts/python.exe -c "import app.main" 2>&1 | tail -5

# 前端：确认没有引用已删常量
cd front && npx tsc --noEmit
```

---

## 11. 与其他文档的边界

- **本文不管 `torch`**。torch 的去留由 [`desktop-packaging-plan.md`](./desktop-packaging-plan.md) 的 P2 决定（rerank 换 API），那会连带让 `sentence-transformers` / `accelerate` 一起消失。
- **本文不管评测基线**。删 A1 不影响任何评测数字（它从未被评测跑到），但如果动了 rerank 就完全不同。
- [`../archive/eval-next-steps-log.md`](../archive/eval-next-steps-log.md) §1 的 D 条「**reranker 未用于 Agent 检索路径**」是 **3b 之前的现状**。3b 之后 `knowledge_search._rerank_items`（`:585`）已接入重排，该条对当前代码**不成立** —— 但仍保留在归档里作为演进记录，不要删改。
- [`../notes/deadcode-audit.md`](../notes/deadcode-audit.md) 的 §5（归因证据）和 §7（我碰过的文件里未清理项）**仍然有效**，不要因为行号过期就整篇否定。
