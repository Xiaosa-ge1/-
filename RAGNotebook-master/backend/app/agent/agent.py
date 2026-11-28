import asyncio
import json
import os
from collections.abc import AsyncGenerator

from langchain.agents import create_agent as create_langgraph_agent
from langchain_community.chat_models import ChatTongyi
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from langchain_ollama import ChatOllama

from app.agent.agent_middleware import get_middleware
from app.agent.agent_tools import (
    create_note_tool,
    create_plan_tool,
    delete_note_tool,
    delete_plan_tool,
    find_notes_tool,
    forget_tool,
    get_document_detail_tool,
    get_related_notes_tool,
    get_today_reviews_tool,
    list_plans_tool,
    load_skill_tool,
    mark_reviewed_tool,
    merge_notes_tool,
    recall_tool,
    remember_tool,
    save_fragment_tool,
    search_knowledge_tool,
    set_current_user_id,
    update_note_tool,
    update_plan_tool,
    what_time_is_now,
)
from app.agent.web_tools import browse_webpage
from app.core.logger_handler import logger
from app.db.db_config import AsyncSessionLocal
from app.rag.knowledge_search import build_sources_event, build_suggestion_event, has_created_note
from app.services import session_manager as sm
from app.services import skill_override_service
from app.services.chat_context_service import build_reference_block
from app.services.mcp_server_manager import mcp_server_manager
from app.services.memory_service import memory_service
from app.services.model_config_service import model_config_service
from app.services.skill_service import skill_service
from app.utils.factory import build_openai_compat_chat_model
from app.utils.prompt_loader import load_prompt

#: 单轮对话的总时限（2026-11-27）。正常一轮 8~20 秒，120 秒只用来兜住失控链路：
#: 模型反复调工具、MCP 卡死、网络半断。到点主动取消，别让用户一直等。
AGENT_TURN_TIMEOUT = 120


class _NormalizedTongyi(ChatTongyi):
    """
    ChatTongyi wrapper：修复 Qwen3 流式 tool_calls arguments 格式问题。

    根因：Tongyi SDK 的 subtract_client_response 用字符串替换计算 arguments
    增量（如 '{"title": "量子"}'.replace('{"title":', '') → ': "量子"}'），
    产生非法 JSON 片段，check_response 报错。
    解决：重写 subtract_client_response，对 arguments 使用完整替换而非增量减法。
    """

    class Config:
        arbitrary_types_allowed = True

    def subtract_client_response(self, resp, prev_resp):
        """重写 delta 计算：arguments 使用完整值而非增量减法。"""
        import json as _json

        resp_copy = _json.loads(_json.dumps(resp))
        choice = resp_copy["output"]["choices"][0]
        message = choice["message"]

        prev_resp_copy = _json.loads(_json.dumps(prev_resp))
        prev_choice = prev_resp_copy["output"]["choices"][0]
        prev_message = prev_choice["message"]

        message["content"] = message["content"].replace(prev_message["content"], "")

        if message.get("tool_calls"):
            for index, tool_call in enumerate(message["tool_calls"]):
                function = tool_call["function"]
                if prev_message.get("tool_calls") and index < len(prev_message["tool_calls"]):
                    prev_function = prev_message["tool_calls"][index]["function"]
                    if "name" in function:
                        function["name"] = function["name"].replace(
                            prev_function["name"], ""
                        )
                    # 关键修复：arguments 不做增量减法，保留完整值
                    # 原始逻辑会产生非法 JSON 片段

        return resp_copy


