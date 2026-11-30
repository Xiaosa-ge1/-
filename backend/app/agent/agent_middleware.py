from langchain.agents import AgentState
from langchain.agents.middleware import (
    ToolCallLimitMiddleware,
    after_agent,
    after_model,
    before_agent,
    before_model,
    wrap_model_call,
    wrap_tool_call,
)
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.runtime import Runtime

from app.core.logger_handler import logger

# 单轮对话内允许的工具调用次数上限。
# LangGraph 没有 AgentExecutor 的 max_iterations，用这个兜底，
# 防止检索持续无果时模型反复重试停不下来（正常路径远低于此值）。
TOOL_CALL_RUN_LIMIT = 10

#: 单轮 token 预算（2026-11-27）。超过后**不再执行工具**，让模型用已有信息收尾。
#: 6 万是正常对话（含 3~5 次检索）的 3~5 倍，触发只说明链路失控，不是正常长任务。
TOKEN_BUDGET = 60_000


def _used_tokens(messages) -> int:
    """本轮已消耗的 token。

    直接遍历 state 里的 AIMessage 累加 `usage_metadata.total_tokens` ——
    每次模型调用都会在消息上留下完整用量，比在流式 chunk 里猜增量可靠。

    ⚠️ 前提是 usage 可信。SiliconFlow 的流式响应每个 chunk 都带累计 usage，
    LangChain 逐块相加会平方级膨胀 —— 那个问题在**模型构造处**修掉了
    （`app/utils/stream_usage.py`），所以这里拿到的是真值，不需要再防御。

    🔴 只统计**最后一条 HumanMessage 之后**的消息：state 里还带着会话历史，
    历史消息万一带 usage_metadata（同进程复用消息对象时可能发生），
    会把前几轮的成本算进本轮，让预算提前触发。
    """
    items = list(messages or [])
    start = 0
    for i in range(len(items) - 1, -1, -1):
        if isinstance(items[i], HumanMessage):
            start = i + 1
            break
    total = 0
    for message in items[start:]:
        usage = getattr(message, "usage_metadata", None)
        if isinstance(usage, dict):
            total += int(usage.get("total_tokens") or 0)
    return total


def _tool_error_message(request, exc: Exception) -> ToolMessage:
    """把工具异常转成 `status="error"` 的 tool_result。

    🔴 三条硬要求（2026-11-27）：
    1. 不能让异常冒泡成整轮 500 —— 用户会丢掉已经生成的半段回答；
    2. 错误信息要具体（工具名 + 异常类型 + 前 200 字），模型才能自己纠错；
    3. 不带堆栈、不带密钥。
    """
    name = request.tool_call.get("name") or "unknown"
    detail = str(exc).replace("\n", " ")[:200]
    return ToolMessage(
        content=f"工具 {name} 执行出错（{type(exc).__name__}）：{detail}",
        tool_call_id=request.tool_call.get("id") or "",
        name=name,
        status="error",
    )


@before_agent
def log_before_agent(status: AgentState, runtime: Runtime):
    """agent 运行前执行此函数"""
    logger.info(f"[before_agent] agent启动， 输入：{status['messages']}， 共{len(status['messages'])}条消息")


@after_agent
def log_after_agent(status: AgentState, runtime: Runtime):
    """agent 运行后执行此函数"""
    logger.info(f"[after_agent] agent运行结束， 输出：{status['messages']}， 共{len(status['messages'])}条消息")

@before_model
def log_before_model(status: AgentState, runtime: Runtime):
    """model 运行前执行此函数"""
    logger.info(f"[before_model] model启动， 输入：{status['messages']}， 共{len(status['messages'])}条消息")


@after_model
def log_after_model(status: AgentState, runtime: Runtime):
    """model 运行后执行此函数"""
    logger.info(f"[after_model] model运行结束， 输出：{status['messages']}， 共{len(status['messages'])}条消息")

@wrap_model_call
async def model_call_hook(request, handler):
    """
    model 调用前执行此函数

    必须为 async：整个服务在异步上下文（ainvoke / astream）中运行，
    只定义同步版本会抛 NotImplementedError: awrap_model_call is not available。
    """
    logger.info("模型调用了")
    return await handler(request)

async def _guarded_tool_call(request, handler):
    """工具调用的实际守卫：预算拦截 + 异常兜底。

    单独抽出来是为了能直接单测 —— `@wrap_tool_call` 装饰后拿到的是 middleware
    对象、不可调用，测不到里面的分支。
    """
    name = request.tool_call.get("name") or "unknown"
    logger.info(f"工具{name}调用了, 传入参数{request.tool_call.get('args')}")

    used = _used_tokens(request.state.get("messages", []))
    if used >= TOKEN_BUDGET:
        logger.warning(f"【Agent】工具 {name} 被预算拦截，本轮已用 {used} token")
        return ToolMessage(
            content=(
                f"本轮已用 {used} token，达到预算 {TOKEN_BUDGET}。"
                "不要再调用工具，直接基于已有信息给出结论；"
                "信息不足就说明缺什么，不要编。"
            ),
            tool_call_id=request.tool_call.get("id") or "",
            name=name,
            status="error",
        )

    try:
        return await handler(request)
    except Exception as e:  # noqa: BLE001 - 工具错误必须变成数据，不能中断整轮
        logger.error(f"工具 {name} 执行失败，已转成 error tool_result: {e}", exc_info=True)
        return _tool_error_message(request, e)


@wrap_tool_call
async def tool_call_hook(request, handler):
    """
    tool 调用前执行此函数

    同 model_call_hook，必须提供异步实现，否则异步调用链路会中断。

    🔴 2026-11-27 起承担两件事：
    1. token 预算：本轮累计超过 `TOKEN_BUDGET` 就不再执行工具，
       给模型一条 error tool_result 让它用现有信息收尾；
    2. 异常兜底：任何未捕获异常都转成 `status="error"` 的 tool_result，
       不再冒泡成整轮 SSE 错误（那样用户连半段回答都拿不到）。
    """
    return await _guarded_tool_call(request, handler)


def get_middleware():
    """返回本模块的所有中间件"""
    return [
        log_before_agent,
        log_after_agent,
        log_before_model,
        log_after_model,
        model_call_hook,
        tool_call_hook,
        ToolCallLimitMiddleware(run_limit=TOOL_CALL_RUN_LIMIT),
    ]
