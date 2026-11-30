# 换模型 + 语料重建 + 样本扩容 方案（v3 · 执行中）

> 状态：**执行中 —— Step 0–5、「清理 + 双账号灌入」、线上模型切换均已完成。**
> 进度：✅ 依赖 ✅ `.env` 新键 ✅ 冒烟 11/11 ✅ 代码改造（4 文件）✅ 备份 ✅ 骨架扩充 + 语料重建（49 笔记 + 10 知识库）
> 　　　✅ 语料收尾（元泄漏清零、跨域词 493→261）✅ 清理旧库 + 双账号灌入（各 49 + 20 块）✅ **chunk_id 跨账号冲突修复**（§3.4）
> 　　　✅ **线上对话模型已切换**（2026-09-29，`LLM_TYPE=OPENAI_COMPAT`，见 §3.5）
> 剩余：Step 6 金标改造 + ~82 条 → Step 7 Layer 2 指标 → Step 8 全量评测 → Step 9 文档同步
> 💡 线上现跑 `qwen3.8-flash`；回滚 = `LLM_TYPE` 改回 `ALIYUN` + 重启（`CHAT_MODEL_NAME=qwen3-max` 仍保留）
> 拟定：2026-09-27　｜　v3 → 本轮：决策全部确认 + Step 0–5 与清理灌入落地 + 线上切换。

---

## 0. 决策锁定

| # | 事项 | 你的答复 | 状态 |
| - | ---- | -------- | ---- |
| 1 | 评测目的 | **只跑新模型，旧基线作废** | ✅ 9-24 报告不再作比较基准 |
| 2 | 裁判模型 | **`deepseek-v4.1-flash`（异源）** | ✅ 已实测可用 |
| 3 | 接入信息 | 网关 `maas.qianwenaiapi.com`，生成 `qwen3.8-flash` | ✅ 已实测可用（§1） |
| 4 | 语料骨架 | **适度扩充** | ⏳ 见 §3.2 |
| 5 | 语料灌哪 | **`evaluser` + `admin` 都灌** | ⏳ 见 §3.3 |
| 6 | embedding | **不换** | ✅ key 已按 §2.3 拆开 |
| 7 | 新增依赖 `langchain-openai` | **可以装** | ✅ **已完成**（1.1.10 + openai 2.54.0） |
| 8 | 替换范围 | **线上 Agent 一起换** | ⏳ 见 §2.4 |
| 9 | 被测 Agent 开不开思考 | ⏳ **唯一剩余待定项** | 已做成配置项，不阻断 |

> 第 8 项意义：评测链路 = 线上链路，结果才代表实际体验。

---

## 1. 真机实测结论（2026-09-27）

### 1.1 生成模型 `qwen3.8-flash`（四项全通）

| # | 探测项 | 结果 |
| - | ------ | ---- |
| 1 | 基础对话 | ✅ 正常，`content='你好'` |
| 2 | 非流式 function calling | ✅ `tool_calls[0] = get_weather` / `{"city": "北京"}` |
| 3 | **流式 function calling** | ✅ 22 chunk 累积，`arguments` **可解析为合法 JSON** |
| 4 | `enable_thinking` | ✅ 支持，`reasoning_content` 与 `content` 分离 |

**第 3 项是最大好消息**：本项目历史上 `_NormalizedTongyi` 这个包装类，
就是为修 Qwen3 流式 `tool_calls` 产生非法 JSON 而写的。新网关走标准 OpenAI 协议，
**未复现该问题** → 新 provider 不需要类似的脏补丁。

### 1.2 ⚠️ 两个必须知道的默认行为

**① 思考默认是开的。** 不传任何参数也返回 `reasoning_content`（实测 143 字符 / 44 reasoning tokens）。
评测跑 82 条 × 多次调用，若全开思考，**成本与延迟都会明显上升**。

**② 关闭方式已实测**：

| 写法 | 结果 |
| ---- | ---- |
| `enable_thinking: false` | ✅ 有效，reasoning 消失 |
| `thinking: {"type": "disabled"}` | ✅ 有效 |
| `thinking_budget: 0` | ❌ HTTP 400 |

### 1.3 网关模型清单（261 个模型，**一个 key 通吃**）

**这消掉了原方案的一个阻断项**——我原以为裁判需要单独的 base_url 与 key，实测不需要：

- `qwen3.8-flash` ✅ 存在
- `deepseek-v4.1-flash` ✅ 存在（**与生成模型同网关同 key**）

> 注：你方案里写的 `deepseek-v4.1-flash` 拼法**完全正确**。
> 网关另有 `deepseek-v4-flash` / `deepseek-v4-pro` / `ZHIPU/GLM-5.3-Flash` 等可作后备。

### 1.4 裁判模型 `deepseek-v4.1-flash` 实测

| 项 | 结果 |
| -- | ---- |
| 可用性 | ✅ 单次 2.6s，`finish_reason=stop` |
| 输出可解析性 | ✅ `content` 是纯合法 JSON（带 reasoning 也不污染 content） |
| `response_format={"type":"json_object"}` | ✅ **支持** |
| ⚠️ 推理占用 | `reasoning_tokens=188` / `completion_tokens=225` = **84%** |

