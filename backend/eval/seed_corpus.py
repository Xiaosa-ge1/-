"""
把评测语料灌入向量库与数据库

两条链路都走**项目自己的写入路径**，不手工拼 SQL / 手搓 Chroma 调用：
- 笔记：note_service.create_note（与线上完全一致，含内容清洗与向量写入）
- 知识库：切分器 + vectors_store.add_documents（复现上传链路，含相同 metadata）

使用独立用户 EVAL_USER_ID，与真实用户数据完全隔离（检索按 user_id 过滤），
因此不需要删除任何既有数据也能保证评测不受污染。

检索严格按 user_id 过滤（多租户隔离），所以**语料挂谁名下，就只有那个账号
能看到/检索到**。默认灌到 EVAL_USER_ID 是为了评测不污染真实数据；
若想在界面上亲手体验这批语料，需显式指定一个真实账号：

    python -m eval.seed_corpus --user-id <真实用户 uuid>

用法：
    python -m eval.seed_corpus                      # 评测用（隔离账号）
    python -m eval.seed_corpus --user-id <uuid>     # 体验用（灌到指定账号）
    python -m eval.seed_corpus --list-users         # 列出可选账号
"""

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.documents import Document

from app.core.logger_handler import logger
from app.schemas.models import NoteCreate
from eval.bootstrap import ensure_initialized
from eval.corpus_spec import EVAL_USER_ID

load_dotenv()

CORPUS_PATH = Path(__file__).parent / "corpus.json"
INDEX_PATH = Path(__file__).parent / "corpus_index.json"

# 需要预插回顾记录的笔记（按标题**前缀**匹配）。
#
# 为什么需要：`review_service.mark_reviewed` 查不到 ReviewRecord 就返回
# 「回顾记录不存在」（`review_service.py:82-83`），而 seed 默认不插任何记录
# → 语料 `review_records = 0` → 「标记今日回顾」这个工具场景**本就不存在**，
# 工具型样本 q_064 / q_065 必然失败（工具调用正确但系统必返失败）。
#
# 为什么用前缀匹配而非精确标题：样本 query 里说「《家庭收纳与断舍离实践》」，
# 而语料实际标题是「家庭收纳与断舍离实践：从满到空的三个月」——精确匹配会漏。
REVIEW_SEED_TITLE_PREFIXES = (
    "读《非暴力沟通》",
    "家庭收纳与断舍离实践",
)


async def wait_vector_index_done(timeout: float = 1800.0, idle_rounds: int = 3) -> bool:
    """等所有后台向量化任务落地。

    🔴 为什么必须有（2026-11-28 实测）：`create_note` 的向量写入是 `_spawn` 的
    后台任务，本函数之前它只 `await db.commit()` 就返回。灌完 49 篇脚本即退出，
    进程一结束没跑完的任务全部丢失 —— 实测 **MySQL 49 篇全在、向量只有 14 块**
    （应为约 289 块），知识库更是 0 块。

    这种「一半语料只有原文没有索引」的状态跑出来的基线，召回率是假的：
    未命中的样本里会混进「根本没进向量库」的文档，看起来像检索差。

    :param timeout: 最长等待秒数
    :param idle_rounds: 连续多少轮「全空」才判定完成 —— 任务之间有排队间隙，
        单次为空不代表后面没有新任务
    :return: True 表示已排空；False 表示超时（调用方应视为失败）
    """
    from app.services import note_service as ns

    started = time.monotonic()
    quiet = 0
    last_report = 0.0
    while time.monotonic() - started < timeout:
        pending = len(ns._BACKGROUND_TASKS)
        indexing = len(ns._INDEXING_NOTES)
        if pending == 0 and indexing == 0:
            quiet += 1
            if quiet >= idle_rounds:
                return True
        else:
            quiet = 0
            now = time.monotonic()
            # 只有真卡住才报进度：单篇正常 3~5 秒，逐篇调用时不该反复刷屏
            if now - started > 15 and now - last_report > 15:
                last_report = now
                print(f"   索引中：{indexing} 篇待完成 / {pending} 个后台任务"
                      f"（已等 {now - started:.0f}s）", flush=True)
        await asyncio.sleep(0.5)
    return False


