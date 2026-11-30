"""
评测后置清理：删掉 `create_note` 样本真实创建的笔记

**为什么必须清理**（`archive/eval-golden-set-rebuild-plan.md` §5 选项 4）：
工具型样本里有 3 条期望 Agent **真的创建笔记**（测沉淀闭环）。跑完一轮，
evaluser 名下会多 3 篇笔记 —— 下一轮评测的语料前提就变了（严格说不再是同一套语料），
指标也会因为多了几篇可检索内容而不可比。

**为什么不用 `eval.cleanup`**：那是**全量清账号**，会把 49 篇语料一起删掉。
这里需要的是**定点删除**——只删本轮 Agent 真的建出来的那几篇。

**怎么定位这几篇**：`create_note_tool` 成功时返回的文本里有 `- ID: {note.id}`，
从运行轨迹的 ToolMessage 里正则解析出来即可。这比「按金标里的标题去匹配」精确：
Agent 可能改写标题（"记个笔记，标题就叫「X」" → 实际落库标题未必是 X），
而 note ID 是它真正写进去的那个。

设计上做成纯函数（`created_note_ids`）+ 一个薄执行层，
便于单测锁死解析口径——这里解析错了，要么漏删（污染语料）要么误删（毁语料）。
"""

import re

from app.core.logger_handler import logger

# `create_note_tool` 成功返回：`✅ 笔记创建成功！\n- 标题: X\n- ID: yyyy...`
# 只认成功返回的 ID；失败时返回「创建笔记时出错」没有 ID，自然不会被匹配到
_NOTE_ID_PATTERN = re.compile(r"^\s*-\s*ID:\s*(\S+)\s*$", re.MULTILINE)
CREATE_TOOL_NAME = "create_note_tool"


def created_note_ids(record: dict) -> list[str]:
    """
    从一条评测记录里解析出本轮真实创建的笔记 ID

    :param record: 评测记录（含 `tool_args` 与工具输出）
    :return: note ID 列表（保序、去重）；没创建则空列表
    """
    from eval.trace import iter_tool_outputs  # 延迟导入，避免循环依赖

    if record.get("error"):
        return []

    # 只解析成功调用了 create_note_tool 的那些调用的输出
    out: list[str] = []
    for name, _output in iter_tool_outputs(record):
        if name != CREATE_TOOL_NAME:
            continue
        for match in _NOTE_ID_PATTERN.finditer(_output or ""):
            note_id = match.group(1)
            if note_id and note_id not in out:
                out.append(note_id)
    return out


def collect_created_note_ids(records: list[dict]) -> list[str]:
    """汇总整轮评测创建的笔记 ID（跨样本去重）"""
    seen: set[str] = set()
    result: list[str] = []
    for record in records:
        for note_id in created_note_ids(record):
            if note_id not in seen:
                seen.add(note_id)
                result.append(note_id)
    return result


async def purge_created_notes(records: list[dict], user_id: str) -> list[str]:
    """
    删除本轮评测创建的笔记（含其向量与关联数据）

    复用 `note_service.batch_delete_notes`——它与线上「批量删除」是同一条路径，
    所以向量库、标签、复习记录都会被一并清掉，不会留下孤儿向量。

    :param records: 评测记录列表
    :param user_id: 归属账号（评测用 EVAL_USER_ID）
    :return: 实际删除的 note ID 列表
    """
    note_ids = collect_created_note_ids(records)
    if not note_ids:
        logger.info("【清理】本轮未创建任何笔记，无需清理")
        return []

    from app.core.background_init import init_manager
    from app.db.db_config import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        deleted = await init_manager.note_service.batch_delete_notes(db, user_id, note_ids)

    logger.info(f"【清理】已删除本轮评测创建的 {deleted}/{len(note_ids)} 篇笔记")
    if deleted != len(note_ids):
        logger.warning(
            f"【清理】⚠️ 应删 {len(note_ids)} 篇、实删 {deleted} 篇，可能有残留：{note_ids}"
        )
    return note_ids
