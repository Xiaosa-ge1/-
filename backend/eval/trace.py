"""
运行轨迹提取

评测的**观测层**：从 LangGraph 返回的完整消息序列里，抽取「Agent 做了什么」。
这一层出错，所有指标都会失真，所以全部做成纯函数并有测试锁死。

设计约束（实测得来）：
- 来源只认 ToolMessage。模型自己写在回答里的 [n] 是幻觉，采信它溯源就会指向不存在的资料。
- 工具输出必须按 tool_call_id 配对。多次检索时编号都从 1 重新开始，
  只有靠 id 配对才能知道「哪一次检索命中了多少条」。
"""

from langchain_core.messages import AIMessage, ToolMessage

from app.rag.knowledge_search import SOURCE_LINE_PATTERN

SEARCH_TOOL_NAME = "search_knowledge_tool"


def count_hits(tool_output: str) -> int:
    """
    统计一次检索实际命中多少条

    工具返回的文本里每条来源都是 `[n] 笔记《标题》 (source_id: ...)` 的形式，
    所以用与解析来源相同的正则来数，保证口径一致。

    :param tool_output: 工具返回文本
    :return: 命中条数
    """
    if not tool_output:
        return 0
    return len(SOURCE_LINE_PATTERN.findall(tool_output))


def iter_tool_outputs(record: dict):
    """
    迭代一条评测记录里的 (工具名, 工具输出文本)

    用途：需要按「具体哪个工具返回了什么」做处理时使用（如从 `create_note_tool`
    的返回里解析新建笔记 ID）。`extract_run_trace` 只保留了检索命中数，
    没有保留每个工具的输出原文，所以这里从 `tool_args` 与 `tool_outputs` 重新配对。

    ⚠️ 依赖 `extract_run_trace` 同时写出 `tool_args`（有序、带 id）与
    `tool_outputs`（id → 文本）两个字段，两者按 `id` 配对。

    :param record: 评测记录
    :return: 生成器，产出 (工具名, 输出文本)
    """
    outputs = record.get("tool_outputs") or {}
    for call in record.get("tool_args") or []:
        name = call.get("name") or ""
        yield name, outputs.get(call.get("id") or "", "")


def extract_run_trace(messages: list) -> dict:
    """
    从消息序列提取一次运行的完整轨迹

    :param messages: LangGraph 返回的 messages 列表
    :return: {
        "tools_called": [工具名...]（按调用顺序，含重复）,
        "tool_args": [{"name", "args", "id"}...],
        "tool_outputs": {tool_call_id: 输出文本}（供后置清理等按工具取原文）,
        "search_attempts": [{"query", "hit_count"}...]（仅检索工具）,
        "sources": 结构化来源列表（只来自工具消息）,
        "answer": 最终回答文本,
    }
    """
    from app.rag.knowledge_search import extract_sources_from_messages

    messages = messages or []
    tools_called: list[str] = []
    tool_args: list[dict] = []
    attempts: list[dict] = []

    # 第一遍先收集工具输出：ToolMessage 总是排在触发它的 AIMessage **之后**，
    # 单遍扫描时还拿不到输出（会被判成 0 命中，直接毁掉二次检索指标）。
    outputs_by_id: dict[str, str] = {
        message.tool_call_id: message.content or ""
        for message in messages
        if isinstance(message, ToolMessage)
    }

    # 第二遍按顺序读工具调用
    for message in messages:
        if not isinstance(message, AIMessage):
            continue

        for call in getattr(message, "tool_calls", None) or []:
            name = call.get("name") or ""
            args = call.get("args") or {}
            call_id = call.get("id") or ""
            tools_called.append(name)
            tool_args.append({"name": name, "args": args, "id": call_id})

            if name == SEARCH_TOOL_NAME:
                attempts.append({
                    "query": args.get("query", ""),
                    "hit_count": count_hits(outputs_by_id.get(call_id, "")),
                })

    # 第三遍累加 token：一次 Agent 运行可能有多轮 LLM（每轮工具调用后模型再说一次），
    # 必须全部累加 —— 只取最后一条会严重低估成本。
    tokens_in = 0
    tokens_out = 0
    for message in messages:
        if not isinstance(message, AIMessage):
            continue
        usage = getattr(message, "usage_metadata", None) or {}
        tokens_in += int(usage.get("input_tokens") or 0)
        tokens_out += int(usage.get("output_tokens") or 0)

    return {
        "tools_called": tools_called,
        "tool_args": tool_args,
        "tool_outputs": outputs_by_id,
        "search_attempts": attempts,
        "sources": extract_sources_from_messages(messages),
        "answer": _final_answer(messages),
        "tokens": {"input": tokens_in, "output": tokens_out},
    }


def _final_answer(messages: list) -> str:
    """取最后一条不含工具调用的 AI 消息作为最终回答"""
    for message in reversed(messages):
        if isinstance(message, AIMessage) and not (getattr(message, "tool_calls", None) or []):
            content = message.content
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""
