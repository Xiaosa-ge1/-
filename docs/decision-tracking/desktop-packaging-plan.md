# 桌面打包方案（第一档：存储本地 · 推理走 API）

> 状态：🟡 **方案待拍板** ｜ 创建：2026-10-29 ｜ 复核：2026-11-18
>
> 🔴 **2026-11-18 复核：P2 已实施（但实现不同），P1/P3/P5 仍未动**
> - L190「换 reranker 后 94.12% 不可比」→ 94.12% 本身已被 11-17 的 **91.56%** 取代，这句只剩「换模型要重测」的方法论意义。
> - P2（重排换 API）**已完成**：`rerank_api.py` 走 SiliconFlow `/v1/rerank`（非 DashScope gte-rerank 唯一路径）。
> - 仍未做：P1（SQLite 分支，全仓无 `DB_TYPE`）、P5（PyInstaller/Inno，无 `.spec`）、
>   `memory_cache.py` + `CACHE_BACKEND`（仍直连 Redis）、`secret_store.py`（`api_key` 仍是明文列）。
> - 「删依赖后约 1.4G / 压缩 300–400MB」仍是**估算**：依赖一个未删（`torch` 3.9G 仍在 site-packages）。
> 目标产物：一个可安装、双击即用、数据存本地、用户自填 API Key 的桌面软件

---

## 0. 已定的前提

以下三条由用户拍板，本方案不再讨论：

1. **分发形态 = 本地安装包**，不是网站、不是 Docker 包。
2. **隐私口径 = 第一档**：数据（笔记/文档/向量）存本地，推理走云端 API。
3. **reranker 换云端，去掉 torch。**

⚠️ 第 2 条有一个**必须对外明示**的后果：用户上传的文档原文、检索片段、提问内容
**都会发送给 API 提供商**。软件内必须写清楚这一点，不能宣传成「数据完全不出本地」。
准确的表述是「**数据只存在你电脑上，但问答时会发送给模型服务商**」。

---

## 1. 现状核实

### 1.1 阻断项（不解决就装不上）

| # | 位置 | 现状 | 后果 |
|---|---|---|---|
| 1 | `backend/app/db/db_config.py:15-20` | URL 硬编码 `mysql+aiomysql://`，含 `pool_size=10` | 用户机器没 MySQL → 启动即失败 |
| 2 | `backend/app/db/db_config.py:38-71` | 手写 `_MYSQL_TYPE_MAP` + `ALTER TABLE ADD COLUMN` 迁移 | 类型映射是 MySQL 专用，SQLite 下 DDL 不成立 |
| 3 | `backend/app/rag/reorder_service.py:99,158` | `import torch` | 依赖 3.9G 的 torch |
| 4 | `backend/app/rag/reorder_service.py:221` | **模块级** `reorder_service = ReorderService()` | import 该模块即加载 torch；且 `__init__` 里 `resolve_model_path()` 在未配环境变量时**直接抛错**，导致模块导入失败 |
| 5 | `backend/app/rag/knowledge_search.py:578-584` | `_predict_rerank_scores` 直接 `import torch` + `model.predict` | 绕过 `reorder_documents`，改造时**必须一并处理**，否则漏改 |
| 6 | `backend/app/core/background_init.py:94-99` | 启动时 `check_and_download_reranker_model()` + `ReorderService()` | 无网络/无模型时启动挂起或失败 |
| 7 | `backend/main.py:71` | 只 `mount("/media")`，未托管 `front/dist` | 必须另开前端进程 |
| 8 | `backend/app/core/background_init.py:64` | `chat_model` 启动时创建一次并缓存 | 改 Key 后不重启不生效 |
| 9 | `front/src/pages/Settings.tsx` | 68 行，只有一个标题 | 没有填 Key 的界面 |
| 10 | `start_rag.bat:20` | 硬编码 `E:\Redis-7.4.3-Windows-x64-msys2` | 别人机器上必然不存在 |

### 1.2 比预想轻的部分（已逐一核实）

