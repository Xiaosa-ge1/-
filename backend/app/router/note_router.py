"""
笔记管理 API 路由 —— CRUD、搜索、自动标签、内联补全、写作辅助。
"""

from datetime import date
from typing import Literal

from fastapi import Depends, File, Query, UploadFile
from fastapi.responses import Response, StreamingResponse
from fastapi.routing import APIRouter
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.background_init import init_manager
from app.core.logger_handler import logger
from app.core.rate_limit import rate_limit
from app.core.success_response import success_response
from app.db.db_config import get_db
from app.schemas.models import (
    BatchCategoryRequest,
    BatchIdsRequest,
    BatchPinRequest,
    NoteCreate,
    NoteListResponse,
    NoteUpdate,
    PlanCreate,
    PlanReorderByTimeRequest,
    PlanRuleCreate,
    PlanRuleUpdate,
    PlanScheduleRequest,
    PlanUpdate,
)
from app.services import tag_service
from app.utils.auth_utils import get_current_user_id

note_router = APIRouter(prefix="/note", tags=["note"])


async def ensure_note_service():
    """依赖：等待 NoteService 后台初始化完成后再处理请求。"""
    await init_manager.note_service_ready.wait()
    return init_manager.note_service


note_router.dependencies = [Depends(ensure_note_service)]


@note_router.post("/create")
async def create_note(
    payload: NoteCreate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(rate_limit(limit=10, window=60)),
):
    """
    创建笔记：
    1. MySQL 写入 + ChromaDB 向量化
    2. 立即返回笔记（tags/category 初始为空）
    3. 后台异步生成标签和回顾记录
    """
    note = await init_manager.note_service.create_note(db, user_id, payload)
    return success_response(message="笔记创建成功", data=note)


@note_router.get("/list")
async def list_notes(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    category: str = Query(None),
    tag: str = Query(None),
    sort_by: str = Query("updated_at", pattern="^(updated_at|created_at|title)$"),
):
    """
    笔记列表：分页查询，支持按分类筛选和排序。tag 筛选在内存层完成。
    """
    notes, total = await init_manager.note_service.list_notes(db, user_id, page, page_size, category, tag, sort_by)
    return success_response(data=NoteListResponse(notes=notes, total_count=total))