**两个直接影响**：

1. **能干掉 `eval-plan.md` 风险 #4**（"模型输出多个 JSON 对象，贪婪正则解析整段失败"）——
   用 `response_format=json_object` 从源头保证格式。原来的花括号配对扫描可保留作兜底。
2. 但风险 #1（"推理吃光额度 → 返回空内容 → 分母悄悄缩水"）**依然存在且更严重**：
   推理占 84%，`max_tokens` 给小了会截断。→ 裁判必须 `max_tokens ≥ 4096`，
   且**优先关掉思考**（`enable_thinking: false`）来同时解决成本和截断两个问题。

> **为什么是 4096**：模型输出一行 JSON 只占几十 token，但**思考过程**占了大头。
> 裁判的 prompt 要带来源正文，比探测时的长得多，推理量也会更大。
> 4096 是"保险丝"而非目标值——给推理留够空间，避免被截断成空返回。
> 关掉思考后推理 token 归零，4096 更宽裕。

### 1.5 ✅ ChatOpenAI 路径冒烟（Step 1 已跑）

| 探测项 | 结果 |
| ------ | ---- |
| `from langchain_openai import ChatOpenAI` | ✅ 可导入 |
| 基础调用 | ✅ `content='你好'` |
| `bind_tools` 非流式 | ✅ `tool_calls` 解析为 `{'name':'get_weather','args':{'city':'北京'},...}` |
| **`bind_tools` 流式** | ✅ 23 分片累积正确；`content=''`、**非空正文分片 0 个** |

**关键结论：思考内容没有混入正文**（§9 风险 1 实测未发生）。
即新 provider **不需要**在流式过滤处做额外的 `reasoning_content` 剔除。

### 1.6 ✅ Step 2 全链路冒烟（11/11 通过，2026-09-27）

以上 §1.5 是裸 API 层验证；下面是**改完 4 个文件后走完整 LangChain 链路**的结果
（`LLM_TYPE=OPENAI_COMPAT` 仅在本进程内切换，不动 `.env`、不影响在跑的服务）：

| 组 | 检查项 | 结果 |
| - | ------ | ---- |
| ① 分支 | 类型 / 模型名 / thinking / top_p | ✅ `ChatOpenAI` `qwen3.8-flash` `thinking=True` `top_p=0.7` |
| ① 分支 | 未误套 `_NormalizedTongyi` | ✅ 类型为 `ChatOpenAI` |
| ② 非流式 | Agent 真的调到工具 | ✅ `tools=['what_time_is_now']` |
| ② 非流式 | 产出最终回答 | ✅ `'现在是 2026 年 9 月 27 日 12:07。'` |
| ③ 流式 | 拿到正文分片 | ✅ 6 片 / 21 字 |
| ③ 流式 | `tool_call_chunks` 被识别并过滤 | ✅ 2 片 |
| ③ 流式 | 思考未混入正文 | ✅ `reasoning` 标记=False |
| ④ 裁判 | 模型参数 | ✅ `deepseek-v4.1-flash` `max_tokens=4096` `streaming=False` |
| ④ 裁判 | 返回可解析 JSON | ✅ `{"supported": [1], "unsupported": []}` |
| ⑤ 回归 | embedding 未被新 key 影响 | ✅ 维度 1024（仍用 `ALIYUN_ACCESS_KEY_SECRET`） |

**两条值得记的数字**（验证了 §1.4 的风险判断）：

- 裁判**关掉思考后** `output_tokens=12`、`output_token_details={}` —— 对比 §1.4 探测时
  推理占 84%（188/223 token）。`JUDGE_ENABLE_THINKING=false` + `max_tokens=4096`
  这套组合确实把「推理吃光额度 → 空返回 → 分母缩水」的风险按住了。
- 被测 Agent **开着思考**时，`output_token_details={'reasoning': 16}` —— 说明思考
  在 LangChain 侧被正确计入 usage，且不会出现在 `content` 里。

---

## 2. 接入设计

### 2.1 现状诊断：三个模型创建点

`qwen3-max` 在代码里有 **3 处**，全都是"回落默认值"写法：

| # | 位置 | 写法 | 影响面 |
| - | ---- | ---- | ------ |
| 1 | `app/agent/agent.py:83` | `def __init__(self, model: str = "qwen3-max")` | **线上 Agent 实际走这条**（`.env` 缺 `ALIYUN_MODEL_NAME`，回落至此） |
| 2 | `app/utils/factory.py:90` | `os.getenv("CHAT_MODEL_NAME", "qwen3-max")` | 通用 chat_model（辅助生成） |
| 3 | `app/utils/factory.py:173` | `os.getenv("VISION_CHAT_MODEL_NAME") or ... or "qwen3-max"` | 视觉模型（PDF 解析） |

**评测四个脚本全走同一个入口** `AgentFactory._create_chat_model()`——
`generate_corpus` / `golden_set` / `expand_golden_set` / `run_eval` 都不自己造模型。
这对替换是好事：**一个 provider 分支就能覆盖全部**。

### 2.2 现有配置的一处矛盾（实测发现）