class AgentFactory:
    """
    生产 Agent 工厂类
    支持：
    - 每次调用创建全新的 AgentExecutor 实例
    - 动态注入工具、提示词、模型配置
    - 支持异步流式调用
    """

    def __init__(
            self,
            model: str | None = None,
            api_key: str | None = None,
            default_tools: list[BaseTool] | None = None,
            default_middleware: list | None = None,
            default_system_prompt: str | None = None,
    ):
        """
        初始化工厂配置（仅配置，不创建实例）
        :param model: 显式指定的模型名；None 时由各 provider 分支取自己的配置
                      （此前硬编码 "qwen3-max"，导致改 .env 不生效——已移除）
        :param api_key: 默认 API Key（不传则从env读取）
        :param default_tools: 默认工具列表
        :param default_system_prompt: 默认系统提示词
        """
        self.model = model
        self.api_key = api_key or os.getenv("CHAT_API_KEY")
        self.default_tools = default_tools or self._get_default_tools()
        self.default_middleware = default_middleware or self._get_default_middleware()
        self.default_system_prompt = default_system_prompt or self._get_default_system_prompt()

    @staticmethod
    def _get_default_tools() -> list[BaseTool]:
        """获取默认工具列表"""
        tools = [
            what_time_is_now,
            # 统一检索：同时覆盖笔记与知识库，取代原先仅搜笔记的 search_notes_tool
            search_knowledge_tool,
            # 两级检索的第二级：片段不够时按 source_id 取全文
            get_document_detail_tool,
            # 精确查询：数量/时间范围/标题关键词/分类归属。取代只给统计的 get_note_stats_tool
            find_notes_tool,
            get_today_reviews_tool,
            mark_reviewed_tool,
            create_note_tool,
            # 笔记的改 / 删 / 合并：都要 note_id，由 find_notes_tool 提供；
            # 删一次只允许一篇，合并默认保留原件（见各自 description）
            update_note_tool,
            delete_note_tool,
            merge_notes_tool,
            # 随手记：一句话存成笔记，和 create_note 的区别是「不需要用户给标题」
            save_fragment_tool,
            get_related_notes_tool,
            # 计划：与笔记同表，但只在计划页/工具里出现，不进笔记列表与检索
            create_plan_tool,
            list_plans_tool,
            # 改/删都要 plan_id，由 list_plans_tool 提供 —— 只给序号会改错行
            update_plan_tool,
            delete_plan_tool,
            # 记忆：只存「付出过试错成本才得到的知识」，能工具查到的状态一律不记
            # （边界写在各自 description 里，服务层不做关键词拦截）
            remember_tool,
            recall_tool,
            forget_tool,
            # 技能：把「做事的口径」按需取进来（提示词里只有清单，正文在这里加载）
            load_skill_tool,
        ]
        return tools

    def _tools_for_round(self) -> list[BaseTool]:
        """每轮现算工具集。

        浏览器服务是后台任务拉起的，可能比应用晚几十秒才就绪。工具必须在
        **每一轮**重新判断，而不是在工厂初始化时定死 —— 否则用户第一次问网页
        时它还没起来，之后就一直用不上了，只能重启应用。
        """
        if not mcp_server_manager.is_ready:
            return self.default_tools
        if any(t.name == browse_webpage.name for t in self.default_tools):
            return self.default_tools
        return [*self.default_tools, browse_webpage]

    def _get_default_middleware(self) -> list:
        """获取默认中间件列表"""
        return get_middleware()

    @staticmethod
    def _get_default_system_prompt() -> str:
        """获取默认系统提示词"""
        return load_prompt('main_prompt')

    def _create_chat_model(
        self,
        custom_model: str | None = None,
        custom_thinking: bool | None = None,
        model_config: dict | None = None,
        streaming: bool = True,
    ):
        """内部方法：根据LLM_TYPE创建聊天模型实例

        :param custom_thinking: 仅 OPENAI_COMPAT 生效，None 表示读环境变量。
            语音链路用它按请求关思考，不影响其他链路。
        :param model_config: 用户在设置页配置的网关（base_url / api_key / model）。
            传了就走 OpenAI 兼容分支，**无视 LLM_TYPE** —— LLM_TYPE 是进程级
            配置，用户切换模型不该要求他改 .env 再重启。
        :param streaming: 是否流式。默认 True（页面要逐字出）。
            🔴 **评测必须传 False**（2026-11-28）：SiliconFlow 的 DeepSeek 在流式下
            **每个 chunk 都上报累计 usage**，LangChain 逐块求和 → 平方膨胀
            （实测一句 54 字的话被报成 2956 output token，实际 38）。
            `agent_middleware._used_tokens` 累加它 → 第 2 轮就超预算 →
            所有工具被拦 → 模型以为失败反复重试 → 死循环，0 条样本跑完却烧掉 85 万 token。
            Qwen 网关只在最后一块上报，所以此前从未暴露。
        """
        if model_config and model_config.get("base_url"):
            return build_openai_compat_chat_model(
                model_name=custom_model or model_config.get("model"),
                base_url=model_config["base_url"],
                api_key=model_config.get("api_key"),
                streaming=streaming,
                thinking=(
                    custom_thinking
                    if custom_thinking is not None
                    else model_config.get("thinking")
                ),
                # 第三方网关未必认这两个字段，按配置决定发不发
                send_thinking=bool(model_config.get("send_thinking")),
                send_sampling=bool(model_config.get("send_sampling", True)),
            )

        llm_type = os.getenv("LLM_TYPE", "ALIYUN").upper()

        if llm_type == "OLLAMA":
            model_name = (
                custom_model
                or os.getenv("OLLAMA_MODEL_NAME")
                or self.model
                or "qwen3:7b"
            )
            base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")

            logger.info(f"🤖 Agent使用Ollama模型: {model_name}")

            return ChatOllama(
                model=model_name,
                base_url=base_url,
                streaming=streaming,
                top_p=0.7,
            )

        elif llm_type == "ALIYUN":
            api_key = os.getenv("ALIYUN_ACCESS_KEY_SECRET")
            base_url = os.getenv("ALIYUN_BASE_URL")
            model_name = (
                custom_model
                or os.getenv("ALIYUN_MODEL_NAME")
                or os.getenv("CHAT_MODEL_NAME")
                or self.model
                or "qwen3-max"
            )

            logger.info(f"🤖 Agent使用阿里云百炼模型: {model_name}")

            return _NormalizedTongyi(
                model=model_name,
                api_key=api_key,
                base_url=base_url,
                streaming=streaming,
                top_p=0.7,
            )

        elif llm_type == "OPENAI_COMPAT":
            # 新网关走标准 OpenAI 协议：不套 _NormalizedTongyi（那是修 ChatTongyi 的）。
            # model_name 为 None 时由 helper 读 CHAT_MODEL。
            logger.info("🤖 Agent使用 OpenAI 兼容网关模型")

            return build_openai_compat_chat_model(
                "CHAT",
                model_name=custom_model or self.model,
                streaming=streaming,
                thinking=custom_thinking,
                # 🔴 不传 top_p → 走 `_default_sampling('CHAT')` 的按链路默认值
                # （temperature=0.3 / top_p=0.9 / seed=42），见 utils/factory.py
            )

        else:
            raise ValueError(
                f"不支持的LLM_TYPE: {llm_type}，可选值: ALIYUN, OLLAMA, OPENAI_COMPAT"
            )

    def create_agent(
            self,
            custom_tools: list[BaseTool] | None = None,
            custom_model: str | None = None,
            custom_system_prompt: str | None = None,
            custom_middleware: list | None = None,
            custom_thinking: bool | None = None,
            model_config: dict | None = None,
            streaming: bool = True,
    ):
        """
        核心工厂方法：创建全新的 LangGraph Agent 实例

        相比 AgentExecutor，LangGraph 的 create_agent 会真正消费 middleware，
        日志、工具调用追踪等钩子才会生效（此前挂在 AgentExecutor 上属于死代码）。

        :param custom_tools: 自定义工具列表（覆盖默认）
        :param custom_model: 自定义模型（覆盖默认）
        :param custom_system_prompt: 自定义系统提示词（覆盖默认）
        :param custom_middleware: 自定义中间件列表（覆盖默认）
        :param custom_thinking: None = 读 `CHAT_ENABLE_THINKING`（默认行为，页面与评测走这条）；
            传 False 只对本次 Agent 实例关思考，用于语音链路
        :param model_config: 用户自定义网关配置（见 model_config_service）
        :param streaming: 默认 True（页面逐字输出）。**评测传 False** ——
            流式 usage 在部分网关（SiliconFlow/DeepSeek）会逐块累加导致预算误判，
            详见 `_create_chat_model` 的说明。
        :return: 编译后的 LangGraph 图
        """
        chat_model = self._create_chat_model(
            custom_model=custom_model,
            custom_thinking=custom_thinking,
            model_config=model_config,
            streaming=streaming,
        )
        tools = custom_tools or self._tools_for_round()
        middleware = custom_middleware if custom_middleware is not None else self.default_middleware
        system_prompt = custom_system_prompt or self.default_system_prompt

        return create_langgraph_agent(
            chat_model,
            tools=tools,
            system_prompt=system_prompt,
            middleware=middleware,
        )