@note_router.get("/search")
async def search_notes(
    q: str = Query(..., description="搜索关键词"),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    全文语义搜索：走 ChromaDB notes_collection 向量检索，
    返回当前用户的语义相似笔记。
    """
    notes = await init_manager.note_service.search_notes(db, user_id, q)
    return success_response(data=NoteListResponse(notes=notes, total_count=len(notes)))


@note_router.post("/batch/delete")
async def batch_delete_notes(
    payload: BatchIdsRequest,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(rate_limit(limit=10, window=60)),
):
    """
    批量删除笔记：按 ID 列表移入回收站（软删）。
    """
    deleted = await init_manager.note_service.batch_delete_notes(db, user_id, payload.ids)
    return success_response(message=f"已把 {deleted} 篇笔记移入回收站")


@note_router.post("/batch/download")
async def batch_download_notes(
    payload: BatchIdsRequest,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(rate_limit(limit=5, window=60)),
):
    """
    批量下载笔记为 ZIP 压缩包（内含 .md 文件）。
    """
    from datetime import datetime
    from urllib.parse import quote

    zip_bytes = await init_manager.note_service.batch_export_zip(db, user_id, payload.ids)
    date_str = datetime.now().strftime("%Y%m%d")
    filename = f"notes_{date_str}.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote(filename)}",
        }
    )


@note_router.put("/batch/category")
async def batch_update_category(
    payload: BatchCategoryRequest,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(rate_limit(limit=10, window=60)),
):
    """
    批量更新笔记分类。
    """
    updated = await init_manager.note_service.batch_update_category(db, user_id, payload.ids, payload.category)
    return success_response(message=f"成功更新 {updated} 篇笔记的分类")


@note_router.put("/batch/pin")
async def batch_pin_notes(
    payload: BatchPinRequest,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(rate_limit(limit=10, window=60)),
):
    """
    批量置顶/取消置顶笔记。
    """
    updated = await init_manager.note_service.batch_update_pin(db, user_id, payload.ids, payload.is_pinned)
    return success_response(message=f"成功更新 {updated} 篇笔记的置顶状态")


@note_router.get("/stats")
async def get_stats(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    获取用户笔记分类统计。
    返回各分类下的笔记数量及总数。
    """
    stats = await init_manager.note_service.get_category_stats(db, user_id)
    return success_response(data=stats)


# ---------------------------------------------------------------------------
# 标签（2026-11-15）
# ⚠️ 必须定义在 `/{note_id}` 之前，否则 `/note/tags` 会被当成 note_id="tags"
# ---------------------------------------------------------------------------


@note_router.get("/tags")
async def list_tags(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """该用户用过的全部标签，按使用次数倒序。

    给三处用：列表页筛选、编辑器联想、复习规则的下拉选项。
    颜色不做 —— 先让标签有实际出口，视觉层以后再说。
    """
    items = await tag_service.list_tags(db, user_id)
    return success_response(data={"items": items, "total": len(items)})


# ---------------------------------------------------------------------------
# 回收站（2026-11-12）
# ⚠️ 必须定义在 `/{note_id}` 之前，否则 `/note/trash` 会被当成 note_id="trash"
# ---------------------------------------------------------------------------


@note_router.get("/trash")
async def list_trash(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """回收站列表：按删除时间倒序，顺带清理超过 30 天的。"""
    notes, total = await init_manager.note_service.list_trash(db, user_id, page, page_size)
    return success_response(data=NoteListResponse(notes=notes, total_count=total))


@note_router.post("/trash/{note_id}/restore")
async def restore_note(
    note_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """从回收站恢复一篇笔记（向量会在后台重写）。"""
    ok = await init_manager.note_service.restore_note(db, note_id, user_id)
    if not ok:
        return success_response(message="回收站里没有这篇笔记")
    return success_response(message="已恢复到笔记列表")


@note_router.delete("/trash/{note_id}")
async def purge_note(
    note_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(rate_limit(limit=10, window=60)),
):
    """彻底删除回收站里的一篇（物理删除，不可恢复）。"""
    ok = await init_manager.note_service.purge_note(db, note_id, user_id)
    if not ok:
        return success_response(message="回收站里没有这篇笔记")
    return success_response(message="已彻底删除")


@note_router.delete("/trash")
async def purge_all_trash(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(rate_limit(limit=5, window=60)),
):
    """清空回收站（物理删除，不可恢复）。"""
    count = await init_manager.note_service.purge_all(db, user_id)
    return success_response(message=f"已彻底删除 {count} 篇")


@note_router.delete("/category/{category}")
async def delete_category(
    category: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(rate_limit(limit=5, window=60)),
):
    """
    删除某个分类及其下所有笔记（移入回收站）。
    返回移入回收站的笔记数量。
    """
    deleted = await init_manager.note_service.delete_category(db, user_id, category)
    return success_response(
        data={"deleted_count": deleted},
        message=f"已删除分类「{category}」，{deleted} 篇笔记移入回收站（30 天内可恢复）",
    )


class AssistRequest(BaseModel):
    """写作辅助请求模型。

    🔴 **续写（continue）已移除**（2026-11-06）：只给正文、不给标题与前文时，
    续写结果常与用户真正想写的内容不一致，价值有限。
    expand / summarize / polish 都是「对已有文本做变换」——输入和输出的
    对应关系明确，不容易跑偏。

    `action` 用 Literal 收口，别让任意字符串流进提示词模板。
    `instruction` 只对 polish 生效（用户可以覆盖润色要求）。
    """
    content: str
    action: Literal[
        "expand", "summarize", "polish",
        "study_summary", "study_qa", "study_cloze",
    ] = "expand"
    instruction: str = ""


#: 润色要求存在 `user_prompt_overrides` 里的 key
ASSIST_INSTRUCTION_KEY = "write_assist_instruction"


class AssistInstructionPayload(BaseModel):
    instruction: str = ""


@note_router.get("/assist/instruction")
async def get_assist_instruction(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """读取润色要求；没有自定义时返回默认值。"""
    from app.services.note_service import DEFAULT_POLISH_INSTRUCTION
    from app.services.prompt_override_service import prompt_override_service

    saved = await prompt_override_service.get(db, user_id, ASSIST_INSTRUCTION_KEY)
    return success_response(data={
        "instruction": saved or DEFAULT_POLISH_INSTRUCTION,
        "default": DEFAULT_POLISH_INSTRUCTION,
        "is_custom": bool(saved),
    })


@note_router.put("/assist/instruction")
async def save_assist_instruction(
    payload: AssistInstructionPayload,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """保存润色要求。空内容不允许保存 —— 恢复默认走 DELETE。"""
    from app.services.note_service import MAX_ASSIST_INSTRUCTION
    from app.services.prompt_override_service import prompt_override_service

    text = (payload.instruction or "").strip()
    if not text:
        return success_response(
            message="内容不能为空，想用默认请点「恢复默认」",
            data={"saved": False},
        )
    text = text[:MAX_ASSIST_INSTRUCTION]
    await prompt_override_service.save(db, user_id, ASSIST_INSTRUCTION_KEY, text)
    return success_response(
        message="已保存",
        data={"saved": True, "instruction": text, "is_custom": True},
    )


@note_router.delete("/assist/instruction")
async def reset_assist_instruction(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    from app.services.note_service import DEFAULT_POLISH_INSTRUCTION
    from app.services.prompt_override_service import prompt_override_service

    await prompt_override_service.reset(db, user_id, ASSIST_INSTRUCTION_KEY)
    return success_response(data={
        "instruction": DEFAULT_POLISH_INSTRUCTION,
        "is_custom": False,
    })


class QuickAssistRequest(BaseModel):
    content: str
    action: Literal["explain", "translate"] = "explain"


@note_router.post("/assist/quick")
async def quick_assist(
    payload: QuickAssistRequest,
    user_id: str = Depends(get_current_user_id),
    _: None = Depends(rate_limit(limit=20, window=60)),
):
    """浏览器选区浮条：解释 / 翻译，一次返回。"""
    text = await init_manager.note_service.quick_assist(payload.content, payload.action)
    return success_response(data={"text": text})


@note_router.post("/assist/stream")
async def assist_stream(
    payload: AssistRequest,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(rate_limit(limit=10, window=60)),
):
    """
    AI 写作辅助 SSE 流式输出：
    - expand：扩写
    - summarize：缩写
    - polish：润色（按设置页的要求）
    """
    from app.services.prompt_override_service import prompt_override_service

    instruction = ""
    if payload.action == "polish":
        instruction = await prompt_override_service.get(
            db, user_id, ASSIST_INSTRUCTION_KEY
        ) or payload.instruction
    else:
        # 学习类动作的自定义要求由调用方直接传（浏览器面板 / 编辑器）
        instruction = payload.instruction

    return StreamingResponse(
        init_manager.note_service.assist_stream(
            payload.content, payload.action, instruction
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        }
    )


@note_router.post("/asr/transcribe")
async def transcribe_audio(
    file: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id),
    _: None = Depends(rate_limit(limit=20, window=60)),
):
    """
    语音转文字 —— 转发到托管 ASR（默认硅基流动 `XingChenAGI/XingChenGSR-V1.0`）。

    前端录 16kHz 单声道 WAV 上传，返回 `{text, duration}`。
    ⚠️ 与项目其它接口一致：业务失败走 `success_response(message=...)`，
    不抛 HTTP 异常；前端据 `data.text` 是否为空判断。
    """
    from app.services.asr_service import asr_service

    data = await file.read()
    try:
        result = await asr_service.transcribe(
            data, file.filename or "audio.wav", file.content_type
        )
    except ValueError as e:
        return success_response(message=str(e))
    except Exception as e:
        logger.error(f"语音转写失败: {e}")
        return success_response(message="语音识别失败，请重试")

    if not result["text"]:
        return success_response(message="没有听清，请再说一遍", data=result)

    return success_response(data=result)


# ---------------------------------------------------------------------------
# 计划 —— 与笔记共用 notes 表，靠 note_type='plan' 区分
#
# ⚠️ 必须定义在 `/{note_id}` 之前：FastAPI 按注册顺序匹配路径，
#    否则 `GET /note/plans` 会被 `GET /note/{note_id}` 吃掉，
#    把 "plans" 当成一个笔记 ID 去查（然后回「笔记不存在」）。
# ---------------------------------------------------------------------------


@note_router.get("/plans")
async def list_plans(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    date_from: date | None = Query(None, description="起始日期，默认 今天-30 天"),
    date_to: date | None = Query(None, description="结束日期，默认 今天+60 天"),
):
    """按日期区间取计划，供计划页按天分组展示。

    🔴 取列表前先补生成日常任务：桌面壳没有常驻进程做定时任务，
    「打开计划页」是这个形态下唯一可靠的触发时机。生成是幂等的，重复调用不会重复建。
    """
    await init_manager.note_service.materialize_rules(db, user_id)
    plans = await init_manager.note_service.list_plans(db, user_id, date_from, date_to)
    return success_response(data={"plans": [p.model_dump() for p in plans]})


@note_router.post("/plans")
async def create_plan(
    payload: PlanCreate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """新建一条计划。`plan_date` 省略时按今天算。"""
    if payload.remind and not (payload.remind_at or payload.start):
        return success_response(message="开启提醒需要先选一个提醒时刻")
    plan = await init_manager.note_service.create_plan(db, user_id, payload)
    return success_response(message="计划已创建", data=plan.model_dump())


@note_router.post("/plans/reorder-by-time")
async def reorder_plans_by_time(
    payload: PlanReorderByTimeRequest,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """把某一天的顺序按开始时间重排（用户显式点按钮，拖拽本身不动顺序外的任何东西）。"""
    count = await init_manager.note_service.reorder_by_time(db, user_id, payload.plan_date)
    return success_response(message=f"已按时间重排 {count} 条", data={"count": count})


@note_router.get("/plans/reminders")
async def list_plan_reminders(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """到点未提醒的计划。

    浏览器模式没有托盘通道，前端每 60 秒拉一次兜底；
    桌面壳由后端调度器主动推（同进程），不依赖这个接口。
    """
    items = await init_manager.note_service.due_plan_reminders(db, user_id)
    return success_response(data={"items": items})


@note_router.put("/plans/{plan_id}")
async def update_plan(
    plan_id: str,
    payload: PlanUpdate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """改标题 / 挪日期 / 勾选完成。"""
    plan = await init_manager.note_service.update_plan(db, plan_id, user_id, payload)
    if not plan:
        return success_response(message="计划不存在")
    return success_response(message="计划已更新", data=plan.model_dump())


@note_router.post("/plans/{plan_id}/schedule")
async def schedule_plan(
    plan_id: str,
    payload: PlanScheduleRequest,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """拖动落点：只传「放到哪天、在哪两条之间」，几点由后端按相邻计划算。"""
    plan = await init_manager.note_service.schedule_plan(
        db,
        user_id,
        plan_id,
        payload.plan_date,
        after_id=payload.after_id,
        before_id=payload.before_id,
    )
    if not plan:
        return success_response(message="计划不存在")
    return success_response(message="已排程", data=plan.model_dump())


@note_router.delete("/plans/{plan_id}")
async def delete_plan(
    plan_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    deleted = await init_manager.note_service.delete_plan(db, plan_id, user_id)
    if not deleted:
        return success_response(message="计划不存在")
    return success_response(message="计划已删除")


# ---------------------------------------------------------------------------
# 日常任务规则 —— 独立表，生成出来的实例仍是普通计划
# ⚠️ 同样必须定义在 `/{note_id}` 之前
# ---------------------------------------------------------------------------


@note_router.get("/plan-rules")
async def list_plan_rules(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    rules = await init_manager.note_service.list_plan_rules(db, user_id)
    return success_response(data={"rules": [r.model_dump() for r in rules]})


@note_router.post("/plan-rules")
async def create_plan_rule(
    payload: PlanRuleCreate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    rule = await init_manager.note_service.create_plan_rule(db, user_id, payload)
    # 立刻生成一次：今天命中就能看见效果，不用等到明天再打开页面
    await init_manager.note_service.materialize_rules(db, user_id)
    return success_response(message="日常任务已创建", data=rule.model_dump())


@note_router.put("/plan-rules/{rule_id}")
async def update_plan_rule(
    rule_id: str,
    payload: PlanRuleUpdate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    rule = await init_manager.note_service.update_plan_rule(db, rule_id, user_id, payload)
    if not rule:
        return success_response(message="日常任务不存在")
    return success_response(message="日常任务已更新", data=rule.model_dump())


@note_router.delete("/plan-rules/{rule_id}")
async def delete_plan_rule(
    rule_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """只删规则，已生成的计划实例保留 —— 那些是真实发生过的安排。"""
    deleted = await init_manager.note_service.delete_plan_rule(db, rule_id, user_id)
    if not deleted:
        return success_response(message="日常任务不存在")
    return success_response(message="日常任务已删除（已生成的计划保留）")


# ---------------------------------------------------------------------------
# 今日碎片
#
# 🔴 路由必须定义在 `/{note_id}` 之前：FastAPI 按注册顺序匹配，
#    放在后面的话 `GET /note/fragments` 会被当成 note_id="fragments"。
# ---------------------------------------------------------------------------


class FragmentCreate(BaseModel):
    """随手记一句：只有正文，没有标题 —— 标题由服务端取前 30 字"""

    text: str


@note_router.post("/fragments")
async def create_fragment(
    payload: FragmentCreate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """存一句灵感为「今日碎片」。碎片不是笔记：不写向量、不进笔记列表与检索。"""
    try:
        fragment = await init_manager.note_service.create_fragment(db, user_id, payload.text)
    except ValueError as exc:
        return success_response(message=str(exc))
    return success_response(message="已记到今日碎片", data=fragment.model_dump())


@note_router.get("/fragments")
async def list_fragments(
    target_date: date | None = Query(None, alias="date", description="哪一天的碎片，默认今天"),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """取某天记的碎片，供「每日回顾」页的「今日碎片」区展示。"""
    fragments = await init_manager.note_service.list_fragments(db, user_id, target_date)
    return success_response(data={"fragments": [item.model_dump() for item in fragments]})


@note_router.get("/fragments/recent")
async def list_recent_fragments(
    days: int = Query(30, ge=1, le=3650, description="往前看多少天"),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """最近 N 天的碎片，倒序。

    🔴 必须声明在 `GET /note/{note_id}` 之前，否则 `fragments` 会被当成 note_id。
    """
    fragments = await init_manager.note_service.list_recent_fragments(db, user_id, days)
    return success_response(data={"fragments": [item.model_dump() for item in fragments]})


@note_router.post("/fragments/{fragment_id}/promote")
async def promote_fragment(
    fragment_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """把碎片转成正式笔记：此后才进笔记列表、才被检索到。"""
    note = await init_manager.note_service.promote_fragment(db, fragment_id, user_id)
    if not note:
        return success_response(message="碎片不存在，或已经转成笔记了")
    return success_response(message="已转为笔记", data=note.model_dump())


@note_router.post("/summary/daily")
async def daily_summary(
    target_date: date | None = Query(None, alias="date", description="哪一天，默认今天"),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """生成当日总结。

    用 POST 而不是 GET：它会真的调一次模型（慢、花钱），
    GET 会被浏览器或中间层当成可缓存的读操作。
    """
    result = await init_manager.note_service.build_daily_summary(db, user_id, target_date)
    return success_response(data=result, message=result.get("message") or "")


@note_router.put("/{note_id}")
async def update_note(
    note_id: str,
    payload: NoteUpdate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(rate_limit(limit=10, window=60)),
):
    """
    更新笔记：修改 title/content，content 变更时同步更新 ChromaDB 向量。
    """
    note = await init_manager.note_service.update_note(db, note_id, user_id, payload)
    if not note:
        return success_response(message="笔记不存在")
    return success_response(message="笔记更新成功", data=note)


@note_router.put("/{note_id}/pin")
async def toggle_pin(
    note_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    切换笔记置顶状态。
    """
    note = await init_manager.note_service.get_note(db, note_id, user_id)
    if not note:
        return success_response(message="笔记不存在")
    new_pinned = not note.is_pinned
    updated = await init_manager.note_service.update_note(db, note_id, user_id, NoteUpdate(is_pinned=new_pinned))
    return success_response(message="置顶已更新", data=updated)


@note_router.delete("/{note_id}")
async def delete_note(
    note_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(rate_limit(limit=10, window=60)),
):
    """
    删除笔记：**移入回收站**（2026-11-12 起为软删）。
    向量当场清掉，正文与复习记录保留，30 天内可在回收站恢复。
    """
    deleted = await init_manager.note_service.delete_note(db, note_id, user_id)
    if not deleted:
        return success_response(message="笔记不存在")
    return success_response(message="已移入回收站，30 天内可以恢复")


@note_router.get("/{note_id}")
async def get_note(
    note_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    获取笔记详情。
    """
    note = await init_manager.note_service.get_note(db, note_id, user_id)
    if not note:
        return success_response(message="笔记不存在")
    return success_response(data=note)


@note_router.post("/{note_id}/opened")
async def mark_note_opened(
    note_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """上报「用户打开了这篇正文」。

    只有前端编辑器真正加载时调，用来判断「长期没打开」。
    Agent 内部读笔记走 `_get_note_content`，不经过这里 ——
    否则模型每次检索都刷新一遍，回顾提醒永远不会触发。
    """
    ok = await init_manager.note_service.touch_opened(db, note_id, user_id)
    return success_response(message="ok" if ok else "笔记不存在")


@note_router.post("/{note_id}/auto-tag")
async def regenerate_tags(
    note_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    手动触发重新生成标签。
    """
    note = await init_manager.note_service.get_note(db, note_id, user_id)
    if not note:
        return success_response(message="笔记不存在")

    # 只重跑打标签；回顾记录由 `_ensure_review_record` 独立维护，
    # 不该因为这个按钮被重复创建（2026-11-05 拆分）
    init_manager.note_service.spawn_auto_tag(note_id, user_id, note.content)
    return success_response(message="标签生成任务已提交")


@note_router.get("/{note_id}/related")
async def get_related_notes(
    note_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    获取当前笔记的语义相似笔记和知识库文档（Top 3），
    标注来源：note（笔记库）或 knowledge_base（知识库）。
    """
    related = await init_manager.note_service.get_related_notes(db, note_id, user_id)
    return success_response(data=related)


@note_router.get("/{note_id}/export")
async def export_note(
    note_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    导出单篇笔记为 Markdown 格式纯文本。
    """
    md = await init_manager.note_service.export_note_markdown(db, note_id, user_id)
    if not md:
        return success_response(message="笔记不存在")
    return success_response(data={"markdown": md, "filename": f"{note_id}.md"})


@note_router.get("/{note_id}/download")
async def download_note(
    note_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    下载笔记为 Markdown 文件（浏览器触发下载）。
    返回 Content-Disposition: attachment 的 markdown 文件响应。
    """
    note = await init_manager.note_service.get_note(db, note_id, user_id)
    if not note:
        return success_response(message="笔记不存在")

    md = await init_manager.note_service.export_note_markdown(db, note_id, user_id)

    import re
    from urllib.parse import quote

    safe_title = re.sub(r'[\\/:*?"<>|]', '_', note.title or note_id)
    filename = f"{safe_title}.md"

    # RFC 5987: filename* 支持 UTF-8 非 ASCII 文件名
    # filename 作为 ASCII-only fallback（避免 latin-1 编码错误）
    return Response(
        content=md.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=\"{note_id}.md\"; filename*=UTF-8''{quote(filename, safe='')}",
        }
    )