async def seed_notes(corpus: dict, user_id: str) -> list[dict]:
    """
    灌入笔记（逐篇走 create_note，保证 metadata 与线上一致）

    🔴 **串行灌、逐篇等索引**（2026-11-28 实测）：`create_note` 的向量化是后台任务，
    一次性灌 49 篇会让 49 个任务同时打 embedding 接口。语义合并要逐块算相似度，
    一篇 2000 字就是十几个请求 —— 49 篇同时发等于几百个请求挤在几秒内，
    阿里云直接返回 `Requests rate limit exceeded`，实测 **245 个请求里大部分 429，
    最终只写入 51 块**（应为约 289 块），而脚本 exit 0、没有任何报错上抛。

    串行的代价是慢（49 篇约 3~5 分钟），收益是每一篇的失败都能被 `wait_vector_index_done`
    和后面的按篇自检抓住 —— 评测基线宁可慢，不能跑在缺索引的语料上。

    :param corpus: 语料
    :param user_id: 归属用户
    :return: [{"note_id", "title", "category", "length"}, ...] 供 golden set 标注 ground truth
    """
    from app.core.background_init import init_manager
    from app.db.db_config import AsyncSessionLocal

    seeded: list[dict] = []
    total = len(corpus["notes"])
    async with AsyncSessionLocal() as db:
        for index, doc in enumerate(corpus["notes"], start=1):
            payload = NoteCreate(
                title=doc["title"],
                content=doc["content"],
                # 显式给 category：避免触发后台自动打标签任务（评测不需要）
                category=doc.get("category") or "study",
            )
            note = await init_manager.note_service.create_note(db, user_id, payload)
            seeded.append({
                "note_id": note.id,
                "title": doc["title"],
                "category": payload.category,
                "length": len(doc["content"]),
            })
            logger.info(f"【灌库】笔记已写入: {doc['title']}")
            if not await wait_vector_index_done():
                raise RuntimeError(
                    f"【灌库】第 {index}/{total} 篇「{doc['title'][:20]}」向量化超时"
                )
            if index % 10 == 0 or index == total:
                print(f"   已灌 {index}/{total} 篇（含向量）", flush=True)
    return seeded


async def seed_knowledge_base(corpus: dict, user_id: str) -> list[dict]:
    """
    灌入知识库文档（复现上传链路的切分与 metadata）

    与线上一致：切片后分配 chunk_id 并以之为文档 ID 写入。
    （2026-09-25 起线上也这么做；此前两边都不写，导致二级检索取全文 100% 失效。）

    :param corpus: 语料
    :param user_id: 归属用户
    :return: [{"title", "chunk_count", "source"}, ...]
    """
    from app.rag.source_formatter import assign_chunk_ids
    from app.rag.vector_store import VectorStoreService

    vector_store = VectorStoreService()
    seeded: list[dict] = []

    for doc in corpus["kb_docs"]:
        filename = f"{doc['title']}.md"
        source = f"eval/{filename}"
        md5_hex = hashlib.md5(doc["content"].encode("utf-8")).hexdigest()

        # 与上传链路一致：先落成 Document，再由切分器切块
        documents = [Document(page_content=doc["content"], metadata={"source": source})]
        chunks = await vector_store.document_processor.spliter.split_documents(documents)

        for chunk in chunks:
            chunk.metadata["user_id"] = user_id
            chunk.metadata["original_filename"] = filename
            chunk.metadata["md5"] = md5_hex

        # 与上传链路一致：分配 chunk_id 并作为文档 ID 写入，否则二级检索无据可取。
        # 🔴 chunk_id 必须混入 user_id：`rag_collection` 里所有用户混在同一个 collection、
        # 按 ID upsert，若 ID 只由「内容 md5 + 序号」派生，同一份语料灌给两个账号会
        # 推导出**完全相同**的 ID ⇒ 后灌的覆盖先灌的
        # （实测：evaluser 的 20 块知识库被 admin 覆盖为 0，评测的双源检索会失效）。
        # 混哈希已内建于 `derive_chunk_id`，此处只需传原始内容 md5 + user_id；
        # ⚠️ **不要**在此处预先混哈希，否则会二次哈希、与线上链路不一致。
        # 同用户重复上传仍得同一批 ID（去重语义不变）。
        chunk_ids = assign_chunk_ids(chunks, md5_hex, user_id)
        await asyncio.to_thread(vector_store.vectors_store.add_documents, chunks, ids=chunk_ids)
        seeded.append({"title": doc["title"], "source": source, "chunk_count": len(chunks)})
        logger.info(f"【灌库】知识库文档已写入: {filename}（{len(chunks)} 块）")

    return seeded