```
ALIYUN_BASE_URL            = https://dashscope.aliyuncs.com/compatible-mode/v1   ← 百炼官方
ALIYUN_ACCESS_KEY_SECRET   = sk-ws-H.EMLY...  (len=116)                          ← 却是 maas 那类格式
你新给的 key                = sk-ws-H.PLEY...  (len=115)                          ← 与前一个不同
```

即：**key 已经是新格式，base_url 还指向百炼官方；且你现在给的 key 和 `.env` 里的不是同一个。**
（本机当前配置能用，说明 `sk-ws-` 是官方新格式；但这不代表旧 key 能打 maas 网关，反之亦然。）

→ 所以本轮**不动旧键**，只**新增**一组键。这样两个 key 各管各的，互不影响。

### 2.3 ⚠️ 硬约束：key 必须拆开，否则 embedding 会崩

`ALIYUN_ACCESS_KEY_SECRET` 目前被 **三处共用**：

| 用途 | 代码位置 | 协议 |
| ---- | -------- | ---- |
| 对话 | `agent.py:143` → `ChatTongyi` | dashscope SDK |
| 视觉 | `factory.py:174` → `ChatTongyi` | dashscope SDK |
| **embedding** | `factory.py:127` → `DashScopeEmbeddingsWrapper` | dashscope 官方 SDK |

你已拍板 **embedding 不换**，但如果你只是"把 key 换成新的"，
embedding 会拿着**给 maas 网关的 key 去打 `dashscope.aliyuncs.com`** → 大概率 401 → **检索全链路瘫痪**。

**因此设计如下（新增键，一个旧键都不改）**——已在 `backend/.env` 落地：

```env
# ——— 新增：对话模型（新网关）———
CHAT_BASE_URL=https://maas.qianwenaiapi.com/compatible-mode/v1
CHAT_API_KEY=<你新给的 key>
CHAT_MODEL=qwen3.8-flash
CHAT_ENABLE_THINKING=true

# ——— 新增：裁判（同网关，异源模型）———
JUDGE_BASE_URL=https://maas.qianwenaiapi.com/compatible-mode/v1
JUDGE_API_KEY=<同一个 key>
JUDGE_MODEL=deepseek-v4.1-flash
JUDGE_ENABLE_THINKING=false          # 见 §1.4，省额度 + 防截断
JUDGE_MAX_TOKENS=4096

# ——— 以下保持不动 ———
ALIYUN_ACCESS_KEY_SECRET=...         # embedding 继续用它
ALIYUN_BASE_URL=...                  # vision 继续用它
ALIYUN_EMBED_MODEL_NAME=text-embedding-v4
```

✅ **`LLM_TYPE` 已于 2026-09-29 由 `ALIYUN` 切为 `OPENAI_COMPAT`**（代码分支与冒烟此前均已完成，
见 §3.5）。`ALIYUN_*` 键一个未删，回滚只需改回这一行 + 重启后端。

### 2.4 代码改动清单

| #  | 文件 | 改动 | 状态 |
| -- | ---- | ---- | ---- |
| 1  | `app/utils/factory.py` | 新增 `build_openai_compat_chat_model()` + `LLM_TYPE=OPENAI_COMPAT` 分支 | ✅ **已完成** |
| 2  | `app/agent/agent.py` | 默认 `model` 改为 `None`，各 provider 分支各取自己的默认（**去掉硬编码 `qwen3-max`**）；顺带修掉 `os.getenv(k, self.model)` 在 `self.model=None` 时会返回 `None` 的隐患 | ✅ **已完成** |
| 3  | `app/agent/agent.py` | `_create_chat_model` 新增 `OPENAI_COMPAT` 分支（走 `ChatOpenAI`，**不需要 `_NormalizedTongyi`**） | ✅ **已完成** |
| 4  | `app/agent/agent.py` 流式解析 | ✅ **已冒烟确认**：`reasoning_content` **不会**被当成 `content`（§1.5/§1.6），无需额外剔除 | ✅ 已定 |
| 5  | `eval/judge.py` | 新增 `build_judge_model()`（读 `JUDGE_*`），走 `response_format=json_object`；模块文档改为「异源裁判」 | ✅ **已完成** |
| 6  | `eval/run_eval.py` | **拆开**：Agent 用 `CHAT_*`，裁判用 `JUDGE_*`（原两者共用同一工厂 → 这是"异源"能否成立的关键一步）；`meta` 落模型名/思考开关留痕；`report.md` 表头与裁判说明同步改 | ✅ **已完成** |
| 7  | `eval/run_eval.py` | `ensure_initialized(need_reranker=True)`（原默认 False → 评测链路 ≠ 线上） | ✅ **已完成** |
| 8  | `eval/metrics.py` | 新增 Layer 2 检索指标（§5） | ⏳ 待做 |
| 9  | `backend/.env` | 按 §2.3 新增键 | ✅ **已完成** |
| 10 | `pyproject.toml` | 新增 `langchain-openai` | ✅ **已完成**（`uv add`） |