| 项 | 核实结果 | 意义 |
|---|---|---|
| 数据模型 | `app/models/*.py` 只用 `JSON` / `Text` / `String` / `DateTime` 等**通用类型**，无 MySQL 特有语法 | 迁 SQLite 不用改模型定义 |
| PDF 解析 | 全部走 PyMuPDF（`fitz`），见 `app/utils/pdf_multimodal_loader.py:93`、`app/utils/image_extractor.py:53` | **不依赖 OCR**，去掉 torch 后 PDF 能力不退化 |
| `unstructured` | `requirements.txt` 里有，但 `app/` 下**零 import**（只有 site-packages 内部引用） | 可直接删，属冗余依赖 |
| torch 引用面 | 全项目仅 3 处 `import torch`，全在 rerank 相关代码 | 改动面小 |
| 前端 API 地址 | `front/src/api/client.ts:6` `baseURL: ''`，靠同源 | 后端一旦托管 dist，**前端零改动** |
| 向量库 | ChromaDB 本地持久化 | 不需要服务进程 |

### 1.3 体积实测（`backend/.venv/Lib/site-packages`）

| 包 | 体积 |
|---|---|
| **torch** | **3.9 G** |
| transformers | 50 M |
| modelscope | 28 M |
| torchvision / torchaudio / timm | 42 M |
| sentence-transformers | 4.1 M |
| unstructured / accelerate | 9.1 M |
| **整个 site-packages** | **5.5 G** |

⇒ 删掉上述依赖后剩约 **1.4 G**，PyInstaller 压缩后预计 **300–400 MB**。

---

## 2. 目标架构

```
云笔迹.exe（pywebview 窗口，加载 127.0.0.1:<空闲端口>）
  └─ 内置 FastAPI（同进程托管 front/dist）
       ├─ SQLite        %LOCALAPPDATA%\云笔迹\data\app.db
       ├─ ChromaDB      %LOCALAPPDATA%\云笔迹\data\chroma\
       ├─ 内存缓存      替代 Redis
       └─ 出网 → 模型 API（chat / embedding / rerank，用户 Key）
```

关键点：

- **单进程**。不起 MySQL、不起 Redis、不起独立前端。
- **数据目录**用 `%LOCALAPPDATA%`，不用安装目录（`Program Files` 无写权限）。
- **端口动态分配**，避免 8000 被占。

---

## 3. 改动清单

### 3.1 存储层：MySQL → SQLite（可切换）

| 文件 | 改法 |
|---|---|
| `app/db/db_config.py:15-20` | 按 `DB_TYPE`（`mysql`\|`sqlite`）拼 URL；sqlite 走 `sqlite+aiosqlite`，且**不传** `pool_size`/`max_overflow`（SQLite 不支持连接池参数） |
| `app/db/db_config.py:38-71` | `_migrate_columns` 只在 `DB_TYPE=mysql` 时走原逻辑；SQLite 分支复用 SQLAlchemy 的 `create_all`，不做手写 ALTER |
| `app/db/db_config.py:129` | `check_mysql_connection` 改名为 `check_db_connection`，错误信息带实际后端类型 |
| `.env.example` | 新增 `DB_TYPE`、`SQLITE_PATH` |

**默认值保持 `mysql`**，你的开发环境不受影响；打包时用 `sqlite`。

### 3.2 reranker：本地模型 → 云端 API

接口规格（阿里云百炼）：

```
POST {ALIYUN_RERANK_BASE_URL}/services/rerank/text-rerank/text-rerank
Authorization: Bearer <key>
{
  "model": "gte-rerank-v2",
  "input": { "query": "...", "documents": ["...", "..."] },
  "parameters": { "return_documents": false, "top_n": N }
}
→ output.results[]: { "index": <输入下标>, "relevance_score": 0~1 }
```

