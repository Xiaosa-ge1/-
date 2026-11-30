"""评测用的耗时插桩

为什么需要
----------
`latency` 只有一个总数，看不出 19.5 秒里是模型慢、检索慢还是重排慢。
重排从本地 bge 换成托管 `Qwen3-Reranker-8B` 之后（2026-11-06），这一段走网络，
可能占掉大头，却从来没有被单独测过。

做法
----
挂一个 LangChain callback，在每次 LLM / 工具调用的起止打时间戳。
**不改主流程**（仍然 `ainvoke` 一次跑完），因此不会改变被测行为 ——
评测器为观测而改变被测对象，测出来的东西就没有意义了。

粒度说明
--------
只拆到「每次工具调用」为止。`search_knowledge_tool` 内部还有 向量检索 → 重排
两段，要再细分得往 `search_unified` 里插桩（会侵入业务代码），
留到需要时再做。当前粒度已能回答「是不是检索拖慢的」。
"""

import time
from dataclasses import dataclass

from langchain_core.callbacks import BaseCallbackHandler


@dataclass
class _Span:
    """一次调用的起止；`first_token` 只对 LLM 有意义"""

    name: str
    start: float
    end: float | None = None
    first_token: float | None = None
    ok: bool = True

    def elapsed(self) -> float:
        return (self.end if self.end is not None else time.perf_counter()) - self.start


class TimingCallback(BaseCallbackHandler):
    """记录 LLM 与工具的耗时，汇总成 latency 分解"""

    def __init__(self) -> None:
        super().__init__()
        self.t0 = time.perf_counter()
        self._llm: dict = {}
        self._tools: dict = {}
        self.llm_spans: list[_Span] = []
        self.tool_spans: list[_Span] = []

    # ---------------- LLM ----------------
    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self._llm[run_id] = _Span("llm", time.perf_counter())

    def on_llm_start(self, serialized, prompts, *, run_id, **kwargs):
        # 部分 provider 走 on_llm_start 而非 on_chat_model_start，两个都接
        self._llm.setdefault(run_id, _Span("llm", time.perf_counter()))

    def on_llm_new_token(self, token, *, run_id, **kwargs):
        span = self._llm.get(run_id)
        if span is not None and span.first_token is None:
            span.first_token = time.perf_counter()

    def on_llm_end(self, response, *, run_id, **kwargs):
        span = self._llm.pop(run_id, None)
        if span is not None:
            span.end = time.perf_counter()
            self.llm_spans.append(span)

    def on_llm_error(self, error, *, run_id, **kwargs):
        span = self._llm.pop(run_id, None)
        if span is not None:
            span.end = time.perf_counter()
            span.ok = False
            self.llm_spans.append(span)

    # ---------------- 工具 ----------------
    def on_tool_start(self, serialized, input_str, *, run_id, **kwargs):
        name = (serialized or {}).get("name") or "unknown"
        self._tools[run_id] = _Span(name, time.perf_counter())

    def on_tool_end(self, output, *, run_id, **kwargs):
        span = self._tools.pop(run_id, None)
        if span is not None:
            span.end = time.perf_counter()
            self.tool_spans.append(span)

    def on_tool_error(self, error, *, run_id, **kwargs):
        span = self._tools.pop(run_id, None)
        if span is not None:
            span.end = time.perf_counter()
            span.ok = False
            self.tool_spans.append(span)

    # ---------------- 汇总 ----------------
    def summary(self) -> dict:
        """latency 分解；`overhead` 是采样循环、状态更新等未归因部分"""
        llm = sum(s.elapsed() for s in self.llm_spans)
        tools = sum(s.elapsed() for s in self.tool_spans)
        total = time.perf_counter() - self.t0
        first = min(
            (s.first_token for s in self.llm_spans if s.first_token is not None),
            default=None,
        )
        return {
            "total": round(total, 2),
            "llm": round(llm, 2),
            "tools": round(tools, 2),
            "overhead": round(max(0.0, total - llm - tools), 2),
            # 首字延迟：用户感知的是它，不是总时长。非流式或未触发时为 None
            "ttft": round(first - self.t0, 2) if first is not None else None,
            "llm_calls": len(self.llm_spans),
            "tool_spans": [
                {"name": s.name, "elapsed": round(s.elapsed(), 2), "ok": s.ok}
                for s in self.tool_spans
            ],
        }