def match_review_targets(notes: list[dict]) -> list[tuple[str, str]]:
    """
    按标题前缀把「要预插回顾记录的笔记」匹配到具体 note_id

    纯函数、不碰数据库，便于单测。找不到的跳过（不抛错，避免阻塞整轮灌库）。

    :param notes: seed_notes 的产物（含 title / note_id）
    :return: [(前缀, note_id), ...]
    """
    targets: list[tuple[str, str]] = []
    for prefix in REVIEW_SEED_TITLE_PREFIXES:
        matched = [n for n in notes if (n.get("title") or "").startswith(prefix)]
        if not matched:
            logger.warning(f"【灌库】未找到标题以「{prefix}」开头的笔记，跳过回顾记录预插")
            continue
        if len(matched) > 1:
            logger.warning(f"【灌库】标题前缀「{prefix}」命中 {len(matched)} 篇，取第一篇")
        targets.append((prefix, matched[0]["note_id"]))
    return targets


async def seed_review_records(notes: list[dict], user_id: str) -> list[dict]:
    """
    为指定笔记预插回顾记录，让「标记今日回顾」场景成立

    `next_review_at` 设为**过去时间**：只有 `next_review_at <= now` 才会进
    「今日待回顾」列表（见 `review_service.get_today_reviews`）。

    走 ORM 而非手拼 SQL：与项目写入路径一致，字段默认值与线上相同。
    （2026-09-29 方案项 2，见 docs/decision-tracking/eval-next-steps-plan.md）

    :param notes: seed_notes 的产物（含 title / note_id）
    :param user_id: 归属用户
    :return: [{"title", "note_id"}, ...] 实际插入的记录
    """
    import uuid

    from app.db.db_config import AsyncSessionLocal
    from app.models.review_record import ReviewRecord

    past = datetime.now() - timedelta(days=1)
    seeded: list[dict] = []
    async with AsyncSessionLocal() as db:
        for title, note_id in match_review_targets(notes):
            db.add(ReviewRecord(
                id=str(uuid.uuid4()),
                note_id=note_id,
                user_id=user_id,
                review_count=0,
                interval_days=1,
                last_reviewed_at=None,
                next_review_at=past,
            ))
            seeded.append({"title": title, "note_id": note_id})
            logger.info(f"【灌库】回顾记录已写入: {title}")
        await db.commit()

    return seeded


# ---------------------------------------------------------------- 计划语料
#
# 为什么单独灌：计划与笔记同表（`note_type='plan'`），但 `corpus.json` 只有
# 笔记与知识库文档。没有计划数据时，`update_plan` / `delete_plan` 类样本必然
# 失败 —— 查不到可改的对象，测出来的是「工具用对了但对象不存在」，看不出能力。
#
# 三条覆盖三种形态：今天未完成（可改时长）、明天未完成（可删）、
# 明天已完成（测「别把已完成的当成待办」）。
#
# ⚠️ 走 ORM 直插而不是 create_note：计划**不进向量库**（约定是「与笔记同表，
# 但只在计划页/工具里出现，不进笔记列表与检索」），走 service 会被后台任务
# 向量化，污染语义检索结果。
PLAN_SEEDS = [
    {"title": "读书一小时", "offset_days": 0, "duration": 60, "done": False},
    {"title": "跑步五公里", "offset_days": 1, "done": False},
    {"title": "需求评审会", "offset_days": 1, "start": "10:00", "done": True},
]