| 文件 | 改法 |
|---|---|
| `reorder_service.py` 全文 | 拆成 `BackendLocal` / `BackendAPI` 两个实现，`reorder_documents()` 签名与返回结构**保持不变**（`{"success","documents":[{"document","similarity"}],"error"}`） |
| `reorder_service.py:221` | 模块级单例改为**懒加载**，否则 import 即触发模型路径校验 |
| `knowledge_search.py:578-584` | `_predict_rerank_scores` 改为调用抽象层，不再直接 `model.predict` |
| `knowledge_search.py:590-605` | `_rerank_items` 里 `service.model` 的用法要改，**这是最容易漏的一处** |
| `background_init.py:94-99` | 去掉 `check_and_download_reranker_model()`，按后端类型决定是否预热 |
| `requirements.txt` | 删 torch / torchvision / torchaudio / transformers / sentence-transformers / accelerate / timm / modelscope / unstructured 全家桶 / openai-whisper |

**两处已知的语义差异，必须显式处理：**

1. **分数值域变了**：CrossEncoder 输出 logits（可正可负、无界），API 输出 `relevance_score`（0–1，且是**单次请求内的相对分**）。
   已核实 `similarity` 全项目**只用于排序和展示**（`agent_tools.py:182`、`rag_service.py:196`、`chat_service.py:70`、`note_service.py:447`），**没有任何阈值过滤** ⇒ 逻辑安全，只是展示的数字含义变了。日志里要标注口径。
2. **`_fit_token_budget` 的 tokenizer 传 `None`**：该函数已支持 `tokenizer=None` 时降级为字符估算（`knowledge_search.py:463`）。API 版没有本地分词器，会走降级分支 ⇒ 预算控制变粗，`RERANK_EVIDENCE_EXPAND` 默认本就是 0，影响可控。

### 3.3 Redis → 内存

Redis 仅 5 处引用（已核实）：

| 位置 | 用途 | 处理 |
|---|---|---|
| `app/core/rate_limit.py:33-52,89-111` | 限流 | 换内存计数器（单机无并发，够用） |
| `app/router/health.py:26` | 健康检查 | 改为恒 `True` |
| `app/router/user.py:143,213` | 用户缓存失效 | 换内存字典 |

做法：新建 `app/db/memory_cache.py`，提供与 `redis_config` 同名的函数（`get_redis_cache_str` 等），由 `CACHE_BACKEND` 决定注入哪个。**不改调用方**。

### 3.4 设置页 + Key 管理

| 文件 | 改动 |
|---|---|
| 新增 `app/router/settings_router.py` | `GET/PUT /settings`、`POST /settings/test`（测试连接） |
| 新增 `app/utils/secret_store.py` | Windows 用 DPAPI（`ctypes` 调 `CryptProtectData`），macOS 用 Keychain，其他平台退化为 `0600` 文件 |
| `front/src/pages/Settings.tsx` | 从 68 行空壳扩成表单：Base URL / API Key / Chat 模型名 / Embedding 模型名 / Rerank 模型名 + 「测试连接」按钮 |
| `app/core/background_init.py` | 新增 `reload_models()`，设置保存后重建 chat/embed/rerank 实例 |

**「测试连接」必须验三件事**，缺一不可：

1. Key 有效性（打一发最小请求）
2. **模型名存在**（`GET /v1/models` 列表里能查到）—— 你在 `.env.example` 里已经踩过这个坑：第三方网关要求 `组织/模型全名`，照抄官方短名会 404
3. rerank 端点可用（rerank 不是 OpenAI 协议的一部分，**OpenAI 兼容网关通常不提供**，需单独的 DashScope 原生 key）

### 3.5 后端托管前端 + 启动器

| 文件 | 改动 |
|---|---|
| `backend/main.py:71` 附近 | 加 `app.mount("/", StaticFiles(directory=dist, html=True))` + SPA fallback（未匹配路由回 `index.html`） |
| 新增 `launcher.py` | 找空闲端口 → 起 uvicorn（线程）→ `webview.create_window()` |
| 新增 `build.spec` | PyInstaller 配置，`--add-data` 打进 `front/dist` |

