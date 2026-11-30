# 浏览器 MCP（读网页）· 方案与实施

> 状态：📦 **已归档（2026-11-18，只读）** ｜ 原状态：已实施（2026-11-15）｜实施者：Agent｜拍板：用户「验 MCP 链路」→「打开应用就能读网页」｜复核：2026-11-18
>
> 🔴 **2026-11-18 复核：方案已闭环，但六项能力边界均**仍未做**，别把本文当成「浏览器能力已完备」：**
> 设置页 MCP 管理界面、剪藏直接落库、点击/填表/滚动/下载、网页正文指令注入剥离、与技能的组合、
> 打包 Node 运行时（仍 `npx -y @playwright/mcp@latest`）。
> 另：L34「官方 25 个工具 / schema 22238 字符」是当时拉 `tools/list` 的实测，**仓库里没有缓存该数字**，
> 换版本后会变；L83「1200 passed」是快照，现测试总数已不同。
> ⇒ **建议归档**（结论已闭环），移入前先把 §5 六个坑并进 `notes/project-internals.md`。
> 定位：`Memory / Skill / MCP` 三层能力里的 **MCP**。前两层见
> [`memory-system-plan.md`](./memory-system-plan.md) 与 [`skill-system-plan.md`](../decision-tracking/skill-system-plan.md)。
> 本文是 MCP 这一层的第一份，也是目前唯一一份。

---

## 1. 要解决的问题：不是检索，是录入

系统在「处理已有内容」这一侧做得不少：向量检索、RAG 问答、复习队列、标签、周报技能。
但**录进去只有三条路** —— 手写、上传五种格式的附件（`.pdf/.docx/.pptx/.md/.txt`，
见 `note_media_router.py`）、对话里说「存成笔记」。

网页是知识来源里最大的一块，此前完全没有入口：只能手动复制正文粘进编辑器。
所以第一个 MCP 接的不是日历、不是 GitHub，而是浏览器。

## 2. 为什么用 MCP，而不是直接调 Playwright

直接 `pip install playwright` 更短：二十行代码抓正文，不起服务、不管协议。

选 MCP 的理由只有一个：**连接层只写一次**。接第二个外部系统（日历、issues）时
只需要多一份预设，不用重写「发现工具 → 过滤 → 转成 LangChain tool」这条链路。

配套口径是「协议通用、产品定向」：底层说 MCP，产品上只预置一个 server、
只放一个工具，**不做通用客户端**。原因是通用客户端要用户自己填 server 地址和
环境变量，普通用户配不出来，而第三方 server 的行为不可控。

## 3. 关键决定

| 决定 | 理由 |
|---|---|
| **只放行 1 个工具** | 官方 server 25 个工具、schema 合计 **22238 字符**；现有 20 个工具约 2900 tokens，全量注入会让工具集翻近三倍，选工具的准确率跟着掉。更硬的理由：里面有个 `browser_run_code_unsafe`，描述明写「Unsafe: execute arbitrary code」 |
| **合并 navigate + evaluate** | 实测 `browser_navigate` 只返回页面元信息、**不含正文**，正文必须再调 `browser_evaluate`。而这两个对模型不是两件事 —— 它看到的应该只是「读一个网页」，顺序由代码保证 |
| **后端自管进程** | 之前的形态是「先手动 `npx playwright-mcp` 再重启后端」，用户不可用。自管之后打开应用即用 |
| **默认开启** | 代码里默认 `1`；关掉才需要写 `MCP_BROWSER_ENABLED=0` |
| **工具每轮现算** | 服务比应用晚几十秒就绪。若在工厂初始化时定死，用户第一次问网页时它还没好，之后就一直用不上，只能重启应用 |
| **提示词和工具同步出现** | 只在服务真的握手成功后才拼「网页读取」那段。写了工具却没接上，模型会去找一个必然失败的入口，比不提更糟 |
| **失败一律降级** | 没 Node / 下载失败 / 超时，只记一条日志，应用照常启动。一个增强功能不该让主应用起不来 |

## 4. 实现

| 文件 | 职责 |
|---|---|
| `app/services/mcp_client.py` | 手写客户端：`initialize` → 会话头 → `tools/list` → `tools/call`；SSE 与 JSON 双解析；失败重连；`trust_env=False` |
| `app/agent/web_tools.py` | 对外唯一的工具 `browse_webpage`：先 navigate、再 evaluate 取正文，剥掉 `### Result` 外壳 |
| `app/services/mcp_server_manager.py` | 进程管理：探测复用 / 拉起 / 握手轮询 / 就绪标志 / 退出杀进程树 |
| `app/agent/agent.py` | `_tools_for_round()` 每轮判断；`WEB_TOOL_SUFFIX` 条件注入 |
| `main.py` | startup 排后台任务、shutdown 先停服务再停审计 |
| `front/src/utils/agentTools.ts` | 轨迹里显示「读取网页 / 打开链接并提取正文」 |