**一处与初版设计的偏差**：入参去向按 `langchain-openai` 官方约定确定 ——
`enable_thinking` 是厂商自定义参数 → 走 `extra_body`；`response_format` 是标准
OpenAI 参数 → 走 `model_kwargs`（会平铺进请求体）。两者不能混用（源码 §3002 有明文）。

### 2.5 依赖：`langchain-openai` ✅ 已完成

- 执行：`uv add langchain-openai`（在 `backend/` 目录）
- 结果：`langchain-openai 1.1.10` + `openai 2.54.0` + `jiter` / `distro` / `sniffio`，
  **仅新增 5 个包**，既有依赖版本无变动。
- 同步：`pyproject.toml` +1 行、`uv.lock` +148 行（走 uv 正规路径，将来 `uv sync` 不会丢）。
- ⚠️ 注意：uv 管理的 venv **没有 pip**，所以必须用 `uv add` / `uv pip install`，
  直接 `pip install` 装不进（或装了也会被下次 `uv sync` 清掉）。

---

## 3. 语料重建

### 3.1 清理与备份（顺序不能反）

1. **备份**：MySQL 六表全量导出为 JSON（`backend/data/backup_<时间戳>/mysql_dump.json`）
   ＋ 向量库目录整体复制（`cp -r`，不用 `rm`）。
2. **清理范围**：`admin` 与 `evaluser` 名下的
   `notes` / `review_records` / `chat_sessions`（连带 `chat_messages`）。
   `note_templates`（模板）与 `user_service`（账号）**保留**。
3. **向量库**：`mv data/chromadb data/chromadb.old.<时间戳>`（**不删**，可随时还原）。
4. 后端必须先停（避免 SQLite 写锁）。

### 3.2 骨架扩充 ✅ 已完成（2026-09-28）

| 项 | 原 | 现 | 结果 |
| -- | -- | ---- | ---- |
| 主题域 | 4 | **5** | 新增「产品与运营」(work) |
| 每域概念 | 3 | **4** | 合计 20 概念 |
| 跨域交叉词 | 3 | **4** | 新增「队列」（消息队列 ↔ 待办任务队列） |
| 笔记 | 30 | **41** | 5 域 × 7 + 6 噪声（合格区间 38–46） |
| 知识库文档 | 6 | **10** | 覆盖新产品域与技术/读书新概念 |

**保留的三个原有设计**：跨域交叉、留白区 4 项（区块链/K8s/微前端/自动驾驶绝不出现）、长度刻意不均。

### 3.2.1 ⚠️ 首次生成暴露的质量问题（已修）

**① 元泄漏（严重）** —— 读书域 **7/7 篇**出现自造产品名 `NoteGraph`，其中 3 篇直接写
"给 NoteGraph 做测试语料"。语料一旦自我暴露成"生成出来的测试材料"，
就不再是「真实用户笔记」，检索与反向出题都会被污染。

- **修法**：新增 `NO_META_LEAK_RULE` 常量，注入全部 4 个 prompt（域/噪声/知识库/长文补生成），
  显式禁止出现「语料/测试语料/评测/模拟/构造/骨架/数据集」等词、禁止给产品起名、
  禁止标题带「碎片/长文」分档标签
- 然后**只重生成受影响的读书域**（4.5 分钟，其余 34 篇笔记与 10 篇知识库不动），
  重生成脚本内置闸门：仍含泄漏词或篇数不足则**拒绝写回**
- 复检：全局泄漏 **0 处** ✅

**② 设计意图自指（轻微）** —— 14 句讨论"某词有几种含义"，大部分是自然的读书思考
（"索引这个词，跨了两个世界"属于真实笔记会有的内容），但其中 2 句直接暴露了骨架参数：
"索引、缓存、复盘、队列**都出现两次**"、"**检索时**容易撞词"。
**修法**：按句删除这 2 句（最小干预，其余保留）。

**③ 长度分布未达标** —— 长文 19.5%（目标 30%）、碎片 26.8%（目标 20%）。
→ 见 §6 的可选补生成步骤。

**④ 元泄漏残留（第二轮复检发现，09-28 晚）** —— 上一条"全局泄漏 0 处"是按**固定关键词表**
判定的，该表漏了若干变体。做全量语义复检后仍有残留：

| 残留 | 次数 / 篇数 | 性质 |
| ---- | ---------- | ---- |
| `知识管理产品` | 5 次 / 3 篇（**2 篇在标题里**） | 造语料任务的背景词 |
| `词多义` | 2 次 / 1 篇 | 骨架设计术语直接入文 |
| `RAG` | 3 次 / 3 篇 | 用户在自己笔记里写"我的 RAG 召回了什么"＝系统自指 |

→ 已定向清理：8 条精确替换（逐条断言命中）+ 2 个标题改写。复检 0 处。
（保留 `青鸟内容平台`：它是业务系统代号，属真实笔记合理内容，非元泄漏。）

> ⚠️ **教训**：**"泄漏清零"不能只跑固定词表** —— 模型每批会换一批说法。
> 复检要按语义新变体人工过一遍，否则第 ①条那种"以为清了其实没清"会重演。

