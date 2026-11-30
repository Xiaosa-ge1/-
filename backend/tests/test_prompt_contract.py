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


# ---------- 渲染格式契约（2026-11-05 补） ----------

def test_prompt_freezes_output_format_rules():
    """前端按 CommonMark + GFM 渲染，格式写错会整段塌成一行。

    实测（2026-11-05 截图）：模型输出 `工作类：\\n9. xxx`，
    而 CommonMark 只允许 **start == 1** 的有序列表打断段落，于是 9~13 项
    被一起吞进同一个 <p>，渲染出来挤成一行；同一次会话的另一条回答改用了
    表格，而渲染器当时没挂 remark-gfm，整块退化成带竖线的纯文本。

    修法双管齐下：前端补 remark-gfm + rehype-sanitize，提示词补「输出格式」
    小节。这条测试锁住提示词这一半，防止以后被当成废话删掉。
    """
    prompt = load_prompt("main_prompt")
    assert "输出格式" in prompt
    assert "空一行" in prompt          # 列表与上文之间必须留空行
    assert "从 1 编到底" in prompt      # 有序列表不能中途换起始数字
    assert "不要用表格" in prompt       # 清单类输出禁止表格


def test_prompt_bans_hash_headings_in_answers():
    """小标题必须用加粗，不能用 # 系标题（2026-11-22 用户反馈）。

    实测：同一会话里模型有时写 `**根因**`、有时写 `## 根因`，
    前端渲染出来字号忽大忽小。提示词里旧的「分节用 `##` 标题」
    正是混用的源头，必须改成统一加粗并显式禁用 # 系标题。
    """
    prompt = load_prompt("main_prompt")
    assert "不要用 `#` / `##` 标题" in prompt
    # 旧的「分节用 ## 标题」指引必须删掉，否则两条规则自相矛盾
    assert "分节用 `##` 标题" not in prompt


def test_prompt_hides_source_id_from_answer_body():
    """source_id 是给 get_document_detail_tool 用的内部句柄，不该出现在正文里。

    来源卡片由服务端从**工具消息**解析，与正文无关，所以隐藏它零副作用。
    """
    prompt = load_prompt("main_prompt")
    assert "不要出现在回答正文里" in prompt


# ---------- 写作助手契约（2026-11-06 补） ----------

def test_write_assistant_prompt_uses_resolved_instruction():
    """动作名不再直接进提示词：模板只留 {instruction} 与 {content}。

    2026-11-27 改：英文动作名（expand / summarize）模型理解不稳定，
    改由 `resolve_assist_instruction` 翻成中文要求；润色允许用户覆盖。
    """
    prompt = load_prompt("write_assistant_prompt")
    assert "continue" not in prompt
    assert "{instruction}" in prompt
    assert "{content}" in prompt
    assert "expand" not in prompt
    assert "summarize" not in prompt


def test_resolve_assist_instruction_maps_and_truncates():
    from app.services.note_service import (
        DEFAULT_POLISH_INSTRUCTION,
        MAX_ASSIST_INSTRUCTION,
        resolve_assist_instruction,
    )

    # 润色：没给要求就用默认；给了就用用户的
    assert resolve_assist_instruction("polish", "") == DEFAULT_POLISH_INSTRUCTION
    assert resolve_assist_instruction("polish", "  更正式  ") == "更正式"
    # 超长截断，避免把整篇示例贴进每次请求
    assert len(resolve_assist_instruction("polish", "字" * 500)) == MAX_ASSIST_INSTRUCTION
    # 另外两个动作有固定要求
    assert "扩写" in resolve_assist_instruction("expand")
    assert "压缩" in resolve_assist_instruction("summarize")
    # 学习类：固定要求 + 用户追加要求
    assert "问答题" in resolve_assist_instruction("study_qa")
    assert "额外要求：像面试官" in resolve_assist_instruction("study_qa", "像面试官")
    assert "填空题" in resolve_assist_instruction("study_cloze")
    assert "知识要点" in resolve_assist_instruction("study_summary")


def test_assist_request_rejects_removed_continue_action():
    """continue 必须被挡在模型调用之前，而不是悄悄降级成别的动作。

    `action` 原来是裸 `str`，会原样插进提示词模板；改成 Literal 后，
    非法值在 FastAPI 入参校验阶段就 422。
    """
    import pytest
    from pydantic import ValidationError

    from app.router.note_router import AssistRequest

    assert AssistRequest(content="x", action="expand").action == "expand"
    assert AssistRequest(content="x", action="summarize").action == "summarize"
    assert AssistRequest(content="x", action="polish").action == "polish"
    assert AssistRequest(content="x", action="study_qa").action == "study_qa"
    # 不传时默认扩写（最常用的一种，降低前端接线成本）
    assert AssistRequest(content="x").action == "expand"
    with pytest.raises(ValidationError):
        AssistRequest(content="x", action="continue")