async def seed_plans(user_id: str) -> list[dict]:
    """
    灌入计划（幂等：同用户同标题已存在则跳过）

    :param user_id: 归属用户
    :return: [{"plan_id", "title", "plan_date", "done"}, ...]
    """
    import uuid
    from datetime import date, time, timedelta

    from sqlalchemy import select

    from app.db.db_config import AsyncSessionLocal
    from app.models.note import Note

    seeded: list[dict] = []
    today = date.today()
    async with AsyncSessionLocal() as db:
        for spec in PLAN_SEEDS:
            plan_date = today + timedelta(days=spec["offset_days"])
            exists = await db.execute(
                select(Note.id).where(
                    Note.user_id == user_id,
                    Note.title == spec["title"],
                    Note.note_type == "plan",
                )
            )
            if exists.scalar_one_or_none():
                logger.info(f"【灌库】计划已存在，跳过: {spec['title']}")
                seeded.append({"title": spec["title"], "plan_date": str(plan_date), "action": "skipped"})
                continue
            note = Note(
                id=str(uuid.uuid4()),
                user_id=user_id,
                title=spec["title"],
                content="",
                category=None,
                note_type="plan",
                plan_date=plan_date,
                plan_done=spec.get("done", False),
                plan_start=time.fromisoformat(spec["start"]) if spec.get("start") else None,
                plan_duration=spec.get("duration"),
                plan_priority="urgent" if spec.get("urgent") else "normal",
            )
            db.add(note)
            await db.commit()
            seeded.append({
                "plan_id": note.id, "title": note.title,
                "plan_date": str(plan_date), "done": note.plan_done,
            })
            logger.info(f"【灌库】计划已写入: {spec['title']}（{plan_date}）")
    return seeded


# ---------------------------------------------------------------- 记忆语料
#
# forget_tool 必须先有 memory_id 才能忘，没有数据时这条工具永远测不到。
# 只灌一条 —— 记忆的边界是「付出过试错成本才得到的知识」，
# 批量灌会把这个边界演示歪。
MEMORY_SEEDS = [
    {
        "purpose": "写周报时保持固定结构，避免每次重想格式",
        "content": "周报固定三段：本周结论、关键进展、下周计划。结论放最前，别按时间流水写。",
        "kind": "decision",
    },
]


async def seed_memories(user_id: str) -> list[dict]:
    """灌入记忆（幂等：同用户同 purpose 已存在则跳过）"""
    import uuid

    from sqlalchemy import select

    from app.db.db_config import AsyncSessionLocal
    from app.models.user_memory import UserMemory

    seeded: list[dict] = []
    async with AsyncSessionLocal() as db:
        for spec in MEMORY_SEEDS:
            exists = await db.execute(
                select(UserMemory.id).where(
                    UserMemory.user_id == user_id,
                    UserMemory.purpose == spec["purpose"],
                    UserMemory.status != "deleted",
                )
            )
            if exists.scalar_one_or_none():
                logger.info(f"【灌库】记忆已存在，跳过: {spec['purpose']}")
                seeded.append({"purpose": spec["purpose"], "action": "skipped"})
                continue
            row = UserMemory(
                id=str(uuid.uuid4()),
                user_id=user_id,
                scope="l2",
                kind=spec["kind"],
                purpose=spec["purpose"],
                content=spec["content"],
                trust_level="T2",
                volatility="low",
                status="active",
            )
            db.add(row)
            await db.commit()
            seeded.append({"memory_id": row.id, "purpose": row.purpose})
            logger.info(f"【灌库】记忆已写入: {spec['purpose']}")
    return seeded