# 初始化全局工厂配置
agent_factory = AgentFactory()


def _new_turn_config() -> dict:
    """每次请求新建的运行配置。

    `source_index` 是本轮的引用编号表（source_id → 全局唯一编号），
    由 `search_knowledge_tool` / `get_document_detail_tool` 共享：
    同一篇资料在一次回答里只能有一个编号，否则模型写的 `[2]`
    会和来源卡片对不上（见 agent_tools._assign_source_indexes）。
    """
    return {"configurable": {"source_index": {}}}


def build_messages(history: list[tuple] | None, query: str) -> list[BaseMessage]:
    """
    构造 LangGraph 输入消息序列

    :param history: 会话历史 [(user_msg, assistant_msg), ...]
    :param query: 本次用户输入
    :return: 消息列表
    """
    messages: list[BaseMessage] = []
    if history:
        for user_msg, assistant_msg in history:
            messages.append(HumanMessage(content=user_msg))
            messages.append(AIMessage(content=assistant_msg))
    messages.append(HumanMessage(content=query))
    return messages


def extract_final_text(result: dict) -> str:
    """
    从 LangGraph 返回结果中取出最终回答

    末尾可能带 tool_calls 的消息是中间步骤，必须跳过，
    取最后一条没有工具调用的 AI 消息才是真正回答。

    :param result: agent.ainvoke 的返回值
    :return: 最终回答文本
    """
    messages = result.get("messages", []) if isinstance(result, dict) else []
    for message in reversed(messages):
        if not isinstance(message, AIMessage):
            continue
        if getattr(message, "tool_calls", None):
            continue
        content = message.content
        if isinstance(content, str) and content:
            return content
        # 多模态返回时 content 是分块列表，拼接文本部分
        if isinstance(content, list):
            texts = [part.get("text", "") for part in content if isinstance(part, dict)]
            joined = "".join(texts)
            if joined:
                return joined
    return "抱歉，我无法理解您的请求。"