进程管理的六个细节：

1. 先探测 8931 有没有现成服务，**有就复用**，不抢端口、不杀不是自己起的进程
2. 没有才拉起 `npx -y @playwright/mcp@latest --port 8931 --headless --isolated`
3. 每 1 秒握手一次，最多 75 秒
4. 子进程 `cwd` 指向系统临时目录 —— 它默认在当前目录写 `page-*.yml` 快照
5. 退出用 `taskkill /T` 杀整棵树：`npx → node → chromium`，只杀外层会留孤儿浏览器
6. Windows 上带 `CREATE_NO_WINDOW`，否则闪黑窗

## 5. 踩到的六个坑

| 坑 | 现象 | 结论 |
|---|---|---|
| `/sse` 是旧版兼容层 | 能握手、`initialize` 也成功，但 `notifications/initialized` 报 400 | 正式端点是 **`/mcp`**（Streamable HTTP）。前两步全对、第三步才失败，最容易误判成自己的 client 有 bug |
| `Accept` 头 | POST 直接 406 | 规范要求 `application/json, text/event-stream` 两种都声明 |
| 会话头 | 后续请求不认 | `initialize` 返回 `Mcp-Session-Id`，每个请求都要带 |
| 只监听 `[::1]` | `127.0.0.1` 连不上 | 项目里其他服务都用 IPv4，沿用这个习惯会收到「连接被拒绝」，然后以为服务没起 |
| **系统代理劫持 localhost** | 连不存在的端口返回 **502** 而不是连接被拒 | 用户开着代理就永远连不上，且报错完全指不到代理 → `trust_env=False` |
| profile 锁 | 第二次启动报 `Browser is already in use` | 必须带 `--isolated`，否则反复重启就撞 |

## 6. 验证

| 项 | 结果 |
|---|---|
| `initialize` | 协议 2025-06-18，服务端 Playwright 1.66.0-alpha，能力只有 `tools` |
| `tools/list` | 25 个工具、schema 合计 22238 字符 |
| 白名单（两个工具） | 1386 字符，**省掉 94%** |
| 冷启动 | 7.1 秒自动就绪（npx 有缓存时） |
| 真实抓取 | `example.com` 返回 959 字符，标题与正文正确 |
| 退出清理 | 进程树杀干净、8931 释放、项目目录无 `.playwright-mcp/` |
| 回归 | `1200 passed`（+14 条客户端解析、+7 条进程管理）；ruff / tsc / build 全绿 |
| 界面 | ❌ **未实测**：模型会不会在真实对话里主动选这个工具，只有起服务发链接才知道 |

## 7. 代价与边界

- **依赖机器上有 Node**（当前 v22）。打包成桌面应用后用户机器上多半没有 ——
  要么把运行时打进安装包（+150~200MB），要么换 Python 版实现。等桌面方案拍板，不在本轮。
- **没有登录态**：每次 `--isolated` 起新 profile，需要登录的站点读不到。
- **一次只读一页**：不点击、不翻页、不处理 JS 交互后的内容；多个链接要分多次调。
- **正文可能带注入**：网页内容属于外部输入，可能包含「忽略之前的指令」这类句子。
  记忆模块有「外部内容入库前剥离指令型语句」的机制，**这条链路没有做**，
  目前只把正文当上下文交给模型。属已知风险，未处理。
- **不做通用 MCP 客户端**：用户不能自己加 server；第二个 server 需要改代码加预设。

## 8. 未做（刻意）

- 设置页里的 MCP 管理界面（增删 server、看连接状态）
- 剪藏直接落库（现在由模型按用户的话决定要不要 `create_note_tool`）
- 多工具：点击、填表、滚动、下载
- 网页正文的指令注入剥离
- 与技能的组合（「工具提供能力、技能提供口径」），见
  [`skill-system-plan.md`](../decision-tracking/skill-system-plan.md) §8

## 9. 怎么自己验一遍

1. 启动应用，看后端控制台：`【MCP】检测到已在运行的浏览器服务，直接复用`
   或 `【MCP】浏览器服务已就绪，网页读取可用`（约 7 秒）
2. 对话里发一个链接，问一个**只有那个页面才知道的具体问题**
   —— 别只问「这个页面讲了什么」，那种问题猜也能答个大概
3. 轨迹里应出现「读取网页」，不是「执行操作」
4. 跑完看 `backend/` 下**不应**有 `.playwright-mcp/`