def review_reset_values(now: datetime | None = None) -> dict:
    """
    重置回顾记录时应写入的字段值

    **与记录当前状态无关**——这是「重置可幂等」的根据：
    不读 `review_count`、不做 `+1` 累加，无论跑多少轮，结果都相同。

    为什么必须重置：评测的「今日回顾」场景依赖目标笔记处于**到期**状态
    （`next_review_at <= now`，见 `review_service.get_today_reviews`）。
    但 `mark_reviewed_tool` 跑一轮就会把它推到未来（`review_service.py:88`），
    第二轮起 `get_today_reviews` 返回空 → q_064 / q_065 退化。
    这是「造好的状态会被工具本身消耗」的典型（2026-09-30 自检 P1）。

    :param now: 基准时间（便于测试注入）
    :return: 含 review_count / interval_days / last_reviewed_at / next_review_at 的字典
    """
    past = (now or datetime.now()) - timedelta(days=1)
    return {
        "review_count": 0,
        "interval_days": 1,
        "last_reviewed_at": None,
        "next_review_at": past,
    }


async def reset_review_records(user_id: str) -> list[dict]:
    """
    把预置的回顾记录重置为「到期」状态（**幂等**）

    与 `seed_review_records` 的区别：后者只插入（重复调用会插出重复记录），
    本函数是 **upsert** —— 已存在就改回初始值、不存在才插入，可安全反复调用。

    每次评测前调用一次，保证「今日待回顾」场景在每轮都成立，
    否则上一轮 `mark_reviewed_tool` 的副作用会让下一轮前提改变、指标不可比。

    :param user_id: 归属用户（评测隔离账号）
    :return: [{"title", "note_id", "action"}, ...]；action ∈ {inserted, reset}
    """
    import uuid

    from sqlalchemy import select

    from app.db.db_config import AsyncSessionLocal
    from app.models.note import Note
    from app.models.review_record import ReviewRecord

    values = review_reset_values()
    results: list[dict] = []

    async with AsyncSessionLocal() as db:
        note_rows = (await db.execute(select(Note).where(Note.user_id == user_id))).scalars().all()
        targets = match_review_targets(
            [{"title": note.title, "note_id": note.id} for note in note_rows]
        )

        for prefix, note_id in targets:
            record = (await db.execute(
                select(ReviewRecord).where(
                    ReviewRecord.note_id == note_id,
                    ReviewRecord.user_id == user_id,
                )
            )).scalar_one_or_none()

            if record is None:
                db.add(ReviewRecord(id=str(uuid.uuid4()), note_id=note_id,
                                    user_id=user_id, **values))
                action = "inserted"
            else:
                for key, value in values.items():
                    setattr(record, key, value)
                action = "reset"

            results.append({"title": prefix, "note_id": note_id, "action": action})
            logger.info(f"【评测准备】回顾记录已{action}: {prefix}")

        await db.commit()

    return results


def list_users() -> None:
    """列出可选账号 uuid（避免手抄，也避免填错账号看不见数据）"""
    import pymysql

    conn = pymysql.connect(
        host=os.getenv("MYSQL_HOST", "localhost"),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        user=os.getenv("MYSQL_USER", "root"),
        password=os.getenv("MYSQL_PASSWORD", ""),
        database=os.getenv("MYSQL_DATABASE", "chat_history"),
    )
    try:
        with conn.cursor() as cur:
            cur.execute("select uuid, username, email from user_service")
            rows = cur.fetchall()
    finally:
        conn.close()

    print("可灌库的账号：")
    for uuid, username, email in rows:
        print(f"  {uuid}   username={username}   email={email}")
    print(f"\n  {EVAL_USER_ID}   ← 评测隔离账号（默认），界面登录后看不到它的数据")


async def reset_reviews_only(user_id: str) -> None:
    """
    只重置回顾记录、不碰语料

    用于**每轮评测前的数据准备**：语料不动，但把「今日回顾」预置状态摆回原样。
    """
    results = await reset_review_records(user_id)
    print(f"\n✅ 回顾记录已重置 {len(results)} 条（幂等，可反复运行）")
    for item in results:
        print(f"   {item['action']:>8}  {item['title']}  ({item['note_id']})")


