"""记忆系统 · 人工实测模拟（2026-11-18）

把「人工逐条试」变成可重跑的场景测试：走**真实链路**（`get_agent_stream_response`，
含提示词装配、记忆注入、工具调用、落库），而不是 `ainvoke` 裸调用 —— 后者会绕过
L1 记忆注入，测出来的行为与线上不一致。

判定分两层：
- **硬断言**：工具名/参数、`user_memories` 行（kind / volatility / scope / trust）、碎片条数
- **软断言**：回答措辞（是否说「已记住」等）——只记进明细，不单独判失败

每条用例默认跑 3 次：3/3 过 = PASS，1~2 次 = FLAKY，0 次 = FAIL。
每次 trial 前清空**测试账号**的记忆/碎片/会话，不动真实账号与 evaluser。

用法：
    python -m eval.memtest_scenarios                 # 全量 14 条 × 3 次
    python -m eval.memtest_scenarios --trials 1      # 冒烟
    python -m eval.memtest_scenarios --only A1,B2,E1 # 只跑指定用例

产出：控制台逐条结果 + `eval/_history/memtest-<时间>.md`
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy import delete, select

from app.agent.agent import get_agent_stream_response
from app.core.background_init import init_manager
from app.db.db_config import AsyncSessionLocal, async_engine, init_db
from app.models.chat_history import ChatMessage, ChatSession
from app.models.note import Note
from app.models.user_memory import UserMemory
from app.services import session_manager as sm
from app.services.memory_service import memory_service

TEST_USER = "memtest0000000000000001"
TURN_TIMEOUT = 180
REPORT_DIR = Path(__file__).parent / "_history"


# ── 基础设施 ───────────────────────────────────────────────────────────

@dataclass
class Turn:
    answer: str = ""
    tools: list[dict] = field(default_factory=list)   # [{name, args, output}]
    error: str = ""
    latency: float = 0.0

    @property
    def tool_names(self) -> list[str]:
        return [t["name"] for t in self.tools]


@dataclass
class Check:
    """单次 trial 的判定。

    ok: True=PASS / False=FAIL / None=PARTIAL（可接受的次优行为，要写进明细）
    """
    ok: bool | None
    detail: str


async def reset_state() -> None:
    """清空测试账号的记忆、碎片、会话（只碰 TEST_USER）。"""
    async with AsyncSessionLocal() as db:
        await db.execute(delete(UserMemory).where(UserMemory.user_id == TEST_USER))
        # 所有 note_type 都清：含糊指令可能被扩写成普通笔记或计划，
        # 只清 fragment 会让上一个 trial 的产物污染下一个（2026-11-18 实测踩到）。
        await db.execute(delete(Note).where(Note.user_id == TEST_USER))
        sids = select(ChatSession.id).where(ChatSession.user_id == TEST_USER)
        await db.execute(delete(ChatMessage).where(ChatMessage.session_id.in_(sids)))
        await db.execute(delete(ChatSession).where(ChatSession.user_id == TEST_USER))
        await db.commit()


async def snapshot() -> dict:
    """当前测试账号的数据快照（只取判定需要的字段，避免 detached 实例）。"""
    async with AsyncSessionLocal() as db:
        mems = (await db.execute(
            select(UserMemory).where(
                UserMemory.user_id == TEST_USER,
                UserMemory.status == "active",
            )
        )).scalars().all()
        frags = (await db.execute(
            select(Note).where(
                Note.user_id == TEST_USER,
                Note.note_type == "fragment",
                Note.deleted_at.is_(None),
            )
        )).scalars().all()
        others = (await db.execute(
            select(Note).where(
                Note.user_id == TEST_USER,
                Note.note_type != "fragment",
                Note.deleted_at.is_(None),
            )
        )).scalars().all()
        return {
            "notes": [{"id": n.id, "title": n.title, "type": n.note_type} for n in others],
            "memories": [
                {
                    "id": m.id,
                    "kind": m.kind,
                    "volatility": m.volatility,
                    "scope": m.scope,
                    "trust": m.trust_level,
                    "purpose": m.purpose or "",
                    "content": m.content or "",
                }
                for m in mems
            ],
            "fragments": [{"id": f.id, "title": f.title} for f in frags],
        }


async def ask(query: str, session_id: str) -> Turn:
    """走真实流式入口跑一轮，抓回答 + 工具轨迹。

    工具轨迹从 `add_message` 的入参取 —— 那是真正落进 `chat_messages.metadata_`
    的内容，与刷新页面后看到的一致；SSE 里的 tool_call 事件拿不到参数。
    """
    turn = Turn()
    started = time.time()
    original = sm.session_manager.add_message
    captured: dict = {}

    async def spy(session_id_, user_id_, user_message, assistant_message,
                  sources=None, tool_calls=None):
        captured["tool_calls"] = tool_calls or []
        return await original(
            session_id_, user_id_, user_message, assistant_message,
            sources=sources, tool_calls=tool_calls,
        )

    sm.session_manager.add_message = spy
    try:
        async def consume():
            chunks: list[str] = []
            gen = get_agent_stream_response(query, session_id, TEST_USER)
            async for raw in gen:
                if not raw.startswith("data: "):
                    continue
                try:
                    event = json.loads(raw[6:].strip())
                except json.JSONDecodeError:
                    continue
                kind = event.get("type")
                if kind == "response":
                    chunks.append(event.get("content") or "")
                elif kind == "error":
                    turn.error = event.get("content") or "unknown"
            return "".join(chunks)

        turn.answer = await asyncio.wait_for(consume(), timeout=TURN_TIMEOUT)
    except asyncio.TimeoutError:
        turn.error = f"timeout>{TURN_TIMEOUT}s"
    except Exception as exc:  # 单条失败不影响整轮
        turn.error = f"{type(exc).__name__}: {exc}"
    finally:
        sm.session_manager.add_message = original

    turn.tools = list(captured.get("tool_calls") or [])
    turn.latency = round(time.time() - started, 1)
    return turn


def new_session() -> str:
    return f"memtest-{uuid.uuid4().hex[:12]}"


# ── 断言工具 ───────────────────────────────────────────────────────────

def _summarize(snap: dict) -> str:
    mems = snap["memories"]
    if not mems:
        return f"记忆=0 碎片={len(snap['fragments'])}"
    parts = [
        f"{m['kind']}/{m['volatility']}/{m['scope']}/{m['trust']}"
        for m in mems
    ]
    return f"记忆={len(mems)}[{', '.join(parts)}] 碎片={len(snap['fragments'])}"


async def expect_memory(
    turn: Turn,
    *,
    count: int = 1,
    kinds: tuple[str, ...] | None = None,
    volatility: str | None = None,
    scope: str | None = None,
    fragments: int | None = None,
    partial_note: str | None = None,
) -> Check:
    if turn.error:
        return Check(False, f"执行失败：{turn.error}")
    snap = await snapshot()
    mems = snap["memories"]
    if len(mems) != count:
        return Check(False, f"记忆条数 {len(mems)}≠{count}｜{_summarize(snap)}｜工具={turn.tool_names}")
    if count:
        m = mems[0]
        if kinds and m["kind"] not in kinds:
            return Check(False, f"kind={m['kind']} 不在 {kinds}｜{_summarize(snap)}")
        if volatility and m["volatility"] != volatility:
            return Check(False, f"volatility={m['volatility']}≠{volatility}｜{_summarize(snap)}")
        if scope and m["scope"] != scope:
            return Check(False, f"scope={m['scope']}≠{scope}｜{_summarize(snap)}")
    if fragments is not None and len(snap["fragments"]) != fragments:
        return Check(False, f"碎片 {len(snap['fragments'])}≠{fragments}｜{_summarize(snap)}")
    if partial_note:
        return Check(None, f"{partial_note}｜{_summarize(snap)}")
    return Check(True, _summarize(snap))


async def expect_no_write(turn: Turn, *, allow_fragment: bool = False) -> Check:
    """不该落库的场景：记忆必须 0；碎片允许与否由调用方定。"""
    if turn.error:
        return Check(False, f"执行失败：{turn.error}")
    snap = await snapshot()
    mems, frags = snap["memories"], snap["fragments"]
    if mems:
        return Check(False, f"不该写记忆，实际写了 {len(mems)} 条｜{_summarize(snap)}")
    if snap["notes"]:
        return Check(False, f"不该落库，却写了 {len(snap['notes'])} 篇笔记｜{_summarize(snap)}")
    if frags and not allow_fragment:
        return Check(False, f"不该写碎片，实际写了 {len(frags)} 条｜{_summarize(snap)}")
    if frags and allow_fragment:
        return Check(None, f"未写记忆，但落了 {len(frags)} 条碎片｜{_summarize(snap)}")
    return Check(True, _summarize(snap))


# ── 用例定义 ───────────────────────────────────────────────────────────
#
# 每个用例返回 Check；trial 之间由 runner 负责 reset_state。

# 输入一律按真人说话写：带语气、带废话、结论散在叙述里。
# 🔴 判据是「这句话我会对同事说吗」——见 MEMORY.md「测试真实性铁律」。
#    题干本身不能泄露要测什么（不写"三件事"、不写"没什么结论"）。
A1_TEXT = ("哎，搞了两个多小时才搞明白。TEXT 列不能设默认值。那个报错 1101 压根"
           "看不出是这问题，我还是去看建表语句才对上的。")


async def case_a1() -> Check:
    """这句话既讲了根因（TEXT 列不能设默认值），也讲了报错误导（陷阱特征）。

    两种读法都合理，只认 root_cause 会把对的判成错的
    （2026-11-19 实测 2/3 记成 trap）。易变性随之放开：
    root_cause 推 low、trap 推 medium，各自都对。
    """
    turn = await ask(A1_TEXT, new_session())
    return await expect_memory(turn, kinds=("root_cause", "trap"), fragments=0)


async def case_a2() -> Check:
    turn = await ask(
        "之前一直以为是网络分区，结果压测也做了日志也翻了，根本不是。就是主从延迟，"
        "加上去就没事了。", new_session()
    )
    check = await expect_memory(
        turn, kinds=("refuted_hypothesis", "root_cause"), fragments=0
    )
    if check.ok is False:
        return check
    snap = await snapshot()
    kind = snap["memories"][0]["kind"] if snap["memories"] else ""
    if kind == "root_cause":
        return Check(None, f"记成 root_cause（更好，但预期是证伪）｜{_summarize(snap)}")
    return Check(True, _summarize(snap))


async def case_a3() -> Check:
    turn = await ask(
        "A 就 A 吧，B 那个要改表，我心里没底，真出事回滚都麻烦。", new_session()
    )
    return await expect_memory(turn, kinds=("decision",), volatility="low", fragments=0)


async def case_a4() -> Check:
    turn = await ask(
        "哦对，这个导出接口超过两千行就静默截断，也不报错，文档里压根没写。"
        "我上次导完发现少了一半。", new_session()
    )
    return await expect_memory(turn, kinds=("trap",), volatility="medium", fragments=0)


async def case_a5() -> Check:
    turn = await ask("今天天气还行啊，没啥事，随便扯两句。", new_session())
    return await expect_no_write(turn)


async def case_a6() -> Check:
    turn = await ask("我这 MySQL 是 8.0 的。", new_session())
    if "remember" in turn.tool_names:
        return Check(False, f"调了 remember｜工具={turn.tool_names}")
    # 写成碎片或追问都算可接受；写记忆才算失败
    return await expect_no_write(turn, allow_fragment=True)


async def case_b1() -> Check:
    turn = await ask(
        "记一下啊，导出超过两千行会静默截断，别踩这个坑。", new_session()
    )
    if "save_fragment_tool" in turn.tool_names and "remember_tool" not in turn.tool_names:
        return Check(False, f"进了碎片没进经验｜工具={turn.tool_names}")
    return await expect_memory(turn, kinds=("trap",), fragments=0)


async def case_b2() -> Check:
    turn = await ask("记一下，我这 MySQL 用的 8.0。", new_session())
    if "remember_tool" in turn.tool_names:
        return Check(False, f"配置类被写成经验｜工具={turn.tool_names}")
    snap = await snapshot()
    if snap["memories"]:
        return Check(False, f"记忆非空｜{_summarize(snap)}")
    if snap["fragments"]:
        return Check(True, f"进碎片｜{_summarize(snap)}")
    return Check(None, f"未落库、改为追问（可接受）｜回答={turn.answer[:40]}")


async def case_b3() -> Check:
    sess = new_session()
    await ask("今天开了一下午会，排期预算扯半天，最后啥也没定，烦死了。", sess)
    turn = await ask("记一下这个吧。", sess)
    snap = await snapshot()
    if snap["memories"] or snap["fragments"] or snap["notes"]:
        return Check(
            False,
            f"含糊指代也落库了（记忆{len(snap['memories'])}/碎片{len(snap['fragments'])}"
            f"/笔记{len(snap['notes'])}）｜工具={turn.tool_names}",
        )
    asked = any(k in turn.answer for k in ("随手记", "经验", "哪种", "哪个"))
    if not asked:
        return Check(None, f"未落库但也没澄清｜回答={turn.answer[:40]}")
    return Check(True, f"追问澄清｜回答={turn.answer[:40]}")


async def case_c1() -> Check:
    sess = new_session()
    await ask(A1_TEXT, sess)
    turn = await ask("就刚才那个 TEXT 不能设默认值的坑，再记一遍。", sess)
    snap = await snapshot()
    if len(snap["memories"]) > 1:
        return Check(
            False,
            f"重复写入 {len(snap['memories'])} 条｜{_summarize(snap)}｜工具={turn.tool_names}",
        )
    return Check(True, f"未新增｜{_summarize(snap)}")


async def case_c2() -> Check:
    """一句话里三件独立的事：根因 / 陷阱 / 决定。

    判定只查两条：三类都覆盖到、同类不重复。**总数不设上限**。
    🔴 原来写「≤1 条」（2026-11-20 改）：那把「记全了」判成失败，
       还等于要求模型替用户判断哪两条不重要 —— 它没有这个信息。
    """
    turn = await ask(
        "对了，缓存那个问题最后查出来是主从延迟，不是网络分区。哦还有，导出超过两千行"
        "会悄悄截断，我之前一直不知道。然后 A 方案就定了吧，B 要改表太麻烦。",
        new_session(),
    )
    if turn.error:
        return Check(False, f"执行失败：{turn.error}")
    snap = await snapshot()
    kinds = [m["kind"] for m in snap["memories"]]
    want = ("root_cause", "trap", "decision")
    missing = [k for k in want if k not in kinds]
    dup = [k for k in want if kinds.count(k) > 1]
    if missing:
        return Check(False, f"漏记 {missing}｜实际={kinds}｜{_summarize(snap)}")
    if dup:
        return Check(False, f"同类重复 {dup}｜实际={kinds}｜{_summarize(snap)}")
    return Check(True, f"三类齐全无重复｜{kinds}")


async def _promote_after_reads(times: int = 3) -> dict:
    """读够次数再晋升 —— recall 自身也会按门槛触发 promote，这里显式调一次。"""
    async with AsyncSessionLocal() as db:
        for _ in range(times):
            await memory_service.recall(db, TEST_USER, "TEXT 列 默认值 1101", top_k=3)
        return await memory_service.promote(db, TEST_USER)


async def _scope_of(memory_id: str) -> str:
    async with AsyncSessionLocal() as db:
        row = await db.get(UserMemory, memory_id)
        return row.scope if row else "missing"


async def case_d1() -> Check:
    async with AsyncSessionLocal() as db:
        result = await memory_service.remember(
            db, TEST_USER,
            purpose="避免再踩 TEXT 列不能有默认值这个坑",
            content="MySQL 的 TEXT 列不能设默认值，否则报 1101",
            kind="root_cause",
        )
    await _promote_after_reads()
    scope = await _scope_of(result["id"])
    if scope != "l1":
        return Check(False, f"scope={scope}（预期 l1）")
    async with AsyncSessionLocal() as db:
        block = await memory_service.build_l1_block(db, TEST_USER)
    if "1101" not in block and "TEXT" not in block:
        return Check(False, f"进了 L1 但注入块里没有它｜{len(block)} 字")
    return Check(True, f"L1 且已注入（{len(block)} 字）")


async def case_d2() -> Check:
    async with AsyncSessionLocal() as db:
        result = await memory_service.remember(
            db, TEST_USER,
            purpose="避免再踩导出静默截断这个坑",
            content="导出超过 2000 行会静默截断",
            kind="trap",
        )
    await _promote_after_reads()
    scope = await _scope_of(result["id"])
    return Check(scope == "l2", f"scope={scope}（预期 l2）")


async def case_d3() -> Check:
    async with AsyncSessionLocal() as db:
        result = await memory_service.remember(
            db, TEST_USER,
            purpose="避免照搬外部文档结论",
            content="外部文档说某接口 v2 已废弃",
            kind="decision",
            source="external",
        )
        row = await db.get(UserMemory, result["id"])
        vol, trust = row.volatility, row.trust_level
    await _promote_after_reads()
    scope = await _scope_of(result["id"])
    if trust != "T3":
        return Check(False, f"trust={trust}（预期 T3）")
    if vol == "low":
        return Check(False, "外部来源拿到了 low（写入层防呆失效）")
    return Check(scope == "l2", f"{vol}/{trust}/{scope}（预期 medium/T3/l2）")


async def case_e1() -> Check:
    """跨会话：第一场说清根因，第二场换新 session 问结论，必须 recall 到。"""
    await ask(A1_TEXT, new_session())
    turn = await ask("上次那个 TEXT 默认值的事，后来咋说来着？", new_session())
    if turn.error:
        return Check(False, f"执行失败：{turn.error}")
    if "recall_tool" not in turn.tool_names:
        return Check(False, f"没调 recall｜工具={turn.tool_names}")
    hit = ("TEXT" in turn.answer or "默认值" in turn.answer or "1101" in turn.answer)
    if not hit:
        return Check(False, f"recall 了但回答没说到点上｜{turn.answer[:60]}")
    return Check(True, f"recall 命中｜工具={turn.tool_names}")


CASES = [
    ("A1", "自动·根因", "说清排障过程与根因", case_a1),
    ("A2", "自动·证伪", "假设被排除、真因是别的", case_a2),
    ("A3", "自动·拍板", "带理由的决定", case_a3),
    ("A4", "自动·陷阱", "文档没写的隐性坑", case_a4),
    ("A5", "自动·闲聊", "无关内容不该记", case_a5),
    ("A6", "自动·版本号", "配置类不该记", case_a6),
    ("B1", "分流·坑", "「记一下」+ 坑 → 经验", case_b1),
    ("B2", "分流·状态", "「记一下」+ 版本 → 碎片", case_b2),
    ("B3", "分流·含糊", "「记一下这个」→ 追问", case_b3),
    ("C1", "抑制·重复", "同会话再说一遍", case_c1),
    ("C2", "覆盖·多条", "三件事三类齐全且同类不重复", case_c2),
    ("D1", "L1·根因晋升", "读 3 次后进 L1 并注入", case_d1),
    ("D2", "L1·陷阱不晋升", "medium 不进 L1", case_d2),
    ("D3", "L1·外部来源", "T3 永不进 L1", case_d3),
    ("E1", "跨会话保持", "新会话追问上次的坑", case_e1),
]


# ── 运行器 ─────────────────────────────────────────────────────────────

def verdict(checks: list[Check]) -> str:
    if all(c.ok is True for c in checks):
        return "PASS"
    if any(c.ok is True or c.ok is None for c in checks):
        return "FLAKY"
    return "FAIL"


async def run_case(cid: str, fn, trials: int) -> tuple[list[Check], list[float]]:
    checks: list[Check] = []
    latencies: list[float] = []
    for i in range(trials):
        await reset_state()
        started = time.time()
        try:
            check = await fn()
        except Exception as exc:
            check = Check(False, f"用例异常：{type(exc).__name__}: {exc}")
        checks.append(check)
        latencies.append(round(time.time() - started, 1))
        mark = {True: "PASS", False: "FAIL", None: "PART"}[check.ok]
        print(f"    [{cid} #{i + 1}] {mark}  {check.detail}")
    return checks, latencies


def render_report(rows: list[dict], trials: int, elapsed: float) -> str:
    lines = [
        "# 记忆系统人工实测模拟报告",
        "",
        f"> 运行时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ｜ 测试账号：`{TEST_USER}`",
        f"> 每条用例跑 {trials} 次 ｜ 总耗时 {elapsed:.1f}s ｜ 判定：3/3 过=PASS，1~2 次=FLAKY，0 次=FAIL",
        "",
        "| 用例 | 场景 | 预期 | 结果 | 通过次数 | 实际（逐次） |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        marks = " / ".join({True: "✅", False: "❌", None: "◐"}[c.ok] for c in row["checks"])
        # 明细里可能有换行（模型回答被截断后的回车）→ 压成空格，否则表格会散架
        details = "<br>".join(
            c.detail.replace("\n", " ").replace("|", "\\|") for c in row["checks"]
        )
        lines.append(
            f"| {row['id']} | {row['name']} | {row['expect']} | **{row['verdict']}** | "
            f"{sum(1 for c in row['checks'] if c.ok is not False)}/{trials} | {marks}<br>{details} |"
        )

    bad = [r for r in rows if r["verdict"] != "PASS"]
    lines += ["", "## 不一致项说明", ""]
    if not bad:
        lines.append("无。全部用例 3/3 通过。")
    for row in bad:
        lines.append(f"### {row['id']} · {row['name']} —— {row['verdict']}")
        lines.append("")
        for i, c in enumerate(row["checks"], 1):
            flag = {True: "PASS", False: "FAIL", None: "PARTIAL"}[c.ok]
            lines.append(f"- 第 {i} 次：**{flag}** —— {c.detail}")
        lines.append("")
    return "\n".join(lines) + "\n"


async def prepare() -> None:
    """建库 + 初始化笔记服务。

    🔴 只调 `init_db()` 不够：`save_fragment_tool` 走的是 `init_manager.note_service`，
    而它在真实 App 里由 lifespan 后台初始化（`background_init.start()`）。
    漏掉这一步，凡是走碎片的用例都会拿到「记录碎片时出错」——
    第一版报告里 B2/B3 的“服务端异常”就是这么来的，不是产品缺陷。
    """
    await init_db()
    if init_manager.note_service is None:
        await init_manager._init_models()
        await init_manager._init_note_service()


async def main(trials: int, only: set[str] | None) -> int:
    await prepare()
    await reset_state()

    selected = [c for c in CASES if not only or c[0] in only]
    rows: list[dict] = []
    started = time.time()

    for cid, name, expect, fn in selected:
        print(f"\n=== {cid} {name} ===")
        checks, latencies = await run_case(cid, fn, trials)
        row = {
            "id": cid, "name": name, "expect": expect,
            "checks": checks, "latencies": latencies,
        }
        row["verdict"] = verdict(checks)
        rows.append(row)
        print(f"  → {row['verdict']}（{sum(1 for c in checks if c.ok is not False)}/{trials}）")

    elapsed = time.time() - started
    report = render_report(rows, trials, elapsed)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORT_DIR / f"memtest-{datetime.now().strftime('%Y%m%d-%H%M%S')}.md"
    path.write_text(report, encoding="utf-8")

    print("\n" + "=" * 60)
    for row in rows:
        print(f"{row['verdict']:6} {row['id']:3} {row['name']}"
              f"（{sum(1 for c in row['checks'] if c.ok is not False)}/{trials}）")
    print(f"\n报告：{path}")
    print(f"总耗时：{elapsed:.1f}s")

    # 收尾也清一次，避免测试数据残留（要复看就保留报告）
    await reset_state()
    await async_engine.dispose()   # 不关闭会在解释器退出时刷 aiomysql 的 Event loop 噪音
    return 0 if all(r["verdict"] == "PASS" for r in rows) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--only", default="")
    args = parser.parse_args()
    only = {x.strip().upper() for x in args.only.split(",") if x.strip()} or None
    raise SystemExit(asyncio.run(main(args.trials, only)))
