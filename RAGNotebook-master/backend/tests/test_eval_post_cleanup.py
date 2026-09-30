"""
评测后置清理的测试

`create_note` 样本会**真的往 evaluser 名下写笔记**。清理逻辑一旦解析错：
- 漏删 → 语料被污染，下一轮指标不可比
- 误删 → 把语料里的笔记删了，直接毁掉评测前提

所以解析口径必须用测试锁死。
"""

from eval.post_cleanup import collect_created_note_ids, created_note_ids

CREATE_OK = """✅ 笔记创建成功！
- 标题: 消息队列选型待办
- ID: 3f2a1b4c-0000-1111-2222-333344445555
- 标签和分类正在后台生成中..."""

CREATE_FAIL = "创建笔记时出错: title 不能为空"


def _record(tool_args: list[dict], tool_outputs: dict, **extra) -> dict:
    return {"tool_args": tool_args, "tool_outputs": tool_outputs, **extra}


def test_created_note_ids_parses_id_from_success_output():
    """成功返回里有 `- ID: xxx`，要能解析出来"""
    rec = _record(
        [{"name": "create_note_tool", "args": {}, "id": "c1"}],
        {"c1": CREATE_OK},
    )
    assert created_note_ids(rec) == ["3f2a1b4c-0000-1111-2222-333344445555"]


def test_created_note_ids_ignores_failed_creation():
    """失败返回没有 ID，不该被解析出东西（否则会误删）"""
    rec = _record(
        [{"name": "create_note_tool", "args": {}, "id": "c1"}],
        {"c1": CREATE_FAIL},
    )
    assert created_note_ids(rec) == []


def test_created_note_ids_ignores_other_tools():
    """别的工具输出里出现 `- ID:` 也不该被误当成新建笔记"""
    other = "📝 笔记《X》\n- ID: not-a-created-note"
    rec = _record(
        [{"name": "get_note_stats_tool", "args": {}, "id": "c1"}],
        {"c1": other},
    )
    assert created_note_ids(rec) == []


def test_created_note_ids_handles_multiple_creations_in_one_record():
    """一条记录里 Agent 可能建了不止一篇"""
    rec = _record(
        [
            {"name": "create_note_tool", "args": {}, "id": "c1"},
            {"name": "create_note_tool", "args": {}, "id": "c2"},
        ],
        {
            "c1": CREATE_OK,
            "c2": CREATE_OK.replace("3f2a1b4c-0000-1111-2222-333344445555", "aaaa-bbbb"),
        },
    )
    assert created_note_ids(rec) == [
        "3f2a1b4c-0000-1111-2222-333344445555",
        "aaaa-bbbb",
    ]


def test_created_note_ids_empty_on_error_record():
    """执行失败的样本不解析——轨迹可能是残缺的"""
    rec = _record(
        [{"name": "create_note_tool", "args": {}, "id": "c1"}],
        {"c1": CREATE_OK},
        error="TimeoutError: 超时",
    )
    assert created_note_ids(rec) == []


def test_created_note_ids_tolerates_missing_fields():
    """缺字段不能抛异常（老报告里没有 tool_outputs）"""
    assert created_note_ids({}) == []
    assert created_note_ids({"tool_args": [{"name": "create_note_tool"}]}) == []


def test_collect_created_note_ids_dedupes_across_records():
    """两条样本建了同一篇（理论上不会，但要防重）只算一次"""
    recs = [
        _record([{"name": "create_note_tool", "args": {}, "id": "c1"}], {"c1": CREATE_OK}),
        _record([{"name": "create_note_tool", "args": {}, "id": "c2"}], {"c2": CREATE_OK}),
    ]
    assert collect_created_note_ids(recs) == ["3f2a1b4c-0000-1111-2222-333344445555"]


def test_collect_created_note_ids_empty_when_nothing_created():
    """没建笔记的轮次返回空列表 → 清理步骤直接跳过"""
    recs = [_record([{"name": "search_knowledge_tool", "args": {}, "id": "c1"}], {"c1": "无"})]
    assert collect_created_note_ids(recs) == []
