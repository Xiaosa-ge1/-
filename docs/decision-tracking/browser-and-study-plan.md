# 内置浏览器与网页学习（2026-11-27）

> 状态：🟢 **已实施**（2026-11-27） ｜ 待拍板：**0 项** ｜ 复核：2026-11-27
>
> 关联：[`knowledge-base-plan.md`](./knowledge-base-plan.md)（文档归属与两列表）、
> [`voice-assistant-plan.md`](./voice-assistant-plan.md)（写作助手的来源）
>
> 🔴 **一句话结论**：不把网页 iframe 进应用（会被 `X-Frame-Options` 拦死），
> 而是把浏览器窗口**嵌成主窗口的子窗体**（`TopLevel=False` + `Parent`），
> React 负责首页与左侧历史栏，页面内**注入**右侧自动隐藏工具条与选区浮条。
> 只有桌面壳（pywebview）可用，`--browser` 模式置灰。
>
> 🔴 **2026-11-27 第二版（用户否决了独立窗口）**：第一版是「独立第二窗口」，
> 用户看到实物后明确「要的是内置的窗口，不是单独蹦出来一个」，于是改回内嵌。
> 详情见 §10。

## 1. 需求

1. **写作助手加「优化语言」**：选中文字可润色，润色要求由用户在设置页自定义，
   默认「只修错别字和语义不通顺」。
2. **内置浏览器**：能浏览网页；页面内容可一键变成笔记 / 碎片 / 知识库条目（带网址）；
   内置**区域截屏**，截完存成笔记。
3. **网页学习**：按用户要求，对页面内容做知识总结、问答题、填空题。

## 2. 技术约束（先定死，避免做出假浏览器）

| 约束 | 事实 | 后果 |
|---|---|---|
| iframe | 主流站点带 `X-Frame-Options` / `CSP frame-ancestors` | 不能在 React 页面里嵌真网站 |
| pywebview | **一个窗口只能装一个网页**，没有多标签 | 多标签只能做成主界面的标签管理，不是浏览器 |
| pywebview 6.2.1 | 支持运行时从**非主线程**创建窗口，且可 `TopLevel=False` 挂成主窗体的子窗体 | 浏览器视图能嵌进内容区，不另开窗口 |
| 注入 | `evaluate_js` 可执行任意脚本，`js_api` 暴露 `window.pywebview.api` | 顶栏、选区浮条、保存动作都靠注入 |
| 截屏 | pywebview **没有截图 API** | 用 `GetWindowRect` + 屏幕抓取；失败回退 `PrintWindow` |

**批 0 是 go / no-go**：先在真实站点上验证「第二窗口 + 注入 + js_api + 取选区 + 截屏」。
任一不成立就退回「应用内阅读器」或「无注入的原生窗口」，不带着未验证的假设写功能。

### 2.1 批 0 实测结论（2026-11-27，spike 为临时脚本，未入库）

| 能力 | 结论 | 关键细节 |
|---|---|---|
| 运行时第二窗口 | ✅ | `webview.create_window` 在非主线程可用；窗口必须 `show()` + `restore()` + `on_top`，隐藏主窗口不会自动带出 |
| 外部站点 `js_api` | ✅ | `typeof window.pywebview === 'object'`，`api.ping()` 回调成功 |
| 取选区 | ✅ **但必须 `text_select=True`** | pywebview 默认 `text_select=False` 会注入 `user-select:none`，`getSelection().toString()` **恒为空**；打开后实测拿到 1828 字 |
| 截屏 | ✅ | 必须用**客户区**坐标（`GetClientRect` + `ClientToScreen`）；窗口矩形会多出标题栏 32px 与边框 9px |
| DPI | 125% | 逻辑 1000×760 → 物理 1250×950；裁剪一律按物理像素 |
| 正文提取 | ⚠️ 要等渲染稳定 | Bing 加载后 1.5s `innerText` 仅 51 字，再等约 1s 后 1828 字 → 轮询到长度 500ms 不变（上限 3s） |

⚠️ 少数站点自己写了 `user-select:none`（实测 example.com 新版首页就是），
这种页面用户本身也选不中，浮条不会出现 —— 用右下角胶囊兜底，不算 bug。

## 3. 拍板结论