⚠️ **mount 顺序有坑**：`/` 的 StaticFiles 必须**在所有 API 路由之后**注册，否则会吃掉 `/chat/*`、`/note/*` 等前缀。

---

## 4. 分批计划

每批独立可验证，**上一批不通过不进下一批**。

| 批 | 内容 | 产出 | 验证方式 | 风险 |
|---|---|---|---|---|
| **P1** | 存储层加 SQLite 分支（默认仍 MySQL） | `db_config.py` 支持 `DB_TYPE` | 用 `DB_TYPE=sqlite` 起服务，建表 → 注册 → 发一条笔记 → 查库 | 低。不动 MySQL 路径，可随时切回 |
| **P2** | reranker 换 API（保留 local 实现作为后备） | `reorder_service.py` 双后端 | ① 单测：同 query 同一批文档，API 与本地排序结果的 **top-3 重合率**；② 跑 20 条 golden set 对比引用支持率变化方向 | **中**。见 §5 评测影响 |
| **P3** | 设置页 + Key 加密存储 + 热重载 | `settings_router.py`、`secret_store.py`、`Settings.tsx` | ① 改 Key 不重启即生效；② 故意填错 Key，测试连接要报明确错误；③ 检查磁盘上无明文 Key | 中。热重载要处理并发请求持有旧实例的情况 |
| **P4** | 后端托管 dist + 启动器 | `main.py`、`launcher.py`、`start_app.bat` | 双击启动 → 窗口打开 → 登录 → 问答全链路 | 低。但 SPA fallback 容易吃掉静态资源 404 |
| **P5** | PyInstaller + 安装包 | `build.spec`、Inno Setup 脚本 | 在**干净虚拟机**里装一遍（不能在你开发机测） | **高**。见 §6 |

**建议先只做 P1+P2**，因为：

- P2 会动评测基线，需要你确认新数字能接受
- P3–P5 属于「打包工程」，在功能还会变的时候做，返工概率高

---

## 5. 影响面

### 5.1 🔴 评测基线作废（最重要）

换掉 `bge-reranker-v2-m3` 后，**94.12% 这个数字不再可比**。原因叠了两层：

1. 排序模型换了 → 进入 top-k 的片段变了
2. 分数值域从 logits 变成 0–1 → 若有任何隐式依赖分数大小的逻辑都会变（已核实目前没有，但改完要复查）

这与 [`README.md`](./README.md) 里已确立的纪律一致：「**引用支持率只能同时段相对比较，
不宜拿绝对阈值跨批次验收**」。换模型比换时间点更彻底 ⇒ 必须在 P2 完成后
**重跑一次全量评测**，把新基线落到 `backend/eval/report.json`（结论写进 `notes/eval-plan.md`），
而不是沿用 94.12%；`citation-audit.md` 已于 11-18 归档，**不再往里补数字**。

### 5.2 依赖与体积

见 §1.3。删完后依赖清单会短一大截，`requirements.txt` 需重新用 uv 编译。

### 5.3 对现有开发流程

- 默认 `DB_TYPE=mysql`，你的开发环境不变
- `start_rag.bat` 保持可用（开发用）；新增 `start_app.bat`（使用用），两者并存不冲突

---

## 6. 风险与回滚

| 风险 | 概率 | 影响 | 回滚 |
|---|---|---|---|
| PyInstaller 打包后运行时报 `ModuleNotFoundError`（隐式导入） | **高** | 装完打不开 | `build.spec` 里加 `hiddenimports`；用 `--debug=imports` 定位。这是此类项目最常见的翻车点 |
| 杀毒软件误报（360/火绒） | **高** | 用户不敢装 | 短期在下载页说明；长期需要代码签名证书（约几千元/年）。**无解，只能缓解** |
| 端口被占 | 中 | 打不开 | 启动时动态找空闲端口 |
| API rerank 超时/限流 | 中 | 检索变慢 | 保留 `RERANK_ENABLED=0` 开关 + 失败降级为向量顺序（现有逻辑已具备） |
| SQLite 并发写锁 | 低 | 偶发 `database is locked` | 单用户场景几乎不会触发；必要时开 WAL 模式 |
| 用户填的 Key 是第三方网关，不支持 rerank | **中** | 检索退化 | 「测试连接」里必须单独测 rerank；失败时明确提示「该网关不支持重排，请填 DashScope 原生 Key」 |

