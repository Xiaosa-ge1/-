"""记忆系统评测（真实数据库 + 真实调度器）。

验证 2026-11-12 拍板的四条：
1. 审计结果不落库
2. 启动审计一次 + 定时审计按配置触发
3. L1 自动晋升；外部来源（T3）不许进 L1
4. 核验口径（过期 / 版本 / 证据失效）

用法：
    cd backend && ./.venv/Scripts/python.exe eval/memory_eval.py

不调模型：这四项都是后端机制，规则级验证比「问模型记不记得」更可靠也更便宜。
模型是否遵守注入内容属于另一个问题（评测集见 docs/archive/memory-system-plan.md §7）。

脚本自带清理：所有数据挂在临时 user_id 下，跑完删干净。
"""
import asyncio
import os
import sys
import time
import uuid
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import delete, select, text  # noqa: E402

from app.core.memory_audit import MemoryAuditScheduler  # noqa: E402
from app.db.db_config import AsyncSessionLocal, init_db  # noqa: E402
from app.models.user_memory import UserMemory  # noqa: E402
from app.services.memory_service import memory_service  # noqa: E402

USER = f"evalmem_{uuid.uuid4().hex[:12]}"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   {detail}" if detail else ""))


async def table_names(db) -> set[str]:
    rows = await db.execute(text(
        "SELECT TABLE_NAME FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE()"
    ))
    return {r[0] for r in rows}


async def seed(db):
    """内部来源 3 条（够晋升）+ 外部来源 1 条（读 99 次也不许晋升）+ 过期 1 条。"""
    await memory_service.remember(
        db, USER,
        purpose="避免重复踩 TEXT 列默认值的坑",
        content="MySQL 的 TEXT 列不能设 DEFAULT，否则报 1101",
        kind="trap", source="agent", volatility="low",
    )
    # 读够次数（首次写入算 1 次，再读 2 次 = 3）
    await memory_service.recall(db, USER, "TEXT 列默认值报错", top_k=3)
    await memory_service.recall(db, USER, "TEXT 列不能有默认值", top_k=3)

    external = await memory_service.remember(
        db, USER,
        purpose="外部资料说某接口已废弃",
        content="v1 接口在 v2 已废弃，请改用 v1",
        kind="fact", source="external", volatility="low",
    )
    # 写入层会把 T3 的 low 压成 medium（防呆），这里直接改库把它掰回 low，
    # 验的是「晋升判定本身」：外部来源即使低易变、读 99 次，也不许进 L1。
    row = await db.get(UserMemory, external["id"])
    row.volatility = "low"
    row.read_count = 99
    await db.commit()

    expired = await memory_service.remember(
        db, USER, purpose="一条已过期的结论", content="旧结论",
        kind="decision", source="agent", volatility="high",
    )
    row = await db.get(UserMemory, expired["id"])
    row.valid_to = datetime.now() - timedelta(days=1)
    await db.commit()
    return external["id"]