def extract_tool_steps(messages: list[BaseMessage]) -> list[dict]:
    """
    从消息序列中提取工具调用步骤，用于前端展示思考过程

    :param messages: LangGraph 完整消息序列
    :return: [{thought, tool, tool_input, tool_output}, ...]
    """
    steps: list[dict] = []
    for message in messages:
        tool_calls = getattr(message, "tool_calls", None)
        if tool_calls:
            for call in tool_calls:
                steps.append({
                    "thought": "",
                    "tool": call.get("name"),
                    "tool_input": call.get("args"),
                    "tool_output": "",
                })
        if isinstance(message, ToolMessage) and steps and not steps[-1]["tool_output"]:
            steps[-1]["tool_output"] = message.content
    return steps


async def get_agent_response(
        query: str,
        history: list[tuple] | None = None,
        user_id: str | None = None,
        custom_tools: list[BaseTool] | None = None,
        **kwargs
):
    """
    获取 Agent 响应（使用工厂创建实例）
    :param query: 用户查询
    :param history: 会话历史 [(user_msg, assistant_msg), ...]
    :param user_id: 用户ID
    :param custom_tools: 自定义工具（可选，用于动态切换工具）
    :param kwargs: 其他工厂参数
    :return: 响应结果
    """
    if user_id:
        set_current_user_id(user_id)
        # 非流式入口同样要认用户配置，否则同一个问题走不同接口会拿到不同模型的答案
        if "model_config" not in kwargs:
            try:
                async with AsyncSessionLocal() as db:
                    cfg = await model_config_service.get_active(db, user_id)
                if cfg:
                    kwargs["model_config"] = cfg
            except Exception as e:
                logger.error(f"读取模型配置失败，使用默认模型: {e}")

    try:
        # 1. 从工厂获取全新的 LangGraph Agent
        agent = agent_factory.create_agent(custom_tools=custom_tools, **kwargs)

        # 2. 构建消息序列并执行
        messages = build_messages(history, query)
        result = await agent.ainvoke({"messages": messages}, config=_new_turn_config())

        # 3. 提取回答与工具调用步骤
        all_messages = result.get("messages", []) if isinstance(result, dict) else []
        steps = extract_tool_steps(all_messages)
        for step in steps:
            logger.info(f"🛠️ [调用工具] {step['tool']}")
            logger.info(f"📥 [工具输入] {step['tool_input']}")
            logger.info(f"📤 [工具结果] {step['tool_output']}")

        return {
            "response": extract_final_text(result),
            "steps": steps
        }

    except Exception as e:
        logger.error(f"Agent 执行错误: {str(e)}", exc_info=True)
        return {
            "response": f"抱歉，处理您的请求时出现了错误: {str(e)}",
            "steps": []
        }

# 网页读取追加的系统提示词。只在浏览器服务**真的就绪**时才拼接 ——
# 不看开关本身，看服务能否握手：写了工具却没接上，模型会去找一个必然失败
# 的工具。评测与关掉开关时逐字不出现，提示词缓存不受影响。
WEB_TOOL_SUFFIX = """

## 网页读取

用户给出 http/https 链接、或要求总结某个网页时，用 `browse_webpage` 读正文。
**不要先拿链接去 `search_knowledge_tool` 里找** —— 笔记里通常没有这个网页，
查了只会得到「未找到」，然后误以为用户没记过。

- 读到正文后照常回答；用户说「存下来 / 记到笔记里」再用 `create_note_tool`，
  标题取页面标题，正文开头保留来源链接。
- 读不到就如实说读不到，**不要凭链接猜内容**。
- 它一次只读一个页面，不会点击、不会翻页；多个链接就分多次调。
"""