**⑤ 跨域词密度堆砌** —— 模型为满足"跨域交叉"要求，在部分篇目里反复堆砌同一词：
最重的一篇 1978 字出现 **55 次**跨域词，`队列` 单篇最高 16 次。

→ 按用户确认做**稀释**：单篇单跨域词压到 **≤4 次**，保留跨域含义（两种语境各留至少一处），
其余内容不动；逐篇校验（长度 ±30%、泄漏 0）才写回。
**结果**：14 篇触发处理（13 篇一次通过，1 篇重跑后通过）。
4 个跨域词全库总出现 **493 → 261 次（−47%）**，单篇最高 **22 → 5**；
跨域性未丢（各词仍分布 19~26 篇，跨全部主题域）。

### 3.3 双账号灌入（两个都灌）✅ 已完成（2026-09-28）

```bash
python -m eval.seed_corpus                                  # → evaluser（评测用）
python -m eval.seed_corpus --user-id 1a73ddbb3cd84bb6b7473518   # → admin（界面体验用）
```

`--user-id` 参数是 9-25 加的，默认仍是隔离账号，**评测的隔离设计不被破坏**。

**实测结果**（用 `eval.cleanup` 的 dry-run 反查）：

| 账号 | notes | notes_collection | rag_collection |
| ---- | ----- | ---------------- | -------------- |
| evaluser | 49 | 49 | 20 |
| admin | 49 | 49 | 20 |

⚠️ **灌入顺序有坑**：`seed_corpus` 每跑一次都会重写 `corpus_index.json`。
评测必须用 **evaluser 版**索引，所以执行为「灌 evaluser → 备份索引 → 灌 admin → 还原索引」
（否则索引里存的是 admin 的 note_id，而检索用 evaluser，两边对不上）。

### 3.4 ⚠️ chunk_id 跨账号撞 ID（执行中发现并已修复）

**现象**：先灌 evaluser、再灌 admin 之后，evaluser 的知识库块从 20 变成 **0**。

**根因**：`assign_chunk_ids(chunks, md5)` → `derive_chunk_id(md5, index)` → `c_{md5}_{序号}`，
**只由内容 md5 决定，完全不含 user_id**。同一份语料灌给两个账号 → 推导出完全相同的文档 ID
→ Chroma 按 ID upsert → **后灌的覆盖先灌的**。笔记侧不受影响（`create_note` 生成独立 UUID）。

**影响面**：
- 评测侧：`eval/seed_corpus.py` —— 会让 evaluser 的知识库全空，
  等于**双源检索的知识库一侧从未取到过数据**（样本里的 KB 检索型题目会全部失真）。
- ⚠️ **线上同样存在**：`app/router/knowledge_service.py:78` 与
  `app/rag/document_handler/processor.py:201` 用的是同一套「内容 md5 派生 ID」逻辑 →
  不同用户上传**内容相同**的文件会互相覆盖（多租户隔离漏洞）。

**本轮修复**（用户拍板：**只修评测灌库**）：`seed_corpus.py` 里把派生种子改为
`md5(f"{user_id}:{内容md5}")`，使 chunk_id 带账号维度；`metadata["md5"]` 仍保留原内容 md5
（字段语义不变，同用户重复上传仍得到同一批 ID，去重语义保留）。

**验证**：重灌后 `rag_collection` 共 40 块（evaluser 20 + admin 20）；
`文档 ID == metadata.chunk_id` **40/40 一致**（这是二级检索取全文的前提）；`pytest` 168 passed。

**遗留待办**：线上两处调用点**未改**（超出本轮范围）。触发条件是"两个用户上传内容完全相同的文件"，
概率低但确实破坏隔离。建议后续单独出方案，修法是给 `assign_chunk_ids` 加用户维度
（或在调用处传入），并补跨用户同名文件的回归测试。

>✅ **本待办已于 2026-10-14 闭环（S2）**：`derive_chunk_id(md5, index, user_id=None)` /
> `assign_chunk_ids(docs, md5, user_id=None)` 已内建混哈希 `md5(f"{user_id}:{md5}")`
> （`user_id=None` 用占位 `"public"`），线上两处（`processor.py`、`knowledge_service.py`）
> 与 `eval/seed_corpus.py` **三处调用点**均已传 user_id，跨用户回归测试已补。
> 🔴 同时纠正本节的一处旧结论：**线上并非「与评测侧不同构」**——三处走的是同一个
> `assign_chunk_ids`，只是评测侧当时在自己调用方预混了哈希。混哈希内建后
> `seed_corpus.py` 已改为传**原始内容 md5**（否则会二次哈希、与线上不一致）。
> ⚠️ 另：本节「重灌后 40 块」是 09-25 的历史数据，现库为 **108 块**（admin 20 + evaluser 88），
> 且逐块重算证实 **108/108 均已含用户维度** ⇒ S2 **无需重灌**。

### 3.5 ✅ 线上对话模型切换（2026-09-29 完成）

**改动**：`backend/.env` 仅一行 —— `LLM_TYPE=ALIYUN` → `LLM_TYPE=OPENAI_COMPAT`。
备份：`backend/.env.bak_before_switch_20260929_081032`。随后重启后端。