| 事项 | 结论 |
|---|---|
| 浏览器形态 | **原生独立窗口 + 注入**（真浏览器，可登录、可交互） |
| 截屏 | **区域框选**：点相机 → 冻结帧 + 遮罩 → 拖框 → 裁剪 |
| 截图去向 | 新建「网页截图 · 页面标题」笔记（图片 + 来源链接） |
| 重复入库 | 同一网址**覆盖更新**（先删旧切片再入） |
| 出题结果 | **只存笔记**，不进复习系统（复习链路不动） |
| 超长网页 | 正文 > 2 万字：笔记只留摘要 + 链接，全文进知识库 |
| 润色要求 | 设置页统一配置；浮条只展示，不每次弹输入框 |
| 气泡数量 | **同一时刻只出现一个浮层**，见 §4.1 |

## 4. 交互规则

### 4.1 单气泡状态机（用户明确要求）

| 状态 | 显示 | 隐藏 |
|---|---|---|
| 有选区 | 选区浮条 | 右下角胶囊 |
| 无选区 | 右下角胶囊 | 选区浮条 |
| 工具面板打开 | 面板 | 浮条 + 胶囊 |
| AI 解读 / 翻译出结果 | 结果卡 | 浮条 |

实现：注入脚本里一个 `syncBubbles()` 统一决定 `display`，不要在三个地方各写一套。

### 4.2 选区浮条

`mouseup` / `selectionchange` → `window.getSelection()` → `getRangeAt(0).getBoundingClientRect()`
→ 定位浮条。按钮用 `mousedown.preventDefault()` 保住选区。

动作：**AI 解读 / 翻译 / 记笔记 / 复制（纯文本或 Markdown 链接）/ ···（打开页面工具）**。

- AI 解读、翻译：选中片段 + 页面标题/网址 → 模型 → 结果卡（可存笔记）。
- 记笔记：新建，或追加到最近编辑的一篇；正文带来源与选中位置。
- 复制：`navigator.clipboard`，失败回退 `execCommand`。

### 4.3 出题由用户决定

工具面板里提供：

- **自由输入**：「出题要求」textarea，原样拼进提示词，限 200 字。
- **三个预设**：按脉络（概念→机制→误区）、面试追问、只考硬知识。

要求影响四件事：**角度、题型、难度、数量**。默认「按页面脉络，共 5 道」。
提示词硬约束：**要求里提到页面没讲的内容，必须说明「页面里没有」，不许编**。

生成结果存笔记时，要求在正文顶部原样记录；「改要求重生成」回到面板，旧结果保留。

编辑器里的「出题」走同一条管道（选中文字 → 总结 / 问答 / 填空），
**追加到文末，不替换选区**；只有扩写 / 缩写 / 润色是替换。

## 5. 数据与接口

### 5.1 表变更

`kb_documents` 增加：

| 列 | 类型 | 说明 |
|---|---|---|
| `source_url` | `varchar(1024)` nullable | 网页来源；文件为空 |
| `source_kind` | `varchar(16)` default `'file'` | `file` / `web` |

迁移：`_migrate_kb_source_20261127`，幂等（列存在则跳过）。

### 5.2 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/knowledge/web` | `{url,title?,text?,folder_id?}`；无 `text` 则服务端抓取 |
| GET/PUT/DELETE | `/note/assist/instruction` | 润色要求读写；存 `user_prompt_overrides`，key=`write_assist_instruction` |
| POST | `/browser/open` | 仅桌面壳；创建/复用第二窗口，注入顶栏与浮条 |
| POST | `/note/assist/stream` | **扩展 action**：`polish` / `study_summary` / `study_qa` / `study_cloze`，新增 `instruction` |

`/browser/open` 在 `--browser` 模式返回 `{"mode": "unsupported"}`，前端按钮置灰。

### 5.3 网页入库流程

1. 有 `text`（浏览器已抓好的 DOM 正文）就用它；否则 `httpx` 抓取（10s、2MB、仅 http/https）。
2. `bs4 + lxml` 去 script/style/nav/aside/footer，按文本密度选正文容器，转 Markdown。
3. 文件名 `<清洗后标题>-<sha1(url)[:8]>.md`。
4. **先**抓取与解析成功，**再**删旧切片（`delete_by_filename`，会连 md5 记录一起删），然后入库。
5. 入库后 upsert `kb_documents`（`filename` 唯一），写 `source_url` / `source_kind='web'`。

失败处理：第 1–2 步失败直接报错，不动旧数据；第 4 步入库失败会留下「已删旧、无新」，
需把解析结果写 `backend/logs/web_capture/<hash>.md` 供重试，并在响应里给出该路径。

### 5.4 安全

- **SSRF**：只允许 `http/https`；解析后 IP 命中私网 / 回环 / 链路本地 / 元数据地址一律拒绝；
  重定向后重新校验。
