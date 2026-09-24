"""
运行轨迹提取的测试

评测要测的是「Agent 到底调了什么工具、工具回了什么、最后怎么答的」。
这套提取逻辑是评测的观测层，一旦错了所有指标都错，所以必须有测试锁死。
"""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from eval.trace import count_hits, extract_run_trace

SEARCH_OK = """[1] 笔记《PostgreSQL 查询计划》 (source_id: note:n1)
顺序扫描 vs 索引扫描的 cost 对比

[2] 知识库《EXPLAIN 输出字段》 (source_id: kb:abc)
cost 是估算值，不代表真实耗时"""

SEARCH_EMPTY = "未找到相关内容"


def _search_call(call_id: str, query: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{
        "name": "search_knowledge_tool",
        "args": {"query": query},
        "id": call_id,
    }])


def test_count_hits_counts_source_lines():
    """命中数决定「二次检索是否成功」，必须数准"""
    assert count_hits(SEARCH_OK) == 2


def test_count_hits_zero_when_no_result():
    """工具明确说没找到时命中数为 0，不能把提示语当成命中"""
    assert count_hits(SEARCH_EMPTY) == 0


def test_extract_run_trace_reads_tool_calls_in_order():
    """工具调用顺序是判断「会不会换词重试」的依据"""
    messages = [
        HumanMessage("查询计划怎么看"),
        _search_call("c1", "查询计划"),
        ToolMessage(content=SEARCH_OK, tool_call_id="c1", name="search_knowledge_tool"),
        AIMessage(content="顺序扫描和索引扫描的差别在 cost[1]。"),
    ]
    trace = extract_run_trace(messages)
    assert trace["tools_called"] == ["search_knowledge_tool"]
    assert trace["tool_args"][0]["args"]["query"] == "查询计划"


def test_extract_run_trace_pairs_tool_output_with_call():
    """工具输出必须按 tool_call_id 对上号，否则命中数会张冠李戴"""
    messages = [
        HumanMessage("q"),
        _search_call("c1", "第一次用词"),
        ToolMessage(content=SEARCH_EMPTY, tool_call_id="c1", name="search_knowledge_tool"),
        _search_call("c2", "换了个词"),
        ToolMessage(content=SEARCH_OK, tool_call_id="c2", name="search_knowledge_tool"),
        AIMessage(content="答案[1]。"),
    ]
    trace = extract_run_trace(messages)
    assert trace["search_attempts"] == [
        {"query": "第一次用词", "hit_count": 0},
        {"query": "换了个词", "hit_count": 2},
    ]


def test_extract_run_trace_collects_sources():
    """来源只认工具消息——模型自己写的编号不算"""
    messages = [
        HumanMessage("q"),
        _search_call("c1", "查询计划"),
        ToolMessage(content=SEARCH_OK, tool_call_id="c1", name="search_knowledge_tool"),
        AIMessage(content="结论[1][9]。"),
    ]
    trace = extract_run_trace(messages)
    assert [s["source_id"] for s in trace["sources"]] == ["note:n1", "kb:abc"]


def test_extract_run_trace_ignores_note_id_invented_by_model():
    """模型在回答里编的 [8] 不能凭空造出来源"""
    messages = [
        HumanMessage("q"),
        AIMessage(content="我记得有一篇[8] 笔记《我编的》。"),
    ]
    trace = extract_run_trace(messages)
    assert trace["sources"] == []


def test_extract_run_trace_answer_is_last_plain_message():
    """最终回答取最后一条不含工具调用的 AI 消息"""
    messages = [
        HumanMessage("q"),
        _search_call("c1", "查询计划"),
        ToolMessage(content=SEARCH_OK, tool_call_id="c1", name="search_knowledge_tool"),
        AIMessage(content="这是最终回答[1]。"),
    ]
    trace = extract_run_trace(messages)
    assert trace["answer"] == "这是最终回答[1]。"


def test_extract_run_trace_empty_messages():
    """空消息序列不应抛异常，避免单条样本崩掉整个评测"""
    trace = extract_run_trace([])
    assert trace["tools_called"] == []
    assert trace["answer"] == ""
    assert trace["search_attempts"] == []