async def main(user_id: str) -> None:
    if not CORPUS_PATH.exists():
        raise SystemExit(f"未找到语料文件 {CORPUS_PATH}，请先运行 python -m eval.generate_corpus")

    corpus = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    init_info = await ensure_initialized()
    logger.info(f"【灌库】初始化完成 {init_info}")

    notes = await seed_notes(corpus, user_id)
    print(f"\n  笔记已落库 {len(notes)} 篇，等待后台向量化排空…", flush=True)
    if not await wait_vector_index_done():
        raise RuntimeError(
            "【灌库】等待后台向量化超时（1800s）—— 此时向量库只有部分块，"
            "请勿用这个状态跑基线，先排查 embedding 是否报错。"
        )
    print("  向量化已排空", flush=True)
    kb_docs = await seed_knowledge_base(corpus, user_id)
    reviews = await seed_review_records(notes, user_id)
    plans = await seed_plans(user_id)

    # 🔴 回查实际块数：「MySQL 有、向量没有」是最危险的静默失败 ——
    # 2026-11-28 实测过两次：① 进程退出切断后台任务 → 14 块；② 49 篇并发触发
    # 阿里云 429 限流 → 51 块。两次都是 exit 0。
    # 判据必须是「每一篇都有向量」，不是「块数 >= 篇数」—— 后者在 51 块 / 49 篇时
    # 会放行，而实际约一半的笔记一条向量都没写进去。
    from app.core.background_init import init_manager

    got = init_manager.note_service.notes_store.get(
        where={"user_id": user_id}, include=["metadatas"]
    )
    note_blocks = len(got["ids"])
    indexed_ids = {(m or {}).get("note_id") for m in got["metadatas"]}
    missing = [n for n in notes if n["note_id"] not in indexed_ids]
    print(f"\n   向量自检：{note_blocks} 块，覆盖 {len(indexed_ids)}/{len(notes)} 篇")
    if missing:
        preview = "、".join(n["title"][:18] for n in missing[:3])
        raise RuntimeError(
            f"【灌库】{len(missing)} 篇笔记没有向量（如：{preview}…）—— "
            f"多半是 embedding 限流或报错，请查 eval/_seed_new_account.log。"
        )

    INDEX_PATH.write_text(
        json.dumps({"user_id": user_id, "notes": notes, "kb_docs": kb_docs,
                    "reviews": reviews, "plans": plans},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    target = "评测隔离账号" if user_id == EVAL_USER_ID else f"账号 {user_id}"
    print(f"\n✅ 灌库完成：笔记 {len(notes)} 篇 / 知识库 {len(kb_docs)} 篇 / "
          f"回顾记录 {len(reviews)} 条 / 计划 {len(plans)} 条")
    print(f"   归属：{target}")
    print(f"   索引已写入 {INDEX_PATH}")
    if user_id != EVAL_USER_ID:
        print(f"\n   注意：这批语料现在属于 {user_id}，只有该账号登录可见/可检索；")
        print("   评测脚本默认用隔离账号，若要复现评测结果需不指定 --user-id 重灌。")


if __name__ == "__main__":
    if sys.platform == "win32":
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    parser = argparse.ArgumentParser(description="把评测语料灌入向量库与数据库")
    parser.add_argument("--user-id", default=EVAL_USER_ID,
                        help="归属账号 uuid（默认评测隔离账号）")
    parser.add_argument("--list-users", action="store_true",
                        help="列出可选账号后退出")
    parser.add_argument("--reset-reviews", action="store_true",
                        help="只把回顾记录重置为「到期」状态（幂等），不重新灌库")
    args = parser.parse_args()

    if args.list_users:
        list_users()
    elif args.reset_reviews:
        asyncio.run(reset_reviews_only(args.user_id))
    else:
        asyncio.run(main(args.user_id))
