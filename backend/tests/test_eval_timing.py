"""评测插桩：耗时分解、token 累加、失败归因（2026-11-17 新增）

这三项的共同前提是「不能因为观测而改变被测行为」，所以全部是旁路采集：
- 耗时走 LangChain callback，不改 `ainvoke` 的调用方式；
- token 从返回的 messages 里读 `usage_metadata`，不额外发请求；
- 失败归因是后置计算，不改任何判定。

测试重点不是精度（真实时间无法断言），而是**结构与分支**：
事件配对有没有漏、token 是不是全部累加、归因优先级对不对。
"""

from langchain_core.messages import AIMessage, HumanMessage

from eval.metrics import classify_failure, summarize_latency
from eval.timing import TimingCallback
from eval.trace import extract_run_trace


class TestTimingCallback:
    def test_一次LLM调用被统计(self):
        cb = TimingCallback()
        cb.on_chat_model_start({}, [], run_id="r1")
        cb.on_llm_end(None, run_id="r1")
        s = cb.summary()
        assert s["llm_calls"] == 1
        assert s["llm"] >= 0
        assert s["total"] >= s["llm"]

    def test_多轮LLM调用累加(self):
        cb = TimingCallback()
        for i in range(3):
            cb.on_chat_model_start({}, [], run_id=f"r{i}")
            cb.on_llm_end(None, run_id=f"r{i}")
        assert cb.summary()["llm_calls"] == 3

    def test_工具调用带名称与成败(self):
        cb = TimingCallback()
        cb.on_tool_start({"name": "find_notes_tool"}, "", run_id="t1")
        cb.on_tool_end("ok", run_id="t1")
        cb.on_tool_start({"name": "delete_note_tool"}, "", run_id="t2")
        cb.on_tool_error(RuntimeError("boom"), run_id="t2")
        spans = cb.summary()["tool_spans"]
        assert [s["name"] for s in spans] == ["find_notes_tool", "delete_note_tool"]
        assert spans[0]["ok"] is True
        assert spans[1]["ok"] is False

    def test_首字延迟取最早的一次(self):
        cb = TimingCallback()
        cb.on_chat_model_start({}, [], run_id="r1")
        cb.on_llm_new_token("a", run_id="r1")
        cb.on_llm_new_token("b", run_id="r1")  # 第二次不应覆盖
        cb.on_llm_end(None, run_id="r1")
        ttft = cb.summary()["ttft"]
        assert ttft is not None and ttft >= 0

    def test_没有首字时ttft为空(self):
        """非流式或 provider 不回调时不能编一个 0 出来"""
        cb = TimingCallback()
        cb.on_chat_model_start({}, [], run_id="r1")
        cb.on_llm_end(None, run_id="r1")
        assert cb.summary()["ttft"] is None

    def test_未结束的调用不报错(self):
        cb = TimingCallback()
        cb.on_chat_model_start({}, [], run_id="r1")  # 不调 end
        s = cb.summary()
        assert s["llm"] >= 0


class TestTokenAccumulation:
    def test_多轮token全部累加(self):
        """一轮 Agent 可能调多次模型，只取最后一条会严重低估成本"""
        messages = [
            HumanMessage("问题"),
            AIMessage(
                content="",
                tool_calls=[{"name": "find_notes_tool", "args": {}, "id": "c1"}],
                usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
            ),
            AIMessage(
                content="答案",
                usage_metadata={"input_tokens": 200, "output_tokens": 50, "total_tokens": 250},
            ),
        ]
        tokens = extract_run_trace(messages)["tokens"]
        assert tokens == {"input": 300, "output": 70}

    def test_没有usage时记零而不是崩(self):
        messages = [HumanMessage("问题"), AIMessage(content="答案")]
        assert extract_run_trace(messages)["tokens"] == {"input": 0, "output": 0}


class TestClassifyFailure:
    def _r(self, **kw):
        base = {"id": "q1", "error": None, "tools_called": [], "expected_tools": []}
        base.update(kw)
        return base

    def test_执行异常优先(self):
        assert classify_failure(self._r(error="TimeoutError")) == "execution_error"

    def test_超预算先于工具错(self):
        r = self._r(expected_tools=["search_knowledge_tool"], max_tool_calls=3,
                    tools_called=["search_knowledge_tool"] * 4)
        assert classify_failure(r) == "over_budget"

    def test_工具选错(self):
        r = self._r(expected_tools=["find_notes_tool"], tools_called=["search_knowledge_tool"])
        assert classify_failure(r) == "tool_wrong"

    def test_检索未命中(self):
        r = self._r(
            expected_tools=["search_knowledge_tool"],
            tools_called=["search_knowledge_tool"],
            ground_truth_title="某篇",
            sources=[{"title": "另一篇"}],
        )
        assert classify_failure(r) == "retrieval_miss"

    def test_该拒答没拒答(self):
        r = self._r(
            expected_tools=["search_knowledge_tool"],
            tools_called=["search_knowledge_tool"],
            should_refuse=True,
            answer="这个方法可以这样用：先……",
        )
        assert classify_failure(r) == "no_refusal"

    def test_全对时归为ok(self):
        assert classify_failure(self._r()) == "ok"


class TestSummarizeLatency:
    def test_分位数与token合计(self):
        records = [
            {"latency": 10.0, "tokens": {"input": 100, "output": 10},
             "latency_detail": {"llm": 4, "tools": 3, "overhead": 3, "ttft": 1.0}},
            {"latency": 20.0, "tokens": {"input": 200, "output": 20},
             "latency_detail": {"llm": 8, "tools": 6, "overhead": 6, "ttft": 2.0}},
            {"latency": 30.0, "tokens": {"input": 300, "output": 30},
             "latency_detail": {"llm": 12, "tools": 9, "overhead": 9, "ttft": None}},
        ]
        s = summarize_latency(records)
        assert s["count"] == 3
        assert s["p50"] == 20.0
        assert s["max"] == 30.0
        assert s["tokens_in"] == 600
        assert s["tokens_out"] == 60
        # 只有两条有 ttft，不能被 None 拉低
        assert s["avg_ttft"] == 1.5
        assert s["ttft_coverage"] == "2/3"

    def test_空记录不崩(self):
        s = summarize_latency([])
        assert s["count"] == 0 and s["p50"] == 0.0
