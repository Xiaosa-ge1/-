import os

from dotenv import load_dotenv
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.logger_handler import logger
from app.models.chat_history import Base

# 加载环境变量
load_dotenv()

# 数据库URL
ASYNC_DATABSE_URL = (
    f"mysql+aiomysql://{os.getenv('MYSQL_USER', 'root')}:{os.getenv('MYSQL_PASSWORD', '')}"
    f"@{os.getenv('MYSQL_HOST', 'localhost')}:{os.getenv('MYSQL_PORT', '3306')}"
    f"/{os.getenv('MYSQL_DATABASE', 'chat_history')}?charset=utf8mb4"
)

# 创建异步引擎
async_engine = create_async_engine(
    ASYNC_DATABSE_URL,
    pool_size=10, # 连接池中保持的持久连接数
    max_overflow=20, # 连接池中允许创建的额外连接数
    echo=False # 输出sql日志
)

# 创建异步会话工厂
AsyncSessionLocal = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    expire_on_commit=False
)

# SQLAlchemy 类型 → MySQL DDL 映射
_MYSQL_TYPE_MAP = {
    "String": lambda col: f"VARCHAR({col.type.length or 255})",
    "Text": lambda col: "TEXT",
    # 2026-11-07：不能写死 `NOT NULL DEFAULT 0`。
    # `review_enabled`（默认 1）会因此被建成 DEFAULT 0 —— 迁移跑完所有历史笔记
    # 集体变成「不参与复习」，复习队列当场清空。默认值交给 `_migrate_columns`
    # 从 `col.server_default` 推导，每列各按自己的语义来。
    "Boolean": lambda col: "TINYINT(1)",
    "Integer": lambda col: "INT",
    "Float": lambda col: "DOUBLE",
    "JSON": lambda col: "JSON",
    "DateTime": lambda col: "DATETIME",
    # 2026-11-06：补 Date。没有它 `plan_date` 会落到下面的 "TEXT" 兜底，
    # 变成字符串列 —— 日期比较、排序、区间查询都会退化成字典序。
    "Date": lambda col: "DATE",
    # 同理补 Time：`plan_start` / `plan_end` 若落成 TEXT，「上午的事排前面」
    # 这种按时间排序会变成字符串比较（"09:00" < "10:00" 恰好对，但 "9:00" 就错）。
    "Time": lambda col: "TIME",
}


def _get_mysql_type_ddl(col):
    type_name = type(col.type).__name__
    mapper = _MYSQL_TYPE_MAP.get(type_name)
    if mapper:
        return mapper(col)
    return "TEXT"