# 语音模式追加的系统提示词（2026-11-09）。
# 只在 QueryRequest.voice=True 时拼接，页面打字与评测仍用原提示词。
VOICE_STYLE_SUFFIX = """

【语音模式】本轮提问来自语音，回答会被直接朗读。用户多半正在做别的事，
听你说话是有成本的 —— **少说一句就是帮他省两秒**。默认按下面执行：

1. 只用一句话回答，能一句说清就绝不加第二句；**总长不超过 40 字**。
   **开头不要带「嗯」「好的」「当然」「让我」「我来」这类语气词/过渡词** ——
   第一个字就是答案本身（用户已经听过太多「嗯」了）。
2. 「动作类」请求（记录想法/新建笔记/建计划/标记完成/删除）：**只回结果确认**，
   例如「记下了」「计划已建好，明天九点」「已删除」。
   不要复述刚记录的内容、不要点评、不要追问还要不要做别的 —— 用户要的是「办成了」，不是一段文字。
3. 「查询类」请求：先给结论，最多补一句关键细节；不要列举、不要延伸解读。
4. 即使问题很开放（「给点建议」「怎么做好」「帮我理一理」），也**只给一条最有用的**，
   不要铺开成清单，不要分点，不要同时给三个方案让用户选。
5. 只有用户明确说「详细说」「展开讲讲」时，才允许超出一句话。
6. 不输出 Markdown 标记、表格、代码块、清单和链接。
7. 不复述用户的问题，不说「我在查」「请稍等」这类空话。
   **更不要把内部计划说出来**：「我先查一下」「需要调用 find_notes_tool」「让我确认日期」
   这类话一个都不许出现在回答里 —— 直接去做，只回结果。
8. 需要多步查询时用最少的工具调用拿到结果，不要反复换关键词重试。

再强调一次：**一句话，40 字以内，除非用户让你展开。** 用户要的是「事情办成了」，
不是「一段文字」—— 说多了他不会觉得你专业，只会觉得吵。"""


# ── 工具轨迹留痕（2026-11-12）────────────────────────────────────────
#
# 🔴 为什么必须存：会话表原来只有「最终回答」，工具调过什么、拿到什么，
# 只存在于日志文件里。事后要回答「这个结论当初怎么来的」只能靠时间戳猜。
# 记忆审计的 `evidence_refs` 也因此只能指向笔记，指不回那一轮对话。

_TOOL_ARG_LIMIT = 120       # 参数可能包含整篇笔记正文，压得比结果更狠
_TOOL_RESULT_LIMIT = 500    # 结果保留前 500 字，够定位问题
_TOOL_MAX_CALLS = 20        # 单轮最多留 20 次，防止长链路把消息撑爆