- **桥权限**：`js_api` 方法必须带一次性 nonce；网页自身 JS 直接调用一律拒绝。
- **token**：只存在 Python 进程内存，不写进页面，页面拿不到 JWT。
- **不可信内容**：页面正文喂模型前包 `<untrusted>`，剥伪造闭合标签（沿用 11-27 的实现）。

## 6. 批次

| 批 | 内容 | 完成判据 |
|---|---|---|
| 1 | 方案文档 | 本文 + 两处索引 |
| 2 | 技术验证 spike | 四项能力逐项结论；失败改方案 |
| 3 | 润色 + 设置页要求 | 单测 + 前端构建 |
| 4 | 抓取 + 知识库入库 | SSRF / 覆盖 / 空正文用例 |
| 5 | 浏览器窗口 + 顶栏 + 浮条 | 单气泡互斥 / nonce / 三站点 |
| 6 | 区域截屏 | 125% / 150% 缩放；取消不落文件 |
| 7 | 学习生成 | 要求生效 / 不编 / 追加不覆盖 |
| 8 | 全量验证 | 后端全量 + 前端 + 真机 5 站点 |

## 7. 风险与回滚

| 风险 | 影响 | 处置 |
|---|---|---|
| 注入被站点样式压制 | 浮条错位 / 看不见 | 浮条用 Shadow DOM；失败站点用胶囊兜底 |
| 截屏黑图（WebView2 硬件加速） | 截图不可用 | `PrintWindow` 失败回退屏幕抓取；再失败提示换用整页存 |
| DPI 缩放 | 框选区域偏移 | 用物理像素坐标；按 `devicePixelRatio` 换算 |
| 覆盖更新中断 | 旧切片已删、新切片没入 | 解析结果落盘，响应给出重试路径 |
| 长网页 | 模型上下文超限 | 正文截断到 1.2 万字（头尾保留），笔记只留摘要 |

回滚：批 5/6 任一失败 → 关闭 `/browser/open`，保留批 3/4/7（润色、入库、出题不依赖浏览器窗口）。

## 8. 明确不做

多标签常驻注入、下载管理、书签栏、整页长截图、代理/Cookie 设置、
跨域 iframe 与 PDF 内嵌阅读器里的选区（这三种用胶囊兜底）。


## 9. 实施结果（2026-11-27）

| 项 | 结果 |
|---|---|
| 后端全量 | **1345 passed**（改前 1330，新增 15 条） |
| ruff（app + tests） | clean |
| 前端 | `tsc` / `eslint` / `vite build` 全过 |
| 注入 UI（真机 Bing） | 顶栏 38px、24 个按钮、地址栏取到当前 URL；选中后浮条可见；工具面板 326×264 正常 |
| 区域截屏（125% 缩放） | 200×100 CSS → **249×124** 物理像素，裁偏 ≤1px |
| 入库守卫 | 上传接口在嵌入模型未就绪时会「切分内容为空 → 静默跳过并返回成功」；`save_web_page` 已加**回查索引**，没有条目直接报错，不再产生空的知识库条目 |

⚠️ **联调备注**：端到端写入用独立端口的实例验证到「接口返回 filename / 碎片落库 / quick 返回文本」。
真正落到 Chroma 那一步没能在这个实例上跑通 —— 同机已有正在运行的主实例占着嵌入模型，
第二个实例的 `init_manager.embed_model` 一直是 None。**重启主实例后需要走一遍**：
打开浏览器 → 存入知识库 → 列表出现「网页」条目。


## 10. 第二版改动（2026-11-27 晚，内嵌）

### 10.1 为什么要改

第一版做的是独立第二窗口。用户看到实物后否掉：「我要的是一个内置的窗口，不是单独出来一个」。
同时确认了首页与工具条形态：

1. 首页只有一个居中的搜索框 + 一点装饰，没有列表；
2. 工具条改成**右侧可隐藏竖条**：鼠标贴右边缘滑出，离开 420ms 收起；
3. 左侧加一条**可开可关的浏览历史栏**，点一条就在右边打开；
4. 输入不是网址就按搜索处理（写清楚：像域名才当网址）。

### 10.2 实测结论（spike，脚本已删）