**为什么只改一行**：`EMBED_MODEL_TYPE` / `VISION_MODEL_TYPE` 是**独立开关**且已显式设为
`ALIYUN`（`factory.py:194`、`factory.py:238` 各自取值），不受 `LLM_TYPE` 影响 ——
这是本次切换最大的风险点（误伤 embedding 会让检索全瘫），已核实无关联。

**验证（两类，均通过）**：

| 层 | 验证方式 | 结果 |
| -- | -------- | ---- |
| 进程内 | `ChatModelFactory` / `AgentFactory._create_chat_model` | 均为 `ChatOpenAI` + `qwen3.8-flash` + 新网关，`extra_body={'enable_thinking': True}` |
| 进程内 | 真实调用 + 旁路回归 | 回复「收到」；embedding 仍 `text-embedding-v4`（1024 维）；vision 仍 `qwen-vl-max` |
| 服务日志 | `logs/agent_20260929.log:8`（服务启动 08:11:08） | `📦 ChatModel 使用 OpenAI 兼容网关: qwen3.8-flash`，全天无 `qwen3-max` |
| HTTP 端到端 | `POST /chat/agent/query/stream` | 200 / 269 分片 / 回答 1560 字且引用真实语料；出现二级检索行为 |
| 溯源 | `sources` 事件 + `GET /chat/session/{id}` | 1 事件 / 8 条 item（带 `source_id`）；`history` ↔ `assistant_sources` 1:1 回放正常 |

**一个易踩的坑**：`sources` SSE 事件的有效字段名是 **`items`**（不是 `sources`/`data`）。
按错字段名解析会打印"来源: 无"，把正常的溯源误判成故障。

**回滚**：`LLM_TYPE` 改回 `ALIYUN` + 重启后端即可；`CHAT_MODEL_NAME=qwen3-max` 与
`ALIYUN_*` 各键均保留未删。

---

## 4. 样本扩容（30 → 约 82 条）

| 类型 | 现 | 新 | 说明 |
| ---- | -- | -- | ---- |
| 检索型（笔记） | 18 | **36** | 12 篇 × 3 难度 |
| **检索型（知识库）** | **0** | **6** | ⚠️ 18 条**全来自笔记**，`kb_docs` 一条没抽 → 双源检索的一半从没被测过 |
| **工具型** | 4 | **12** | ⚠️ `create_note`（沉淀闭环，产品核心卖点）**至今 0 样本** |
| 干扰型 | 4 | 10 | `eval-plan.md` 自标的未完成项（"只有 4 条，置信度有限"） |
| 无答案 | 4 | 8 | 拒答率的分母 |
| 多来源 | 0 | 6 | 跨源/多篇合并 |
| 管理 / 回顾型 | 2 | 4 | — |
| **合计** | **30** | **≈82** | |

### 4.1 "随机"怎么做才不会毁掉可比性

现在 `golden_set.py:109` 是 `random.seed(42)` 固定种子（每次都抽同样 6 篇）。
你要"随机"，但**真随机会让跨轮次不可复现**——指标涨跌你分不清是"模型变了"还是"抽到的题变了"。

**做法**：`--seed` 可选，**默认随机**，但把**实际使用的种子**写进
`golden_set.json` 的 `meta` 和 `report.meta`。生成后金标**冻结**，评测只读不改。
→ 既满足"随机"，又能在需要时精确复现。

---

## 5. 金标构建优化

| # | 问题（现状） | 改法 |
| - | ------------ | ---- |
| 1 | `golden_set.py` 出题**零质量校验**（只在 prompt 里"要求"同义改写） | 把 `expand_golden_set.py` 里已写好的 `overlap_ratio` / `find_distractors` / `validate` **抽成公共模块**，两个脚本共用 |
| 2 | 难度分档靠模型自述 | 用**词汇重合度反推难度**：`simple` ≥25%（含原文关键词）、`hard` 低但不低于 10%。这是"难度虚低"的根因 |
| 3 | 知识库源 0 覆盖 | 出题时从 `index["kb_docs"]` 也抽（现 `golden_set.py:107` 只抽 `index["notes"]`） |
| 4 | 抽样太窄（6 篇 / 35 篇） | 提到 12~16 篇 |
| 5 | `distractor_titles` 只有 18 条且**出题脚本不写这个字段** | 新出题脚本内置写入；⚠️ 重跑会全量覆盖 `golden_set.json` → **必须先备份旧金标** |
| 6 | `create_note` 零样本 | 纳入 §4 工具型 12 条 |

**Layer 2 检索指标实现**（口径已在 `eval-plan.md` §2 定好，只差代码）：
`Recall@5` / `MRR` / `Precision@1` / 抗干扰率，比对键用 `ground_truth_title`（18/18 已就绪），
抗干扰率分母排除"标准来源未召回"的样本，报告**必须同时给条数**（如 15/18）。

---

## 6. 执行步骤