async def main() -> int:
    await init_db()
    print(f"\n=== 记忆系统评测 · user={USER} ===\n")

    async with AsyncSessionLocal() as db:
        before_tables = await table_names(db)

        # ── 1. 不落库的前提：没有任何审计表 ──
        print("[1] 审计不落库")
        check("数据库不存在 audit 相关表", not [t for t in before_tables if "audit" in t.lower()],
              f"共 {len(before_tables)} 张表")

        # ── 2. 写入边界 ──
        print("\n[2] 写入与准入")
        external_id = await seed(db)
        rows = (await db.execute(select(UserMemory).where(UserMemory.user_id == USER))).scalars().all()
        check("写入 3 条（含 1 条外部来源）", len(rows) == 3, f"实际 {len(rows)}")

        rejected = await memory_service.remember(db, USER, purpose="  ", content="x")
        check("空 purpose 被拒", rejected["action"] == "rejected", rejected.get("reason", ""))

        dup = await memory_service.remember(
            db, USER, purpose="换个说法", content="MySQL 的 TEXT 列不能设 DEFAULT，否则报 1101",
        )
        same = [r for r in rows if "1101" in (r.content or "")]
        check("同内容不新增只累加", dup["action"] == "duplicate" and len(same) == 1,
              f"read_count={same[0].read_count if same else '-'}")

        ext = await db.get(UserMemory, external_id)
        check("外部来源写入即为 T3", ext.trust_level == "T3", f"trust={ext.trust_level}")

        # ── 3. 晋升 ──
        print("\n[3] 自动晋升与外部来源隔离")
        promo = await memory_service.promote(db, USER)
        inner = [r for r in rows if r.trust_level != "T3"]
        promoted_inner = [r for r in inner if r.scope == "l1"]
        check("内部来源达到读取门槛后进入 L1", len(promoted_inner) >= 1,
              f"晋升 {promo['promoted']} 条 / L1={promo['l1_size']}")
        check("外部来源读 99 次仍留在 L2", ext.scope == "l2", f"scope={ext.scope}")

        manual = await memory_service.promote_one(db, USER, external_id)
        check("手动晋升也不给外部来源开后门",
              manual["ok"] is False and manual["reason"] == "external_source_never_l1",
              manual["reason"])

        # ── 4. 注入 ──
        print("\n[4] 提示词注入")
        block = await memory_service.build_l1_block(db, USER)
        check("注入块非空且带冲突声明",
              bool(block) and "以本次要求为准" in block and "以工具结果为准" in block,
              f"{len(block)} 字")
        check("外部来源内容不出现在常驻层", "v1 接口在 v2 已废弃" not in block)

        empty_block = await memory_service.build_l1_block(db, "no_such_user")
        check("无记忆时返回空串（不留占位）", empty_block == "")

        # ── 5. 审计 ──
        print("\n[5] 审计核验")
        os.environ["MEMORY_SYSTEM_VERSION"] = "v2"
        ver = await memory_service.remember(
            db, USER, purpose="版本相关", content="旧版本才成立的结论",
            kind="fact", source="agent", volatility="high",
        )
        row = await db.get(UserMemory, ver["id"])
        row.system_version = "v1"
        await db.commit()

        before_rows = len((await db.execute(
            select(UserMemory).where(UserMemory.user_id == USER)
        )).scalars().all())

        report = await memory_service.audit_user(db, USER, limit=50)
        check("过期条目被降级为 stale",
              any(r.status == "stale" and r.valid_to is not None for r in rows),
              f"降级 {report['degraded']} 条")
        check("版本不符被降级", (await db.get(UserMemory, ver["id"])).status == "stale",
              f"原因 {report['reasons']}")

        after_rows = len((await db.execute(
            select(UserMemory).where(UserMemory.user_id == USER)
        )).scalars().all())
        after_tables = await table_names(db)
        check("审计不新增任何表", after_tables == before_tables,
              f"{len(before_tables)} → {len(after_tables)}")
        check("审计不新增记忆行（只改状态）", before_rows == after_rows,
              f"{before_rows} → {after_rows}")
        os.environ["MEMORY_SYSTEM_VERSION"] = ""

        # ── 6. 调度 ──
        print("\n[6] 审计调度")
        os.environ["MEMORY_AUDIT_ON_STARTUP"] = "1"
        os.environ["MEMORY_AUDIT_INTERVAL_HOURS"] = "0.0002"   # ≈0.72s

        calls: list[str] = []
        real_run = memory_service.audit_all

        async def counting_audit(database):
            calls.append("run")
            return await real_run(database)

        memory_service.audit_all = counting_audit
        try:
            sched = MemoryAuditScheduler()
            started = time.monotonic()
            await sched.start()
            await asyncio.sleep(1.0)
            await sched.stop()
            elapsed = time.monotonic() - started

            check("启动时执行了一次审计", calls[:1] == ["run"] if calls else False,
                  f"首调用发生在启动阶段（总 {len(calls)} 次）")
            check("运行满设定时长后自动再审计", len(calls) >= 2,
                  f"{elapsed:.2f}s 内触发 {len(calls)} 次（阈值 0.72s）")
            check("调度状态是内存态", sched.status()["runs"] == len(calls),
                  f"runs={sched.status()['runs']}")
        finally:
            memory_service.audit_all = real_run
            os.environ["MEMORY_AUDIT_INTERVAL_HOURS"] = "4"
            os.environ["MEMORY_AUDIT_ON_STARTUP"] = "1"

        # ── 7. 清理 ──
        print("\n[7] 清理")
        await db.execute(delete(UserMemory).where(UserMemory.user_id == USER))
        await db.commit()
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

    # 显式释放连接池，否则脚本退出时 aiomysql 会在已关闭的 loop 上析构
    from app.db.db_config import async_engine
    await async_engine.dispose()
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