| 项 | 结果 |
|---|---|
| 子窗体嵌入 | `TopLevel=False` → `FormBorderStyle=None` → `Parent=主窗体` → `Bounds`，顺序不能换；换错直接抛 |
| 矩形精度 | 125% 缩放，React 报 `(357.6, 0, 1028.8, 823.2)` CSS → 实际 Bounds `(447, 0, 1286, 1029)` 设备像素，完全对齐 |
| 显隐 | `Visible=False/True` 正常，`window.innerWidth` 跟随 Bounds 变化 |
| 关闭 | ⚠️ **不先把子窗体拆掉，`webview.start()` 不返回**，进程挂在后台；`events.closing` 里调 `controller.shutdown()` 才能干净退出 |
| 导航 | 不能用 `load_url`：它会 clear `loaded` 事件，之后 `evaluate_js` 白等 20 秒报「Main window failed to start」。改用 `location.href = ...` |
| 注入时序 | 在 `loaded` 回调里直接 `evaluate_js` 会卡住（回调也在 GUI 线程），必须另起线程 |

### 10.3 结构变化

| 位置 | 第一版 | 第二版 |
|---|---|---|
| 窗口 | 独立第二窗口（`on_top`） | 主窗口子窗体，随主窗口裁剪/最小化 |
| 顶栏 | 注入 38px 横条 | 取消，导航放右侧竖条 + React 细轨 |
| 首页 | React 输入卡 + 已保存列表 | React 居中搜索框 + 淡渐变，无列表 |
| 历史 | 无 | `browser_history` 表 + 左侧可开合抽屉（React） |
| 位置 | 固定 1200×820 | React 每次布局变化上报矩形（含 dpr），后端按矩形摆放 |
| 桥 | nonce 不变 | nonce 不变，新增 `/browser/bounds` 等控制接口 |

### 10.4 已知限制

1. 原生控件盖不住 HTML：应用自己的 toast / 弹窗如果压在网页区域会被挡住，所以
   弹窗类操作一律放在网页外侧（历史栏、细轨）或改成网页内注入的提示。
2. 圆角、阴影做不到，只能靠留白和 1px 边框。
3. 切换路由靠 `useEffect` 卸载时隐藏；窗口被系统最小化时不用管（子窗体会跟着藏）。
4. 只覆盖整页导航的历史记录；SPA 内部 `pushState` 不记。
5. 新窗口一律就地打开（`target=_blank`、`window.open`、中键点击、`form target=_blank`
   四条路都拦）。代价是靠弹窗完成的 OAuth 登录拿不到独立窗口，会变成主视图跳到授权页。
   另外 `window.open` 被替换成返回 stub 对象，靠 `w.document.write` 往新窗口写内容的
   老站点会失效（不会崩，但写不进去）。

### 10.5 2026-11-28 两处行为修正

用户实测报了两个问题，根因都不在本项目代码里，而是 pywebview 的默认值：

| 现象 | 根因 | 修法 |
|---|---|---|
| 浏览器页面能被鼠标拖走，像没嵌住 | `frameless=True` 时 `easy_drag` 默认 `True`，`webview/js/customize.js` 在 `window` 上挂 `mousedown` → `pywebviewMoveWindow` 直接改窗体 `Location`，子窗体照样被搬 | `create_window(easy_drag=False)` |
| 点搜索结果弹出系统浏览器 | `webview.settings['OPEN_EXTERNAL_LINKS_IN_BROWSER']` 默认 `True`，`EdgeChrome.on_new_window_request` 走 `webbrowser.open` | 见下 |

**为什么没直接把这个全局设置改 False**：知识库的「网页」外链按钮
（`DocumentViewer.tsx`）靠的正是它，改了会在主窗口里加载外部网页，应用界面被顶掉。
所以改成两层：

1. **页面内拦截**（`JS_TEMPLATE`）：覆盖 `window.open`、捕获阶段拦
   `a[target=_blank]` 与中键 `auxclick`、把 `form[target=_blank]` 改成 `_self`。
   绝大多数点击走这条，连 `NewWindowRequested` 都不会触发。
2. **兜底接管**（`_install_new_window_guard`）：monkeypatch
   `EdgeChrome.on_new_window_request`，只对浏览器子窗体改成 `self.load_url(uri)`；
   判断靠 `_NEW_WINDOW_TARGET` 里的当前窗口引用，主窗口仍走系统浏览器。

🔴 守卫必须赶在 `create_window` 之前装：`on_webview_ready` 里做的是
`NewWindowRequested += self.on_new_window_request`，绑定的是当时的 bound method，
事后再改类方法对已绑定的 delegate 无效。pywebview 升级导致方法名变动时静默跳过，
最坏退回「弹系统浏览器」，不影响浏览本身。