| Step | 内容 | 产出 | 状态 |
| ---- | ---- | ---- | ---- |
| 0 | 写 `.env` 新键 + 装 `langchain-openai` | 配置就绪 | ✅ **已完成** |
| 1 | **冒烟**：ChatOpenAI 流式 tool_calls + 裁判 | 冒烟结论 | ✅ **已通过**（§1.5） |
| 2 | 改代码：新 provider 分支 + 拆裁判 + reranker | 4 个文件 | ✅ **已完成**（§1.6 全链路冒烟 11/11） |
| 3 | 备份 MySQL + 向量库 | `data/backup_20260928_170202/` | ✅ **已完成**（2.2M，含向量库完整副本） |
| 4 | 清理 + 重置向量库 + 双账号重灌 | 数据就绪 | ✅ **已完成**（各 49 笔记 + 20 块知识库，见 §3.3/§3.4） |
| 5 | 扩充 `corpus_spec.py` + 重新生成语料 | 新语料 | ✅ **已完成**（49 笔记 + 10 知识库，见 §3.2） |
| 5b | 补生成长文 | 长文 +8 篇 | ✅ **已完成**：长文 17.1% → **22.4%**（未达 30%）；用户拍板**接受** |
| 5c | 语料收尾：元泄漏清零 + 跨域词稀释 | 干净语料 | ✅ **已完成**（泄漏 0；跨域词 493→261 次，见 §3.2.1 ④⑤） |
| 6 | 改造 `golden_set.py`（§5）+ 生成 ~82 条 | `golden_set.json` | ⏳ |
| 7 | 实现 Layer 2 检索指标 + 单元测试 | `metrics.py` | ⏳ |
| 8 | 全量一轮（`eval-plan.md` §3 流程：② 裁判自检 → ③ 冒烟 → ④ 全量） | `report.json/md` | ⏳ |
| 9 | 同步改文档（§7） | 文档对齐 | ⏳ |

### ✅ 顺序调整已确认：先生成、再清理（2026-09-28 你已同意）

初版把「清理并重灌」排在「重新生成语料」之前，但那样会**灌两次**：
先用旧语料灌一遍，生成新语料后还得清掉再灌一次，白花一次 embedding 费用和时间。

建议改为：

```
3 备份（安全前提，破坏性操作必须先行）
5 扩充骨架 → 生成新语料          ← 非破坏性，产出可先给你审核
   ↓（你审核语料质量，不满意就重生成；此时库里数据完好无损）
4 清理旧数据 + 重置向量库 + 双账号灌入新语料   ← 破坏性操作集中在这里，只做一次
6 金标改造 + 生成 ~82 条
```

**好处**：破坏性操作被推迟到「语料已审核通过」之后，且只执行一次。
代价：Step 4 与 Step 5 顺序互换（内容不变）。

### 各批次边界与验证方式

| 批次 | 内容 | 验证方式 | 破坏性 |
| ---- | ---- | -------- | ------ |
| A ✅ 已完成 | Step 0–2 接模型 + 全链路冒烟 | 冒烟 11/11、`ruff` 全绿、`pytest` 168 passed | 无 |
| B ✅ 已完成 | Step 3 备份 + Step 5 扩充骨架 & 生成语料 | 硬自检通过、泄漏清零（复检 2 轮）、跨域词稀释完成 | 无（只新增文件） |
| C ✅ 已完成 | Step 4 清理 + 重置向量库 + 双账号灌入（+ 修 chunk_id 冲突） | 行数核对 49/49/20 + ID 一致性 40/40 + `pytest` 168 passed | **有（不可逆，已备份）** |
| C+ ✅ 已完成（09-29） | **线上切换**：`LLM_TYPE` → `OPENAI_COMPAT` + 重启 | 进程内冒烟 5 项 + 服务日志 + HTTP 端到端 + 溯源回放（§3.5） | 改 1 行 `.env`（已备份，回滚即改回） |
| D | Step 6 金标改造 + ~82 条 | 质量闸门 + 种子落盘 | 覆盖 `golden_set.json`（先备份） |
| E | Step 7 Layer 2 检索指标 + 单测 | 新增单测通过 | 无 |
| F | Step 8 全量评测 + Step 9 文档同步 | 报告可读 + 文档与代码一致 | 覆盖 `report.*` |

**历史教训复用**：`_NormalizedTongyi` 就是为流式 tool_calls 坑而生的 —— 换任何 provider
都必须走一遍**完整 LangChain 链路**才算数（§1.6 已走通），不能只看裸 API 返回。

---

## 7. 文档同步清单（你要求的第 5 点）

| 文档 | 要改什么 |
| ---- | -------- |
| `docs/eval-plan.md` | ⚠️ **第 24 行**"评测期间生成方固定 `qwen3-max` 不动" → 改为新模型；§6"未完成"清单更新 |
| `docs/eval-corpus-generation.md` | 骨架扩充后的域/概念数、生成模型、语料规模 |
| `docs/eval-sample-expansion.md` | ⚠️ 它其实是**脚本输出快照**（不是方案），语料重建后需重新导出 |
| `docs/eval-candidates-review.md` | 候选是否入库的结论 |
| `docs/eval-report-2026-09-24.md` | ⚠️ 加"**已作废**"标注（你选择不跑对照 → 它与新结果不可比） |
| `docs/eval-chain-audit.md` | 问题清单的修复状态 |
| `docs/eval-model-swap-plan.md` | 本文（执行后转为"已完成"记录） |
| `README.md:121` | 模型说明 |
| `docs/troubleshooting.md:10` | 提到 `DASHSCOPE_API_KEY`，与 §2.3 新键体系对齐 |

