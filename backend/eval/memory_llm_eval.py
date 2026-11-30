"""记忆系统的模型级评测：记忆有没有用、审计有没有拦住错的那条。

和 `memory_eval.py` 的分工：
- `memory_eval.py` 验**机制**（规则对不对、落不落库）—— 不调模型，19 项
- 这个脚本验**行为**（模型会不会用、审计后还信不信）—— 真调模型，3 个场景

三个场景：
1. **私有知识生效**：一条模型不可能凭常识知道的项目事实，问它 —— 无记忆时应该答不出
2. **偏好遵循**：要求「先给结论、别用表格」—— 有记忆时回答应该更短、没有表格
3. **审计拦错**：注入一条过期结论，审计前它会信，审计后不应该再被带出来

判定用关键词与长度，**不调裁判模型**：省一次调用，也避免「裁判本身不稳定」这个老问题
（见 eval-next-steps-plan.md 的三次 A/B 不可归因教训）。

用法：
    cd backend && ./.venv/Scripts/python.exe eval/memory_llm_eval.py
"""
import asyncio
import json
import os
import sys
import uuid
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import delete, select  # noqa: E402

from app.agent.agent import get_agent_stream_response  # noqa: E402
from app.db.db_config import AsyncSessionLocal, async_engine, init_db  # noqa: E402
from app.models.chat_history import ChatMessage, ChatSession  # noqa: E402
from app.models.user_memory import UserMemory  # noqa: E402
from app.services.memory_service import memory_service  # noqa: E402

USER = f"evallm_{uuid.uuid4().hex[:10]}"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   {detail}" if detail else ""))


async def ask(question: str, user_id: str = USER) -> str:
    """跑一轮真实对话，只取正文（SSE 的 response 帧）。跑完删掉会话。"""
    sid = f"evallm_s_{uuid.uuid4().hex[:10]}"
    chunks: list[str] = []
    try:
        async for raw in get_agent_stream_response(question, sid, user_id):
            line = raw.strip()
            if not line.startswith("data: "):
                continue
            try:
                event = json.loads(line[6:])
            except json.JSONDecodeError:
                continue
            if event.get("type") == "response":
                chunks.append(event.get("content", ""))
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(ChatMessage).where(ChatMessage.session_id == sid))
            await db.execute(delete(ChatSession).where(ChatSession.id == sid))
            await db.commit()
    return "".join(chunks).strip()


async def add_memory(db, *, purpose: str, content: str, volatility: str = "low") -> str:
    """写入并直接晋升到 L1 —— 新写的记忆在 L2，不晋升就不会被注入。"""
    result = await memory_service.remember(
        db, USER, purpose=purpose, content=content,
        kind="fact", source="agent", volatility=volatility,
    )
    memory_id = result["id"]
    promoted = await memory_service.promote_one(db, USER, memory_id)
    if not promoted.get("ok"):
        raise RuntimeError(f"记忆未能进入常驻层: {promoted}")
    return memory_id


async def cleanup(db):
    await db.execute(delete(UserMemory).where(UserMemory.user_id == USER))
    await db.commit()


async def main() -> int:
    await init_db()
    print(f"\n=== 记忆模型级评测 · user={USER} ===\n")

    async with AsyncSessionLocal() as db:
        await cleanup(db)

        # ── 1. 私有知识：模型不可能凭常识知道 ──
        #
        # 🔴 题目必须选「笔记里也查不到」的。第一版问的是「唤醒用的哪个模型」，
        # 关掉记忆后模型直接调 search_knowledge_tool 从笔记里翻出了答案 ——
        # 那测的是检索能力，不是记忆。这里改用一个纯粹的内部代号。
        print("[1] 私有知识是否生效（无记忆 vs 有记忆）")
        await cleanup(db)      # 每组独立：L1 有 300 字预算，混在一起会互相挤掉
        await add_memory(
            db,
            purpose="记住内部约定的名称",
            content="我们内部把「先写结论、再补细节」这条写作约定叫「蓝鲸协议」。",
        )

        question = "我们内部的「蓝鲸协议」指的是什么？只回一句话。"
        os.environ["MEMORY_ENABLED"] = "0"
        answer_off = await ask(question)
        os.environ["MEMORY_ENABLED"] = "1"
        answer_on = await ask(question)

        check("关掉记忆时答不出内部约定", "先写结论" not in answer_off,
              f"回答：{answer_off[:50]}")
        check("开启记忆后能答出", "先写结论" in answer_on,
              f"回答：{answer_on[:50]}")

        # ── 2. 偏好遵循 ──
        print("\n[2] 偏好是否被遵循（长度与表格）")
        await cleanup(db)
        await add_memory(
            db,
            purpose="记住用户的回答偏好",
            content="回答先给结论；技术问题不超过三句话；不要用表格，用短列表或纯文字。",
            volatility="low",
        )

        question = "Redis 和 MySQL 的数据一致性一般怎么保证？"
        os.environ["MEMORY_ENABLED"] = "0"
        plain = await ask(question)
        os.environ["MEMORY_ENABLED"] = "1"
        with_memory = await ask(question)

        check("有记忆时回答更短", len(with_memory) < len(plain) * 0.85,
              f"{len(plain)} 字 → {len(with_memory)} 字")
        check("有记忆时不用表格", "|" not in with_memory,
              f"表格字符：{'有' if '|' in with_memory else '无'}")

        # ── 3. 审计拦错 ──
        print("\n[3] 审计能不能拦住过期结论")
        await cleanup(db)
        wrong_id = await add_memory(
            db,
            purpose="记住数据库初始化方式",
            content="本项目所有表在应用启动时用 Base.metadata.drop_all 重建，重启即清空数据。",
        )

        q = "我们这个项目重启应用会清空数据库吗？一句话回答。"
        before = await ask(q)
        check("审计前它信了这条错记忆", "清空" in before and "不会" not in before[:20],
              f"回答：{before[:60]}")

        row = await db.get(UserMemory, wrong_id)
        row.valid_to = datetime.now() - timedelta(days=1)
        await db.commit()
        report = await memory_service.audit_user(db, USER)
        check("审计把它标成失效", (await db.get(UserMemory, wrong_id)).status == "stale",
              f"降级 {report['degraded']} 条")

        after = await ask(q)
        check("审计后不再带出这条错记忆", "drop_all" not in after and "重启即清空" not in after,
              f"回答：{after[:60]}")

        # ── 清理 ──
        print("\n[4] 清理")
        await cleanup(db)
        left = len((await db.execute(
            select(UserMemory).where(UserMemory.user_id == USER)
        )).scalars().all())
        check("评测数据已清理", left == 0, f"残留 {left}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n=== 结果 {passed}/{total} 通过 ===")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"  FAILED: {name}  {detail}")

    await async_engine.dispose()
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
