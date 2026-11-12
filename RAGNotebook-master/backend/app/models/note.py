from sqlalchemy import JSON, Boolean, Column, Date, DateTime, Integer, String, Text, Time, or_
from sqlalchemy.sql import func

from app.models.chat_history import Base


class Note(Base):
    __tablename__ = "notes"

    id = Column(String(36), primary_key=True, comment="UUID")
    user_id = Column(String(36), index=True, nullable=False, comment="用户ID")
    title = Column(String(200), nullable=False, comment="笔记标题")
    content = Column(Text, nullable=False, comment="Markdown原文")
    tags = Column(JSON, comment='标签列表 ["AI", "FastAPI"]')
    category = Column(String(50), comment="分类 work/study/life/project")
    is_pinned = Column(Boolean, default=False, nullable=False, comment="是否置顶")

    # ---- 计划与笔记共用一张表（2026-11-06）----
    # 🔴 判据一律用 `note_type`，**不要**用 `plan_date IS NOT NULL` 隐式判断：
    #    将来加周计划/月计划时，plan_date 的语义会变，隐式判断会把笔记误判成计划。
    note_type = Column(
        String(16), nullable=False, default="note", server_default="note",
        comment="note=笔记 / plan=计划",
    )
    plan_date = Column(Date, comment="计划归属日期，仅 note_type=plan 时有值")
    plan_done = Column(
        Boolean, nullable=False, server_default="0", comment="计划是否完成，仅对计划有意义"
    )
    # ---- 计划的时段与紧急度（2026-11-06 第二批）----
    # 为什么不把「九点到十点半」写进 title/正文：
    #   写正文就只能靠字符串比较排序，没法按时间排、没法筛「今天没做完的紧急项」，
    #   Agent 工具也没法按时间过滤 —— 和当初「完成状态用独立字段而不是正文 checkbox」
    #   是同一条理由。
    plan_start = Column(Time, comment="开始时刻（HH:MM:SS），仅对计划有意义")
    plan_end = Column(
        Time,
        comment=(
            "🔴 已废弃，只读不改（2026-11-07）。结束时刻现在由 plan_start + plan_duration "
            "现算，存两份一定会不一致（改了时长忘了改结束，两条计划就重叠了）。"
            "列保留只为兼容历史数据，业务代码一律用 duration 推导"
        ),
    )
    plan_priority = Column(
        String(8), nullable=False, server_default="normal",
        comment="normal=普通 / urgent=紧急",
    )

    # ---- 计划时长与顺延（2026-11-07）----
    # 用户只需要「九点开始，干一小时」这两个信息，结束时刻是算出来的，不是填出来的。
    # 拖动排程也依赖它：不知道一条占多久，落点只能瞎猜。
    plan_duration = Column(Integer, comment="预计时长（分钟）；结束时刻 = plan_start + 该值")
    plan_break = Column(
        Integer, nullable=False, server_default="0",
        comment="这条做完之后的缓冲（分钟）；只参与拖动排程，不在列表里显示",
    )
    # 跨天拖动时记下原定日期。「本该昨天做」这个事实不能因为拖一下就消失 ——
    # 否则逾期提示拖一次就永久闭嘴，用户再也看不出哪些是滚过来的。
    plan_deferred_from = Column(Date, comment="从哪天顺延过来的，仅跨天拖动时写入")
    # 由哪条日常规则生成。既是溯源，也是「这条规则今天生成过没有」的幂等依据 ——
    # 没有它就只能靠标题加日期去猜，用户改过标题就失效了。
    plan_rule_id = Column(
        String(36), index=True, comment="来源规则 ID，手动建的计划为空",
    )

    # ---- 复习资格（2026-11-07）----
    # 骑行记录、周记、会议流水这类内容写下来是为了留档，不是为了背。
    # 之前「只要有正文就建复习记录」把它们全塞进每日回顾，22 条里混着这些，
    # 真正该背的知识被摊薄。默认参与，用户可在编辑器里逐篇关掉。
    # 🔴 2026-11-07 起默认**不参与**。原来的规则是「有正文就进复习」，结果骑行记录、
    #    周记、会议流水全被做成题目，真正该背的知识被摊薄。默认关掉，要背的自己打开 ——
    #    「多复习一篇」的代价是噪音，「漏复习一篇」的代价是用户自己知道漏了。
    review_enabled = Column(
        Boolean, nullable=False, default=False, server_default="0",
        comment="是否参与每日回顾（做题巩固）；新建时按用户默认规则判定，逐篇可改",
    )
    # 本篇要生成几道回顾题。NULL = 用用户配置里的默认值，不在这里复制一份 ——
    # 否则用户改了全局默认，老笔记永远停在旧数字上。
    review_question_count = Column(
        Integer, comment="本篇目标题数；NULL 表示用全局默认",
    )
    # 开关是谁定的：rule=默认规则（自动打标签后可按新分类重判）/ manual=用户手动改过。
    # 没有这一列的话，后台打标签完成后无法判断能否覆盖开关 ——
    # 要么把用户手动关掉的重新打开，要么让「学习类默认加入」对不选分类的新笔记永远失效。
    # 历史行 NULL 视为 rule（它们本来就是系统批量设的）。
    review_source = Column(
        String(8), comment="rule / manual；NULL 视为 rule",
    )

    created_at = Column(DateTime(timezone=True), server_default=func.now(), comment="创建时间")
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), comment="更新时间")

    # ---- 回收站（2026-11-12）----
    # NULL = 正常；非空 = 在回收站，等于删除时刻。
    # 🔴 为什么用时间戳而不是布尔：回收站要显示「什么时候删的、还剩几天」，
    #    布尔还得再加一列时间，两列一定会不一致。
    # 🔴 软删时**不删 review_records**：恢复后原来的复习进度还在。
    #    代价是回顾查询必须显式排掉已删笔记，否则会给删掉的笔记出题。
    deleted_at = Column(
        DateTime(timezone=True), nullable=True, index=True,
        comment="移入回收站的时间；NULL 表示未删除",
    )


def is_note_row():
    """SQL 条件：这一行是**笔记**，不是计划。

    🔴 对 NULL 容错：历史行若因迁移细节没拿到默认值，严格等值 `== "note"`
    会让笔记列表**整页空白**。计划侧反过来只认显式 `== "plan"` ——
    宁可漏掉脏数据，也不要把笔记当计划。

    🔴 每一条面向「笔记」的查询都要带上它（列表 / find_notes / 分类统计 / 回顾补建），
    漏一处的后果是计划混进笔记的统计或复习队列。
    """
    return or_(Note.note_type.is_(None), Note.note_type == "note")


def not_deleted():
    """SQL 条件：这一行**不在回收站**里。

    🔴 和 `is_note_row()` 一样，每一条面向笔记的查询都要带上它 ——
    列表、搜索、分类统计、复习队列、关联片段、导出、Agent 查找。
    漏一处的后果：已经删掉的笔记仍然出现在结果里，用户会以为删除没生效。

    ⚠️ 回收站自己的查询（list_trash）**故意不带**，它要的正是 `deleted_at` 非空的行。
    """
    return Note.deleted_at.is_(None)