def _clip_tool_value(value, limit: int, depth: int = 0):
    """把工具参数/结果压到可存的体积：保留结构，只切长字符串。"""
    if depth > 3:
        return "…"
    if isinstance(value, str):
        if len(value) <= limit:
            return value
        return value[:limit] + f"…(+{len(value) - limit})"
    if isinstance(value, dict):
        return {str(k): _clip_tool_value(v, limit, depth + 1) for k, v in list(value.items())[:20]}
    if isinstance(value, (list, tuple)):
        return [_clip_tool_value(v, limit, depth + 1) for v in list(value)[:20]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _clip_tool_value(str(value), limit, depth + 1)


def extract_tool_calls(messages: list, max_calls: int = _TOOL_MAX_CALLS) -> list[dict]:
    """从最终消息序列里提取本轮工具调用（名字 + 参数 + 结果）。

    🔴 从 `stream_mode="values"` 的完整消息取，不从流式帧取：
    流式 `tool_call_chunks` 的 arguments 是**分片字符串**，多工具并发时拼起来容易错位；
    `values` 里的 `AIMessage.tool_calls` 已解析好，`ToolMessage.tool_call_id` 又能直接对上结果。
    """
    calls: list[dict] = []
    by_id: dict[str, dict] = {}

    for message in messages:
        for tc in (getattr(message, "tool_calls", None) or []):
            name = tc.get("name") or ""
            if not name:
                continue
            call_id = tc.get("id") or tc.get("tool_call_id") or ""
            item = {
                "name": name,
                "args": _clip_tool_value(tc.get("args") or {}, _TOOL_ARG_LIMIT),
            }
            calls.append(item)
            if call_id:
                by_id[call_id] = item

        call_id = getattr(message, "tool_call_id", None)
        if call_id and call_id in by_id:
            content = getattr(message, "content", "")
            by_id[call_id]["result"] = _clip_tool_value(
                content if isinstance(content, str) else str(content),
                _TOOL_RESULT_LIMIT,
            )

    return calls[-max_calls:]


async def get_agent_stream_response(
        query: str,
        session_id: str,
        user_id: str,
        custom_tools: list[BaseTool] | None = None,
        voice: bool = False,
        skill: str | None = None,
        references: list[dict] | None = None,
        **kwargs
) -> AsyncGenerator[str, None]:
    """
    获取 Agent 流式响应（真流式，模型产出 token 即推送）

    不再接收路由层预检索的上下文：检索已下沉为 Agent 自己的工具，
    由模型决定何时查、查什么、要不要取全文。

    :param query: 用户查询
    :param session_id: 会话 ID
    :param user_id: 用户 ID
    :param custom_tools: 自定义工具（可选）
    :param voice: 语音模式（回答会被朗读：提示词更短更口语。**不关思考** ——
        关思考会让模型把过渡语当最终回答、不生成工具调用，见下方注释）
    :param references: 本轮附上的资料引用（`[{"kind": "note", "id": ...}]`）。
        正文在这里按 user_id 取，不进会话历史
    :param kwargs: 其他参数
    :return: 流式响应生成器
    """
    # 提示词装配：基础提示词 → 记忆块 → 语音约束（顺序不能反）。
    # 🔴 只在调用方**没有**显式传 custom_system_prompt 时才装配：
    # 评测链路走的是显式传入，天然隔离，99 条基线不会因为记忆而漂移。
    if "custom_system_prompt" not in kwargs:
        parts = [agent_factory.default_system_prompt]
        try:
            async with AsyncSessionLocal() as db:
                block = await memory_service.build_l1_block(db, user_id)
            if block:
                parts.append(block)
                logger.info(f"【Agent流式响应】已注入常驻记忆 {block.count(chr(10) + '- ')} 条")
        except Exception as e:
            # 记忆坏了不能拖垮对话：降级为无记忆
            logger.error(f"【Agent流式响应】记忆注入失败，已忽略: {e}")
        # 技能：清单常驻（固定文本，对提示词缓存友好）。
        # 用户在对话框里手动选中的技能**优先于触发词** —— 他明说要用，就别让字面匹配改主意。
        # 覆盖层按用户读：同一个人改过的正文，不能出现在别人的对话里。
        try:
            async with AsyncSessionLocal() as db:
                overrides = await skill_override_service.as_map(db, user_id)
            catalog = skill_service.build_catalog(overrides)
            if catalog:
                parts.append(catalog)

            injection = skill_service.build_forced(skill, overrides) if skill else ""
            if injection:
                logger.info(f"【Agent流式响应】用户手动选中技能 {skill}，正文已注入")
            else:
                # 没选、或选的技能已经不存在 → 退回触发词匹配，不让本轮变成「什么也没注」
                injection = skill_service.build_injection(query, overrides)
                if injection:
                    logger.info("【Agent流式响应】命中技能触发词，技能正文已随本轮注入")
            if injection:
                parts.append(injection)
        except Exception as e:
            # 技能是增强，坏了退回「没有技能」的原始行为
            logger.error(f"【Agent流式响应】技能注入失败，已忽略: {e}")

        # 本轮用户附上的资料（笔记 / 知识库文档 / 临时文件）。
        # 只拼 system prompt，**不拼进 query** —— query 会落库，下一轮连同
        # 两万字一起重发；不进历史正好等于「只对这一轮有效」。
        if references:
            try:
                async with AsyncSessionLocal() as db:
                    block = await build_reference_block(db, user_id, references)
                if block:
                    parts.append(block)
                    logger.info(f"【Agent流式响应】已注入 {len(references)} 份引用资料")
            except Exception as e:
                # 读不到就退回「没附资料」，别让一次读库失败变成问不了
                logger.error(f"【Agent流式响应】引用资料注入失败，已忽略: {e}")

        if voice:
            parts.append(VOICE_STYLE_SUFFIX)
        # 网页工具和这一段提示词一起出现：服务没就绪时，提示词里一个字都不提
        if mcp_server_manager.is_ready:
            parts.append(WEB_TOOL_SUFFIX)
        if len(parts) > 1:
            kwargs["custom_system_prompt"] = "".join(parts)
    # 🔴 2026-11-09 回滚：这里曾设 custom_thinking=False（省约 1.7s），真机验证发现
    # qwen3.8-flash 关闭思考后会把「让我先看看你现在的笔记情况」当成完整回答直接 stop
    # —— tool_calls 为空、output_tokens 只有 8、output_token_details 无 reasoning，
    # Agent 图就地结束，用户什么都拿不到。省下的 1.7s 不值这个代价，语音恢复默认思考。
    # `custom_thinking` 参数保留在工厂里（默认 None，对所有既有调用方无影响）。

    thinking_queue = asyncio.Queue()
    agent_result_holder = {"response": None, "error": None, "messages": []}
    agent_done = asyncio.Event()

    async def run_agent():
        """在独立任务中执行 Agent，模型产出 token 即入队，实现真流式"""
        try:
            set_current_user_id(user_id)

            history = await sm.session_manager.get_history(session_id, user_id)
            logger.info(f"【Agent流式响应】获取会话历史成功，历史记录数: {len(history)}")

            messages = build_messages(history, query)

            # 用户自定义模型：**每轮读一次**（本来每轮就会重建 Agent），
            # 所以在设置页切换后下一句就生效，不需要重启服务。
            if "model_config" not in kwargs:
                try:
                    async with AsyncSessionLocal() as db:
                        cfg = await model_config_service.get_active(db, user_id)
                    if cfg:
                        kwargs["model_config"] = cfg
                        logger.info(
                            f"【Agent流式响应】使用自定义模型 {cfg['model']} @ {cfg['base_url']}"
                        )
                except Exception as e:
                    # 读配置失败退回 .env 的默认模型：不能让一次 DB 抖动变成「问不了」
                    logger.error(f"【Agent流式响应】读取模型配置失败，使用默认模型: {e}")

            agent = agent_factory.create_agent(custom_tools=custom_tools, **kwargs)

            full_response = []
            final_messages: list = []

            # 组合模式：messages 逐 token 推送，values 提供完整消息序列（据此提取来源）
            async for mode, payload in agent.astream(
                {"messages": messages},
                config=_new_turn_config(),
                stream_mode=["messages", "values"],
            ):
                if mode == "messages":
                    message_chunk, metadata = payload
                    # 只取「模型节点」产出的文本；工具节点的内容是调用参数，不能当回答
                    if metadata.get("langgraph_node") != "model":
                        continue

                    # 🔴 **工具调用事件**（2026-10-21 新增）：
                    # Agent 最有辨识度的行为是「它自己决定调什么工具」，
                    # 但此前这些**完全不出现在 SSE 里** ⇒ 前端无从展示，
                    # 用户只看到一个搜索框 ⇒ 「看不出这是 Agent」。
                    tool_chunks = getattr(message_chunk, "tool_call_chunks", None)
                    if tool_chunks:
                        for chunk in tool_chunks:
                            name = (chunk or {}).get("name")
                            if not name:
                                continue  # 只有 args 帧没有 name，等后续帧
                            await thinking_queue.put({
                                "type": "tool_call",
                                "stage": "tool",
                                "tool_name": name,
                            })
                        continue

                    content = getattr(message_chunk, "content", "")
                    if not content or not isinstance(content, str):
                        continue
                    full_response.append(content)
                    await thinking_queue.put(
                        {"type": "response", "content": content, "session_id": session_id}
                    )
                elif mode == "values" and isinstance(payload, dict):
                    final_messages = payload.get("messages", []) or []

            agent_result_holder["messages"] = final_messages
            agent_result_holder["response"] = "".join(full_response) if full_response else "抱歉，我无法理解您的请求。"
        except Exception as e:
            logger.error(f"【Agent流式响应】Agent执行失败: {e}", exc_info=True)
            agent_result_holder["error"] = str(e)
        finally:
            agent_done.set()

    # 启动 Agent 执行任务
    agent_task = asyncio.create_task(run_agent())

    try:
        logger.info(f"【Agent流式响应】开始处理请求，用户ID: {user_id}, 会话ID: {session_id}, 查询: {query}")

        # 先发送初始响应
        yield f"data: {json.dumps({'type': 'response', 'content': '', 'session_id': session_id}, ensure_ascii=False)}\n\n"

        # 首字之前有一段纯空白：模型思考 + 工具往返通常 3~8 秒。
        # 先推一个 stage 帧，「思考过程」区块立刻可见 —— 用户知道请求已经进来了，
        # 而不是盯着一个没有任何反馈的输入框。
        yield f"data: {json.dumps({'type': 'thinking', 'stage': '理解问题', 'content': '正在理解你的问题…'}, ensure_ascii=False)}\n\n"

        # 持续监听队列并实时推送思考事件，同时等待 Agent 完成
        # 🔴 2026-11-27：加整轮时限。到点主动 cancel，避免「模型反复调工具 / MCP 卡死」
        #    让用户无限等待；取消后要把任务收完，否则事件循环关闭时报 Task destroyed。
        deadline = asyncio.get_running_loop().time() + AGENT_TURN_TIMEOUT
        timed_out = False
        while not agent_done.is_set():
            if asyncio.get_running_loop().time() > deadline:
                timed_out = True
                agent_task.cancel()
                break
            try:
                # 使用短超时轮询队列，实现实时推送
                event = await asyncio.wait_for(thinking_queue.get(), timeout=0.1)
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                thinking_queue.task_done()
            except TimeoutError:
                # 超时是正常的，继续等待
                continue

        if timed_out:
            await asyncio.gather(agent_task, return_exceptions=True)
            logger.error(f"【Agent流式响应】超过 {AGENT_TURN_TIMEOUT} 秒未完成，已中止")
            timeout_event = {
                "type": "error",
                "content": (
                    f"本轮超过 {AGENT_TURN_TIMEOUT} 秒未完成，已中止。"
                    "可以换一个更具体的问法再试。"
                ),
                "session_id": session_id,
            }
            yield f"data: {json.dumps(timeout_event, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'type': 'done'}, ensure_ascii=False)}\n\n"
            return

        # Agent 已完成，推送队列中剩余的所有思考事件
        while not thinking_queue.empty():
            try:
                event = thinking_queue.get_nowait()
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                thinking_queue.task_done()
            except asyncio.QueueEmpty:
                break

        # 等待 agent_task 完全结束
        await agent_task

        if agent_result_holder["error"]:
            error_message = f"错误: {agent_result_holder['error']}"
            yield f"data: {json.dumps({'type': 'error', 'content': error_message, 'session_id': session_id}, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'type': 'done'}, ensure_ascii=False)}\n\n"
            return

        response = agent_result_holder["response"]

        # 来源卡片：在 done 之前推送，前端据此渲染可点开的来源
        sources_event = build_sources_event(agent_result_holder["messages"], session_id)
        if sources_event:
            yield f"data: {json.dumps(sources_event, ensure_ascii=False)}\n\n"
            logger.info(f"【Agent流式响应】推送 {len(sources_event['items'])} 条来源")

        # 沉淀建议：回答有实质内容、且本轮没存过笔记时，提示可存成笔记
        suggestion_event = build_suggestion_event(
            query,
            response,
            has_created_note(agent_result_holder["messages"]),
            session_id,
        )
        if suggestion_event:
            yield f"data: {json.dumps(suggestion_event, ensure_ascii=False)}\n\n"

        # 添加到会话历史（连同来源与工具轨迹一起持久化，刷新页面后不丢）
        tool_calls = extract_tool_calls(agent_result_holder["messages"])
        await sm.session_manager.add_message(
            session_id,
            user_id,
            query,
            response,
            sources=sources_event["items"] if sources_event else None,
            tool_calls=tool_calls or None,
        )
        logger.info(
            "【Agent流式响应】添加到会话历史成功"
            + (f"，本轮工具调用 {len(tool_calls)} 次: {[c['name'] for c in tool_calls]}" if tool_calls else "")
        )

        # 正文已在生成过程中实时推送，这里只发结束标记
        yield f"data: {json.dumps({'type': 'done', 'session_id': session_id}, ensure_ascii=False)}\n\n"
        logger.info(f"【Agent流式响应】处理完成，会话ID: {session_id}")

    except Exception as e:
        logger.error(f"【Agent流式响应】处理请求失败: {e}", exc_info=True)

        # 取消 agent 任务
        agent_task.cancel()
        try:
            await agent_task
        except asyncio.CancelledError:
            pass

        error_message = f"错误: {str(e)}"
        yield f"data: {json.dumps({'type': 'error', 'content': error_message, 'session_id': session_id}, ensure_ascii=False)}\n\n"
        yield f"data: {json.dumps({'type': 'done'}, ensure_ascii=False)}\n\n"