**全局回滚**：每批改动独立提交，`DB_TYPE=mysql` + `RERANK_ENABLED=0` + 不挂 dist，
即可回到当前状态，不依赖代码回滚。

---

## 7. 待拍板

### ① SQLite 是默认还是可选？

- **A（建议）**：默认 MySQL，打包配置里写 `DB_TYPE=sqlite`。开发环境零影响。
- B：默认 SQLite。省事，但你现有的 `chat_history` 库要迁一次，且 MySQL 特有 DDL 迁移逻辑会变成死代码。

### ② 是否保留本地 reranker 作为可选后端？

- **A（建议）**：保留代码，但 `build.spec` **不打 torch**，本地模式在有完整环境的机器上才可用。
  代价：代码里两条路都要维护，测试要覆盖两个分支。
- B：直接删掉本地实现。代码最干净，但以后想离线跑就得重写。

### ③ 打包外壳用哪个？

- **A（建议）**：`pywebview`。后端本来就是 Python，同进程开窗口，一个 exe 搞定，不需要 Node 打包链。
- B：Electron。前端生态成熟、调试方便，但要额外带一个 Electron 运行时（+100MB）和一套 Node 构建流程，且仍需 spawn Python 后端。

### ④ 第一批做到哪？

- **A（建议）**：只做 P1 + P2，先把「能脱离 MySQL 和 torch 跑起来」验证掉，再决定要不要继续。
- B：一次做到 P5，直接出安装包。返工风险高。

---

## 8. 本方案未覆盖的

- **多用户/账号体系**：桌面版是单机单用户，现有的 JWT + `seed_test_user` 逻辑要不要简化，另议。
- **自动更新**：安装后如何推送新版本，不在本方案范围。
- **`docs/archive/citation-audit.md` 里的 P1 遗留**（详情全文入清单、编号全局唯一）与本方案**无关**，不要混在一起做。

---

## 9. 实施进度

| 日期 | 批次 | 状态 | 说明 |
|---|---|---|---|
| 2026-10-29 | **P4 前半 + 启动器** | ✅ **已落地** | 用户要求先解决「每次要开网址」的痛点，故提前实施。`main.py` 加 SPA 静态托管；新增 `launcher.py`、`start_app.bat`。**P1 / P2 / P3 / P5 一律未动。** |

### 提前做 P4 带来的两个副作用

1. `main.py` 现在会在 `front/dist` 存在时 `mount("/")`。**不影响 `start_rag.bat`**
   （vite dev 跑在 3001，走自己的 proxy，不经过这个 mount）；但如果直接
   `uvicorn main:app` 起在 8000 访问根路径，看到的是前端页面，不再是 `{"message":"Hello World"}`。
2. 启动器**没有引入任何新依赖**：没装 `pywebview` 时自动降级为系统浏览器。
   想要独立窗口再单独 `pip install pywebview`，不装也能用。

### 实测记录（2026-10-29，端口 8099）

| 验证项 | 结果 |
|---|---|
| `/health/live` | 200 |
| `/` | 返回 index.html |
| `/notes/123` | 200 `text/html`（SPA 回退生效） |
| `/assets/nope.js` | **404**（没有错误地回退成 HTML） |
| `/assets/AIChat-*.js` | 200 `text/javascript`，185 KB |
| `/user/login/` | 登录成功 |
| 后台初始化 | 2.2 s |
| **进程启动到就绪** | **约 17 s**（`from main import app` 导入 torch 等重型库的开销） |

⚠️ 最后一行是真实体验指标：**去掉 torch（P2）之前，冷启动就是十几秒**。这不是启动器的问题，是 import 链的问题。