# ---------- 口述建计划的确认约束（2026-11-06 第三批） ----------

def test_main_prompt_requires_confirmation_before_creating_plan():
    """口述建计划必须先复述、拿到确认才落库。

    模型看到的内容有两处：系统提示词和工具描述。提示词里漏了这条，
    它会直接把「下午三点看牙医」建成计划 —— 而 ASR 错字、日期听岔、
    时段解析失败三层叠加，错一次就污染数据。
    """
    prompt = load_prompt("main_prompt")
    assert "复述" in prompt
    assert "明确同意后再调 `create_plan_tool`" in prompt


def test_create_plan_tool_description_requires_confirmation():
    """工具描述也要写 —— 模型选工具时主要看这段，不看系统提示词"""
    from app.agent.agent_tools import create_plan_tool

    description = create_plan_tool.description or ""
    assert "只在用户确认后才能调用" in description
    assert "不得调用" in description



# ---------- 拒绝存储后必须追问意图（2026-11-14 补） ----------

def test_prompt_requires_followup_when_refusing_volatile_fact():
    """用户报出余额/库存这类会变的状态时，不能只回一句「我不存」。

    实测（2026-11-14 截图）：用户说「我账户余额现在是 128 元」，
    助手只声明「这条我不存」就结束了；用户不得不自己再补一句
    「请帮我记在笔记里」。拒绝的是**存储**，不是**帮助**。
    """
    prompt = load_prompt("main_prompt")
    assert "拒绝之后要追问" in prompt
    assert "追问他想干什么" in prompt
    assert "存成带时间戳的笔记快照" in prompt


def test_remember_tool_tells_model_to_ask_intent():
    """工具描述是模型选工具时主要看的那段，追问要求必须也写在这里。"""
    from app.agent.agent_tools import remember_tool

    description = remember_tool.description or ""
    assert "追问" in description
    assert "我不存" in description


def test_prompt_checks_recent_notes_before_saying_no_pdf():
    """用户问「我刚上传的 PDF」时，语义检索为空不代表没保存。

    实测（2026-11-14）：解析成功 1523 字，但只插进编辑器、没落库；
    Agent 两次语义检索都空，直接回「资料库里没有 PDF」。而向量索引是后台
    异步建的 —— 刚保存的笔记在索引完成前同样搜不到，必须先看最近笔记。
    """
    prompt = load_prompt("main_prompt")
    assert "我刚上传的文件" in prompt
    assert "语义检索为空不等于没有" in prompt
    assert "find_notes_tool` 不带关键词" in prompt


# ---------- 主动记忆契约（2026-11-18 补） ----------

def test_prompt_allows_proactive_memory_without_explicit_ask():
    """用户不必说「记一下」：提示词必须给出四类自动记录触发条件。

    背景：此前全文没有 remember/recall 二字，是否记录完全取决于模型看工具描述，
    表现为「换个说法它就不记了」。
    """
    prompt = load_prompt("main_prompt")
    assert "remember_tool" in prompt
    assert "不用等用户开口" in prompt
    for kw in ("根因", "证伪", "决定和理由", "隐性陷阱"):
        assert kw in prompt


def test_prompt_requires_explicit_kind_on_memory_write():
    """kind 决定易变性、易变性决定能否进 L1 —— 漏传就按 trap（medium）处理，
    等于自动记录永远停在 L2。四个 kind 必须在提示词里点名。"""
    prompt = load_prompt("main_prompt")
    for kind in ("root_cause", "refuted_hypothesis", "decision", "trap"):
        assert kind in prompt


def test_prompt_does_not_cap_memory_writes_per_turn():
    """不限制「一轮最多记 1 条」（2026-11-20 移除）。

    两个理由，都有实测支撑：
    ① 这条写在提示词里对模型没有强制力 —— 一句话三件事的场景三次都记了 3 条；
    ② 它要求模型替用户判断「哪两条不重要」，而模型没有这个信息，
       结果是真结论被丢掉。抑制改由「先 recall 查重」承担。
    """
    prompt = load_prompt("main_prompt")
    assert "一轮最多记 1 条" not in prompt
    assert "recall_tool" in prompt          # 查重仍然保留
    assert "同一条不重复写" in prompt


def test_prompt_routes_jot_by_content_not_blanket_fragment():
    """「记一下」不能一律进碎片：坑/结论走 remember，状态/灵感走碎片。

    ⚠️ 实测（2026-11-18）：同一句「记一下」在两条会话里分别落了经验和碎片，
    根因就是原提示词把它硬绑给 save_fragment_tool。
    """
    prompt = load_prompt("main_prompt")
    assert "先看内容" in prompt
    assert "save_fragment_tool" in prompt
    assert "踩过的坑" in prompt
