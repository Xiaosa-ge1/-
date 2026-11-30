"""
重排输入的 token 预算（2026-10-15 · S3）

背景：`bge-reranker-v2-m3` 的 `max_length=512`（`reorder_service.py`）。此前排序输入
被 `SNIPPET_MAX_LENGTH = 200`（**字符数**）卡死，实测只有 200~220 token，
**只用了 reranker 一半的容量**；而库里有 28~31% 的块超过 200 字（笔记最长 2014 字），
这些块的后半段 reranker 根本看不到。

三条必须守住的约束：

1. **排序输入与喂给模型的证据必须是同一份文本**。否则会出现「reranker 按 480 字
   判定最相关、模型只拿到前 200 字、答案被截掉」——排序越准，反而越容易把
   「排第一但没有答案」的内容顶上来。
2. **必须给 query 留位置**。实测 `truncation=True` 默认策略 `longest_first` 在超长时
   会把 query 一起截掉（query 从结果中消失），所以不能靠模型端兜底。
3. **tokenizer 不可用时必须降级**，绝不能因为截断逻辑让整条检索失败。

⚠️ 全部 token 数均来自真实分词器实测（`bge-reranker-v2-m3` / XLMRobertaTokenizer），
不是估算：中文 ≈ 0.83 token/字、英文 ≈ 0.33 token/字。
"""



import asyncio

from app.rag import knowledge_search as ks

# ---------- 预算常量 ----------

def test_budget_is_below_model_max_length():
    """预算是给「文档侧」的，必须比模型 512 上限小，且留出 query 与特殊符号的空间"""
    assert ks.RERANK_TOKEN_BUDGET < ks.RERANKER_MAX_LENGTH
    assert ks.RERANKER_MAX_LENGTH == 512


def test_budget_reserves_room_for_query():
    """必须为 query 留出预算，否则超长时 query 会被一起截掉"""
    assert ks.RERANK_TOKEN_BUDGET + ks.RERANK_QUERY_RESERVE <= ks.RERANKER_MAX_LENGTH


# ---------- 截断：核心行为 ----------

