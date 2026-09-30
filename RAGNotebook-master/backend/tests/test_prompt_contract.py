from app.utils.prompt_loader import load_prompt


def test_prompt_requires_numbered_citation():
    """必须要求模型用 [编号] 标注来源，否则前端无法解析出来源卡片"""
    prompt = load_prompt("main_prompt")
    assert "[1]" in prompt


def test_prompt_allows_retry_with_new_keyword():
    """必须允许首次检索无果时换关键词重试，否则 Agent 无法自我纠正"""
    prompt = load_prompt("main_prompt")
    assert "换个关键词" in prompt or "换关键词" in prompt


def test_prompt_forbids_fabricating_when_no_result():
    """必须明确禁止在资料不足时编造，这是知识库产品的底线"""
    prompt = load_prompt("main_prompt")
    assert "不得编造" in prompt or "禁止编造" in prompt


def test_prompt_points_to_unified_search_tool():
    """必须指向统一检索工具，否则模型不知道该用哪个工具查资料"""
    prompt = load_prompt("main_prompt")
    assert "search_knowledge_tool" in prompt
    assert "search_notes_tool" not in prompt


def test_prompt_mentions_two_stage_retrieval():
    """必须告诉模型片段不足时能取全文，否则两级检索的第二级永远不会被用上"""
    prompt = load_prompt("main_prompt")
    assert "get_document_detail_tool" in prompt


# ---------- 拒答行为契约（评测发现的行为缺陷，2026-09-25 补） ----------

def test_prompt_forbids_answering_from_own_knowledge_when_search_failed():
    """⚠️ 关键回归：检索确认无结果后不得用模型自身知识作答。

    评测实测：模型承认「库里没有」之后，紧接着用自己的知识讲起了
    Module Federation——这等于把「库里没有」偷换成「我知道」，
    绕过了整条溯源链路，是知识库产品最危险的失败模式。
    """
    prompt = load_prompt("main_prompt")
    assert "不得使用你自己的知识" in prompt or "不要用你自己的知识" in prompt


def test_prompt_no_longer_unconditionally_answers_from_own_knowledge():
    """旧的「没有参考资料就直接凭自身知识回答」必须被删掉，否则与拒答要求自相矛盾"""
    prompt = load_prompt("main_prompt")
    assert "当没有提供参考资料时，基于你的知识直接回答" not in prompt


def test_prompt_distinguishes_irrelevant_hits_from_real_ones():
    """检索有返回但都不相关时，必须明确不能拿来当依据（否则会挂一屏无关来源）"""
    prompt = load_prompt("main_prompt")
    assert "不相关" in prompt


def test_prompt_requires_asking_before_creating_note_on_miss():
    """确实没有资料时可以帮用户新建笔记，但必须先征得同意，不能擅自写库"""
    prompt = load_prompt("main_prompt")
    assert "先询问" in prompt or "征得同意" in prompt