---

## 8. 决策确认状态

**① 依赖** ✅ **已确认并完成**：已装 `langchain-openai 1.1.10`（`uv add`，仅 +5 包）。

**② 替换范围** ✅ **已确认**：线上 Agent 一起换。
（否则评测链路 ≠ 线上链路，结果无法代表实际体验。）

**③ 被测 Agent 评测时开不开思考** ✅ **已拍板（2026-09-27）**：**本轮开着**。

用户原话：「思考模式先开着，评测时先开着，然后到未来可能会做一个把那个思考模式关了
以后的对比。」→ 即本轮不把「思考开关」当变量，保持**与线上一致**；
「开/关对比」留作后续独立实验。

配置项 `CHAT_ENABLE_THINKING`（`.env`，当前 `true`）改一行即可切换：

- **开（当前）** → 工具选择更准，但每条慢几秒、token 约翻倍（实测 `reasoning` 16~31 token/轮）
- **关**（`CHAT_ENABLE_THINKING=false`）→ 快、便宜，但 Agent 的「该不该调工具」判断可能变差
- ⚠️ 做对比实验时，**必须在报告里注明**本轮用的是哪种，否则两份结果不可比。
  模型名 + 思考开关已落进 `report.meta`（`agent_model` / `agent_thinking`），可追溯。

**④ Step 4/5 顺序调整** ✅ **已确认**（2026-09-28）：先生成语料、经你审核后再做破坏性清理（见 §6）。

---

## 9. 风险与对策

| # | 风险 | 对策 | 状态 |
| - | ---- | ---- | ---- |
| 1 | 新模型 `reasoning_content` 被 LangChain 当 `content` 推给前端 | Step 1 冒烟验证 | ✅ **实测未发生**（§1.5、§1.6） |
| 2 | 裁判推理占 84% token → 截断 → 样本被误记"未判定" → 分母悄悄缩水 | `enable_thinking=false` + `max_tokens≥4096` + 未判定率 >20% 即停 | ✅ **配置已验证**（§1.6：关思考后 `output_tokens=12`、无 reasoning） |
| 3 | 改 key 连带打崩 embedding（检索全瘫） | §2.3 键拆分；Step 2 复验 embedding 仍通 | ✅ **已验证**（§1.6：旧 key + 1024 维正常） |
| 4 | 重跑 `golden_set` 覆盖旧金标（18 条 `distractor_titles` 丢失） | Step 3 先备份金标文件 | ⏳ |
| 5 | 清理语料导致你界面又变空 | §3.3 双账号灌入 | ⏳ |
| 6 | 样本多、调用量大 → 成本失控 | 82 条一轮；`eval-plan.md` §5 停止条件照旧 | ⏳ |
| 7 | 金标"随机"导致跨轮不可比 | 种子落盘（§4.1） | ⏳ |
| 8 | 网关为第三方聚合服务，稳定性/合规性未知 | 保留 `deepseek-v4-flash` / `ZHIPU/GLM-5.3-Flash` 作后备；key 用后轮换 | ⏳ |
| 9 | 评测加载 reranker 后变慢/内存吃紧（torch） | `ensure_initialized` 已有超时保护（只告警不中断）；`report.meta.init.reranker_ready` 如实记录 | ⏳ Step 8 观察 |
| 10 | **生成语料自我暴露（元泄漏）**：写出自造产品名、"做测试语料"、标题带「碎片/长文」标签 | 已加 `NO_META_LEAK_RULE` 注入全部 prompt + 重生成受影响域 + 闸门拒绝写回 | ✅ **本次已命中并修复**（读书域 7/7 篇 → 清零，§3.2.1） |
| 11 | 补生成长文会再增 4~8 篇笔记，样本抽样面变化 | 补生成后重新核对总数与域内平衡 | ✅ 已核对：49 篇；长文 22.4% 未达 30%，用户拍板接受 |
| 12 | **chunk_id 跨账号撞 ID** → 同语料灌两账号时后灌覆盖先灌，evaluser 知识库被清零 | 派生种子混入 user_id；验证 ID == chunk_id 一致 | ✅ 已修复（§3.4）；线上同类隐患另记待办 |


---

## 附：探测与冒烟的可复现说明

两次临时脚本（`_probe_new_model.py`、`_smoke_chatopenai.py`）均为一次性文件，**已删除**。
结论可用以下方式复现（只读，不写盘）：

```bash
# 模型清单
curl -s -H "Authorization: Bearer <KEY>" \
  https://maas.qianwenaiapi.com/compatible-mode/v1/models
```

截至本版，`backend/.env` **只做了新增**（`CHAT_*` / `JUDGE_*`），
既有的 `ALIYUN_*` 键**一个都没改**；探测阶段 `LLM_TYPE` 仍为 `ALIYUN`（该状态已于
2026-09-29 结束，见 §3.5）—— 所以探测与冒烟全程线上行为未受影响。