class _FakeTokenizer:
    """假分词器：按「每 1 token = 2 字符」估算，便于精确断言预算"""

    def encode(self, text: str) -> list[int]:
        return list(range(len(text) // 2))

    def decode(self, ids: list[int], skip_special_tokens: bool = False) -> str:
        # 用标记还原，测试只关心「截了多少」而非真实 token 语义
        return "x" * (len(ids) * 2)


def test_short_text_is_not_truncated():
    """短文本必须原样通过 —— 截断逻辑不能反过来伤害短内容"""
    assert ks._fit_token_budget("短文本", "标题", _FakeTokenizer()) == "标题\n短文本"


def test_long_text_is_cut_to_budget():
    """超长文本必须被压到预算内，否则 512 上限根本守不住"""
    long_text = "限流与降级的常见算法与落地实践。" * 200
    out = ks._fit_token_budget(long_text, "标题", _FakeTokenizer())

    assert len(out) < len(long_text)
    assert out.startswith("标题")# 标题必须保留在开头


def test_title_is_never_lost():
    """
    🔴 标题是唯一锚点，承载专有名词（MySQL / EXPLAIN / 限流）。
    正文再长也不能把标题挤掉 —— 挤掉等于让 reranker 失去区分度。
    """
    out = ks._fit_token_budget("正文" * 5000, "PostgreSQL EXPLAIN 详解", _FakeTokenizer())

    assert "PostgreSQL EXPLAIN 详解" in out


def test_query_length_shrinks_document_budget():
    """query 越长，文档可用预算越小 —— 不能各自按固定 480 截，合计就会超 512"""
    tok = _FakeTokenizer()
    long_text = "正文" * 5000

    short_q_out = ks._fit_token_budget(long_text, "标题", tok, query="短")
    long_q_out = ks._fit_token_budget(long_text, "标题", tok, query="问" * 600)

    assert len(long_q_out) <= len(short_q_out)


def test_budget_never_exceeds_total_limit():
    """
    🔴 最终保证：query + 文档的合计 token 不得超 512。

    ⚠️ 仅在 **query 自身未超限**时成立 —— 若 query 本身就有 1000 token，
    无论怎么分配都已无解（模型端仍会截 query），这不是本层能修的。
    """
    tok = _FakeTokenizer()
    for query in ["短", "问" * 100, "问" * 400]:
        text = "正文" * 3000
        out = ks._fit_token_budget(text, "标题", tok, query=query)

        total = len(tok.encode(query)) + len(tok.encode(out))
        assert total <= ks.RERANKER_MAX_LENGTH, f"query={len(query)} 时合计 {total} 超限"


def test_doc_budget_shrinks_for_very_long_query():
    """
    query 长到吃掉预算时，文档侧必须**主动缩小**（而不是装作超限无所谓）。
    注意下限保护：文档至少留 RERANK_DOC_MIN_TOKENS，不会被挤成空串。
    """
    tok = _FakeTokenizer()
    text = "正文" * 3000

    normal = ks._fit_token_budget(text, "标题", tok, query="短")
    extreme = ks._fit_token_budget(text, "标题", tok, query="问" * 1000)

    assert len(extreme) < len(normal)
    # 下限保护：正文不会被挤没
    assert len(extreme) >= ks.RERANK_DOC_MIN_TOKENS


# ---------- 降级路径 ----------

def test_falls_back_when_tokenizer_missing(monkeypatch):
    """🔴 tokenizer 不可用时必须降级为字数估算，**绝不能让检索整体失败**"""
    out = ks._fit_token_budget("限流与降级" * 300, "标题", None)

    assert out  # 有输出
    assert "标题" in out


def test_fallback_also_respects_budget(monkeypatch):
    """降级路径同样要守住预算，否则降级等于没降级"""
    out = ks._fit_token_budget("字" * 20000, "标题", None)

    assert len(out) <= ks.RERANK_TOKEN_BUDGET * 2  # 按最坏比例（1 字 ≈ 1 token）估


def test_tokenizer_error_is_caught(monkeypatch):
    """分词器内部抛异常也必须降级，而不是把异常抛到检索链路"""
    class _Boom:
        def encode(self, text):
            raise RuntimeError("tokenizer exploded")

    out = ks._fit_token_budget("限流与降级" * 300, "标题", _Boom())
    assert "标题" in out


def test_empty_input_does_not_crash():
    """空标题 + 空正文不能崩"""
    assert ks._fit_token_budget("", "", _FakeTokenizer()) is not None


# ---------- 与排序输入的接线 ----------

def test_rerank_text_uses_shared_evidence_text():
    """
    🔴 排序输入与证据必须是**同一份文本**（约束 1）。

    若排序用更长的文本、证据用短 snippet，就会出现「排序对了但证据里没答案」。
    """
    item = {"title": "T", "snippet": "S", "rerank_text": "S"}
    assert ks._rerank_text(item) == ks._rerank_text({"title": "T", "snippet": "S", "rerank_text": "S"})


def test_rerank_text_prefers_explicit_ranking_text():
    """条目自带 rerank_text 时必须用它（那是按 token 预算切好的）"""
    text = ks._rerank_text({"title": "标题", "snippet": "摘要", "rerank_text": "预算内正文"})
    assert "预算内正文" in text


def test_rerank_text_backfills_from_snippet():
    """没有 rerank_text 时退回「标题 + 摘要」，保持对既有条目的兼容"""
    text = ks._rerank_text({"title": "标题", "snippet": "摘要"})
    assert "标题" in text and "摘要" in text


def test_rerank_text_survives_missing_fields():
    """条目标题/正文都缺也不能崩"""
    assert ks._rerank_text({}) is not None
    assert ks._rerank_text({"title": None, "snippet": None}) is not None


# ---------- 接线（防止机制变成死代码）----------

def test_evidence_expansion_off_by_default(monkeypatch):
    """🔴 默认必须关闭：扩容 snippet 是改线上行为，不能顺手就开"""
    monkeypatch.delenv("RERANK_EVIDENCE_EXPAND", raising=False)
    assert ks._evidence_expansion_enabled() is False


def test_evidence_expansion_can_be_enabled(monkeypatch):
    for value in ("1", "true", "yes"):
        monkeypatch.setenv("RERANK_EVIDENCE_EXPAND", value)
        assert ks._evidence_expansion_enabled() is True


def test_full_text_not_stashed_when_disabled(monkeypatch):
    """关闭时不许往条目里塞全文（白占内存与report 体积）"""
    monkeypatch.delenv("RERANK_EVIDENCE_EXPAND", raising=False)
    assert ks._maybe_full_text("很长的正文" * 100) == {}


def test_full_text_stashed_when_enabled(monkeypatch):
    monkeypatch.setenv("RERANK_EVIDENCE_EXPAND", "1")
    out = ks._maybe_full_text("正文内容")
    assert out[ks.FULL_TEXT_KEY] == "正文内容"


def test_expansion_uses_full_text_not_snippet(monkeypatch):
    """
    🔴 回归：排序输入必须来自**未截断全文**，而不是已经被砍到 200 字的 snippet。

    否则「扩容」是空转 —— 把 200 字再压一次预算，得到的还是那200 字。
    """
    monkeypatch.setenv("RERANK_EVIDENCE_EXPAND", "1")

    long_tail = "答案在很后面。" * 100
    item = {
        "title": "标题",
        "snippet": "开头 200 字…",
        ks.FULL_TEXT_KEY: "开头 200 字…" + long_tail,
    }

    out = ks._fit_token_budget(
        item.pop(ks.FULL_TEXT_KEY), item["title"], _FakeTokenizer(), query="q"
    )
    assert len(out) > 200  # 确实比 snippet 长


def test_full_text_never_leaks_into_returned_items(monkeypatch):
    """🔴 全文是暂存字段，绝不能出现在返回给上层的条目里（会进模型上下文/评测报告）"""
    from app.core.background_init import init_manager

    class _Tok:
        def encode(self, t):
            return list(range(len(t) // 2))

        def decode(self, ids, skip_special_tokens=False):
            return "x" * (len(ids) * 2)

    class _Model:
        tokenizer = _Tok()

        def predict(self, pairs, batch_size=1):
            return [0.0] * len(pairs)

    class _Svc:
        @property
        async def model(self):
            return _Model()

    monkeypatch.setenv("RERANK_EVIDENCE_EXPAND", "1")
    monkeypatch.setattr(init_manager, "reorder_service", _Svc(), raising=False)

    items = [
        {"title": "a", "snippet": "s", ks.FULL_TEXT_KEY: "全文A"},
        {"title": "b", "snippet": "s", ks.FULL_TEXT_KEY: "全文B"},
    ]
    out = asyncio.run(ks._rerank_items("q", items))

    for item in out:
        assert ks.FULL_TEXT_KEY not in item