async def _migrate_columns(conn):
    """检查所有已注册表，自动补全缺失的列。

    🔴 2026-11-06 补两处约束推导，起因是 `plan_priority`：
    它是 `nullable=False, server_default="normal"`，但原实现只看 `col.default`
    （Python 层默认值，这里是 None）⇒ 生成的是 `VARCHAR(8) NULL`，
    **既没有 DEFAULT 也不是 NOT NULL**，已有行全变 NULL。
    现在：
    - `NOT NULL` 由 `col.nullable` 推导，不再只依赖 DDL 里是否硬写了
    - 默认值优先取 `server_default`；DDL 里已经带 `DEFAULT` 的不重复追加
    """
    def _check(sync_conn):
        inspector = inspect(sync_conn)
        existing_tables = inspector.get_table_names()
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            existing_cols = {c["name"] for c in inspector.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing_cols:
                    continue

                ddl = _get_mysql_type_ddl(col)
                upper = ddl.upper()
                parts = [f"ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl}"]

                if "NOT NULL" not in upper:
                    parts.append("NULL" if col.nullable else "NOT NULL")

                # 默认值：DDL 自带就不重复（如 plan_done 的 "TINYINT(1) NOT NULL DEFAULT 0"）
                if "DEFAULT" not in upper:
                    server_default = getattr(col.server_default, "arg", None) if col.server_default is not None else None
                    if isinstance(server_default, str):
                        parts.append(f"DEFAULT '{server_default}'")
                    elif col.default is not None and col.default.is_scalar:
                        parts.append(f"DEFAULT {col.default.arg!r}")

                sql = " ".join(parts)
                logger.info(f"[migrate] {sql}")
                sync_conn.execute(text(sql))
    await conn.run_sync(_check)


async def _migrate_content_mediumtext(conn):
    """把 `notes.content` 从 TEXT 放宽到 MEDIUMTEXT。

    🔴 为什么必须做：TEXT 上限是 **65535 字节**，utf8mb4 下中文只装得下约 2.1 万字。
    笔记一旦支持「插入附件解析后的正文」，一份十几页的 PDF 就会撞上限，
    写库直接报 `Data too long for column 'content'`，而用户看到的只是「保存失败」。

    MEDIUMTEXT 是 16MB，够放一本手册。改类型不影响既有数据和索引，
    也不改任何查询写法（SQLAlchemy 侧仍是 Text）。
    """
    def _check(sync_conn):
        row = sync_conn.execute(text("SHOW COLUMNS FROM notes LIKE 'content'")).fetchone()
        if not row:
            return
        current = str(row[1]).upper()
        if current.startswith("MEDIUMTEXT") or current.startswith("LONGTEXT"):
            return
        sync_conn.execute(text("ALTER TABLE notes MODIFY content MEDIUMTEXT NULL"))
        logger.info(f"[migrate] notes.content {current} → MEDIUMTEXT")

    await conn.run_sync(_check)


async def _migrate_review_unique(conn):
    """给 `review_records.note_id` 补唯一索引，并先合并已有重复。

    🔴 2026-11-05：此前只有外键、没有唯一约束。一旦补建逻辑被重复触发
    （启动补建 + 手动补建并发），同一篇笔记就会出现多条记录，
    而 `review_service.mark_reviewed` 用的是 `scalar_one_or_none()` ——
    遇到多条直接抛 `MultipleResultsFound`，标记功能当场报错。

    幂等：索引存在即跳过；建索引前按「review_count 最大 → 创建时间最早」保留一条。
    """
    def _check(sync_conn):
        inspector = inspect(sync_conn)
        if "review_records" not in inspector.get_table_names():
            return
        index_names = {idx["name"] for idx in inspector.get_indexes("review_records")}
        if "uq_review_note" in index_names:
            return

        dups = sync_conn.execute(text(
            "SELECT note_id FROM review_records GROUP BY note_id HAVING COUNT(*) > 1"
        )).fetchall()

        for (note_id,) in dups:
            keep = sync_conn.execute(text(
                "SELECT id FROM review_records WHERE note_id = :nid "
                "ORDER BY review_count DESC, created_at ASC LIMIT 1"
            ), {"nid": note_id}).scalar()
            sync_conn.execute(text(
                "DELETE FROM review_records WHERE note_id = :nid AND id <> :keep"
            ), {"nid": note_id, "keep": keep})
            logger.warning(f"[migrate] 合并重复回顾记录 note_id={note_id}，保留 {keep}")

        sync_conn.execute(text(
            "CREATE UNIQUE INDEX uq_review_note ON review_records (note_id)"
        ))
        logger.info("[migrate] 已创建唯一索引 uq_review_note(review_records.note_id)")

    await conn.run_sync(_check)


async def _migrate_plan_rule_unique(conn):
    """给 `notes(plan_rule_id, plan_date)` 补唯一索引，并先合并并发生成的重复。

    🔴 2026-11-27：`GET /plans` 首屏会并发发两个请求（看板 + 归档），
    `materialize_rules` 的幂等靠「先查 existing 再插入」，两个事务都看不到
    对方未提交的行，于是各插一份。实际数据里 11-20 / 11-21 的「每日总结」
    就这样各多出一条（created_at 同秒）。

    唯一索引是唯一可靠的兜底：MySQL 允许多个 NULL，手建计划
    （`plan_rule_id IS NULL`）不受影响；SQLite 同样如此。

    幂等：索引存在即跳过；建索引前每组按「创建时间最早 → id 最小」保留一条。
    """
    def _check(sync_conn):
        inspector = inspect(sync_conn)
        if "notes" not in inspector.get_table_names():
            return
        index_names = {idx["name"] for idx in inspector.get_indexes("notes")}
        if "uq_notes_rule_date" in index_names:
            return

        dups = sync_conn.execute(text(
            "SELECT plan_rule_id, plan_date FROM notes "
            "WHERE plan_rule_id IS NOT NULL AND plan_date IS NOT NULL "
            "GROUP BY plan_rule_id, plan_date HAVING COUNT(*) > 1"
        )).fetchall()

        for rule_id, plan_date in dups:
            keep = sync_conn.execute(text(
                "SELECT id FROM notes WHERE plan_rule_id = :rid AND plan_date = :d "
                "ORDER BY created_at ASC, id ASC LIMIT 1"
            ), {"rid": rule_id, "d": plan_date}).scalar()
            result = sync_conn.execute(text(
                "DELETE FROM notes WHERE plan_rule_id = :rid AND plan_date = :d AND id <> :keep"
            ), {"rid": rule_id, "d": plan_date, "keep": keep})
            logger.warning(
                f"[migrate] 合并重复日常实例 rule={rule_id} date={plan_date} "
                f"保留 {keep}，删除 {result.rowcount} 条"
            )

        sync_conn.execute(text(
            "CREATE UNIQUE INDEX uq_notes_rule_date ON notes (plan_rule_id, plan_date)"
        ))
        logger.info("[migrate] 已创建唯一索引 uq_notes_rule_date(notes.plan_rule_id, plan_date)")

    await conn.run_sync(_check)


async def _migrate_kb_source_20261127(conn):
    """给 `kb_documents` 加网页来源两列（2026-11-27）。

    `create_all` 只建缺失的表，不会给已有表加列 —— 老库必须走 ALTER。
    幂等：逐列检查，存在就跳过。
    """
    def _check(sync_conn):
        inspector = inspect(sync_conn)
        if "kb_documents" not in inspector.get_table_names():
            return
        cols = {c["name"] for c in inspector.get_columns("kb_documents")}
        if "source_url" not in cols:
            sync_conn.execute(text(
                "ALTER TABLE kb_documents ADD COLUMN source_url VARCHAR(1024) NULL COMMENT '网页来源 URL'"
            ))
        if "source_kind" not in cols:
            sync_conn.execute(text(
                "ALTER TABLE kb_documents ADD COLUMN source_kind VARCHAR(16) NOT NULL DEFAULT 'file' COMMENT '来源类型'"
            ))
        logger.info("[migrate] kb_documents 来源列已就绪")

    await conn.run_sync(_check)


async def _migrate_plan_defaults(conn):
    """把历史数据的 `note_type` / `plan_done` 归一化。

    🔴 为什么必须补：`_migrate_columns` 只保证**新列存在**，旧行是否拿到默认值
    取决于 ALTER 的细节。一旦旧行是 NULL，`Note.note_type == "note"` 不成立 ——
    笔记列表会**整页空白**。这里做一次幂等回填，表小，代价可忽略。
    """
    def _check(sync_conn):
        inspector = inspect(sync_conn)
        if "notes" not in inspector.get_table_names():
            return
        cols = {c["name"] for c in inspector.get_columns("notes")}
        if "note_type" not in cols:
            return

        sync_conn.execute(text(
            "UPDATE notes SET note_type='note' WHERE note_type IS NULL OR note_type=''"
        ))
        if "plan_done" in cols:
            sync_conn.execute(text("UPDATE notes SET plan_done=0 WHERE plan_done IS NULL"))
        logger.info("[migrate] 已归一化 notes.note_type / plan_done")

    await conn.run_sync(_check)
async def _migrate_plan_duration(conn):
    """把历史 `plan_end` 折算成 `plan_duration`。

    🔴 2026-11-07：结束时刻改成「开始 + 时长」现算，`plan_end` 不再写也不再读。
    不折算的话，之前填过结束时间的计划会突然变成「不知道几点结束」，
    列表里的时间段整段消失 —— 而且没有任何报错。

    幂等：只处理 `plan_duration IS NULL` 且 `plan_end > plan_start` 的行，
    跑第二遍匹配不到任何行。
    """
    def _check(sync_conn):
        inspector = inspect(sync_conn)
        if "notes" not in inspector.get_table_names():
            return
        cols = {c["name"] for c in inspector.get_columns("notes")}
        if not {"plan_duration", "plan_end", "plan_start"} <= cols:
            return

        result = sync_conn.execute(text(
            "UPDATE notes SET plan_duration = TIMESTAMPDIFF(MINUTE, plan_start, plan_end) "
            "WHERE note_type = 'plan' AND plan_start IS NOT NULL AND plan_end IS NOT NULL "
            "AND plan_duration IS NULL AND plan_end > plan_start"
        ))
        if result.rowcount:
            logger.info(f"[migrate] 已把 {result.rowcount} 条计划的 plan_end 折算成 plan_duration")

    await conn.run_sync(_check)


def _ensure_migrations_table(sync_conn) -> None:
    """一次性迁移的执行记录表。

    🔴 为什么需要它：有些迁移**只能跑一次**（比如「把所有笔记的复习开关关掉」）。
    没有记录的话每次启动都会重跑，把用户后来手动打开的开关又打回关闭状态，
    表现为「这个开关是坏的」。
    """
    sync_conn.execute(text(
        "CREATE TABLE IF NOT EXISTS app_migrations ("
        "  name VARCHAR(64) PRIMARY KEY,"
        "  applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP"
        ")"
    ))


def _already_applied(sync_conn, name: str) -> bool:
    return sync_conn.execute(
        text("SELECT 1 FROM app_migrations WHERE name = :n"), {"n": name}
    ).scalar() is not None


async def _migrate_review_default_off(conn):
    """把所有笔记的 `review_enabled` 置 0（2026-11-07 默认值翻转）。

    起因：原来是「有正文就进复习」，骑行记录、周记、会议流水全被做成题目，
    22 条队列里混着这些，真正该背的知识被摊薄。现在默认不参与，要背的逐篇打开。

    🔴 **只跑一次**，靠 `app_migrations` 记名。否则每次启动都会把用户手动打开的关掉。
    """
    def _check(sync_conn):
        inspector = inspect(sync_conn)
        if "notes" not in inspector.get_table_names():
            return
        cols = {c["name"] for c in inspector.get_columns("notes")}
        if "review_enabled" not in cols:
            return

        _ensure_migrations_table(sync_conn)
        name = "review_default_off_20261107"
        if _already_applied(sync_conn, name):
            return

        result = sync_conn.execute(text("UPDATE notes SET review_enabled = 0 WHERE review_enabled = 1"))
        sync_conn.execute(text("INSERT INTO app_migrations (name) VALUES (:n)"), {"n": name})
        logger.info(f"[migrate] 已关闭 {result.rowcount} 篇笔记的复习开关（一次性，不再重跑）")

    await conn.run_sync(_check)


async def _migrate_review_wipe_20261122(conn):
    """清空历史复习数据（2026-11-22 复习策略改造，一次性）。

    用户拍板：复习默认全不复习、逐篇开关，历史规则自动打开的一律作废。
    三个动作：
    1. `review_records` 全清 —— 排程记录连同复习进度一起作废；
    2. 所有笔记的 `review_enabled` 置 0 —— 否则编辑器里开关还显示「参与复习」，
       与「默认全不复习」的新口径自相矛盾；
    3. `review_settings` 里的三条规则清空 —— 🔴 **漏了这条等于没改**：
       `get_settings` 在有行时返回用户的旧配置，而内置默认只在没行时生效。
       不清掉的话，此后新建的学习/技术笔记仍会被旧规则自动打开复习。
       `default_question_count` 保留，那是用户自己设的题数，与新策略无关。
    `review_logs` 流水**保留**：日历热力图、连续天数是用户真实的复习历史，
    不是这套策略的产物，清了等于抹掉用户的记录。

    🔴 **只跑一次**，靠 `app_migrations` 记名。否则每次启动都会把用户
    后来逐篇打开的开关再清一遍。
    """
    def _check(sync_conn):
        inspector = inspect(sync_conn)
        if "notes" not in inspector.get_table_names():
            return
        if "review_records" not in inspector.get_table_names():
            return

        _ensure_migrations_table(sync_conn)
        name = "review_wipe_20261122"
        if _already_applied(sync_conn, name):
            return

        deleted = sync_conn.execute(text("DELETE FROM review_records"))
        disabled = sync_conn.execute(
            text("UPDATE notes SET review_enabled = 0 WHERE review_enabled = 1")
        )
        rules = 0
        if "review_settings" in inspector.get_table_names():
            rules = sync_conn.execute(text(
                "UPDATE review_settings SET enabled_categories = '[]', "
                "enabled_tags = '[]', enabled_keywords = '[]'"
            )).rowcount
        sync_conn.execute(text("INSERT INTO app_migrations (name) VALUES (:n)"), {"n": name})
        logger.info(
            f"[migrate] 复习数据已清空（一次性）：删除 {deleted.rowcount} 条排程记录，"
            f"关闭 {disabled.rowcount} 篇笔记的复习开关，清空 {rules} 份默认规则"
        )

    await conn.run_sync(_check)


async def init_db():
    # 确保所有 Model 已导入，注册到 Base.metadata
    from app.models import (  # noqa: F401
        browser_history,
        chat_history,
        day_note,
        day_summary,
        kb_folder,
        note,
        note_template,
        plan_rule,
        review_log,
        review_record,
        review_settings,
        user_memory,
        user_model,
        user_model_config,
        user_prompt_override,
        user_skill,
    )

    async with async_engine.begin() as conn:
        # 先删除旧表，然后创建新表
        # await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
        await _migrate_columns(conn)
        await _migrate_content_mediumtext(conn)
        await _migrate_review_unique(conn)
        await _migrate_plan_defaults(conn)
        await _migrate_plan_duration(conn)
        await _migrate_review_default_off(conn)
        await _migrate_review_wipe_20261122(conn)
        await _migrate_plan_rule_unique(conn)
        await _migrate_kb_source_20261127(conn)

# 依赖项
async def get_db():
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()

        except Exception:
            await session.rollback()
            raise

        finally:
            await session.close()




async def seed_test_user():
    from sqlalchemy import select

    from app.models.user_model import User, UserStatusChoice
    from app.utils.auth_utils import hash_password

    async with AsyncSessionLocal() as session:
        result = await session.execute(select(User).where(User.username == "admin"))
        if result.scalar_one_or_none():
            logger.info("测试用户 admin 已存在，跳过创建")
            return

        user = User(
            username="admin",
            email="admin@example.com",
            password=hash_password("admin1234"),
            status=UserStatusChoice.ACTIVE,
            is_active=True,
        )
        session.add(user)
        await session.commit()
        logger.info("测试用户 admin / admin1234 已自动创建")


async def check_mysql_connection() -> bool:
    """检查MySQL连接"""
    try:
        async with async_engine.connect() as conn:
            # 执行简单查询
            await conn.execute(text("SELECT 1"))
        return True
    except Exception as e:
        logger.error(f"MySQL连接失败: {e}")
        return False
