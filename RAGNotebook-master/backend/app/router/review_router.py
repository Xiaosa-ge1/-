"""
回顾提醒 API 路由 —— 今日回顾列表、标记已回顾、获取回顾选择题。
"""
from datetime import date

from fastapi import Depends, Query
from fastapi.routing import APIRouter
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.success_response import success_response
from app.db.db_config import get_db
from app.schemas.models import DayNoteUpdate, DaySummaryPromptUpdate, ReviewSettingsUpdate
from app.services.day_service import day_service
from app.services.prompt_override_service import prompt_override_service
from app.services.review_service import review_service
from app.services.stats_service import stats_service
from app.utils.auth_utils import get_current_user_id
from app.utils.prompt_loader import load_prompt

review_router = APIRouter(prefix="/review", tags=["review"])


@review_router.get("/today")
async def get_today_reviews(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    获取今日待回顾的笔记列表。
    返回关联的笔记标题、内容预览、回顾次数、间隔天数等信息。
    """
    reviews = await review_service.get_today_reviews(db, user_id)
    return success_response(data={
        "reviews": reviews,
        "total_count": len(reviews),
    })


@review_router.post("/backfill")
async def backfill_reviews(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    补建缺失的回顾记录（幂等，可重复调用）。

    历史笔记（批量导入、旧版本创建、或打标签失败的那些）从来就没有
    `review_records`，因此永远不会进入复习队列。这个接口按「创建时间 + 1 天」
    补建，已逾期的分散到未来 7 天，不会一次性涌出几十篇。
    """
    result = await review_service.ensure_review_records(db, user_id)
    return success_response(
        message=f"补建完成，新增 {result['created']} 条回顾记录",
        data=result,
    )


@review_router.post("/done/{note_id}")
async def mark_reviewed(
    note_id: str,
    correct: int = Query(0, ge=0, description="本次答对几题"),
    total: int = Query(0, ge=0, description="本次共几题；0 表示只标记不做题"),
    source: str = Query("manual", description="manual / quiz / agent"),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    标记笔记已回顾。更新 review_count 并根据艾宾浩斯算法计算下次回顾时间。

    成功与失败都返回 200，但 `data.success` 明确区分 —— 前端据此决定
    是否提示用户。此前失败时 data 为 None，前端 `.catch()` 又吞掉异常，
    结果标记失败也显示「已完成」，下次进来还是同一批（2026-11-05 修）。

    `correct` / `total` 会写进 `review_logs` 流水（2026-11-12）。不传也对：
    直接点「标记」时按 0/0 记，日历只统计篇数，不影响。
    """
    result = await review_service.mark_reviewed(
        db, note_id, user_id,
        question_count=total, correct_count=correct, source=source,
    )
    return success_response(message=result["message"], data=result)


@review_router.get("/question/{note_id}")
async def get_review_question(
    note_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    按本篇目标题数生成一组回顾题，每题带原文依据 evidence。
    返回 {questions, requested, generated, error}；失败时 questions 为空数组，
    不再给与内容无关的兜底假题。
    """
    question_data = await review_service.get_review_question_for_note(db, note_id, user_id)
    return success_response(data=question_data)


@review_router.get("/settings")
async def get_review_settings(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """取用户的复习默认规则；没配置过时返回内置默认（不落库）。"""
    return success_response(data=await review_service.get_settings(db, user_id))


@review_router.put("/settings")
async def update_review_settings(
    payload: ReviewSettingsUpdate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """改规则。**只影响此后新建的笔记**，已有笔记不会被隐式重算。"""
    return success_response(
        message="复习默认规则已保存",
        data=await review_service.update_settings(db, user_id, payload),
    )


@review_router.post("/settings/recompute")
async def recompute_review_defaults(
    dry_run: bool = Query(True, description="true=只预览影响篇数，不写库"),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """按当前规则补齐已有笔记：默认只预览，显式传 dry_run=false 才执行。

    **只开不关**，且把已逾期的到期日分散到未来 7 天，避免几十篇一天涌出。
    """
    result = await review_service.recompute(db, user_id, dry_run=dry_run)
    return success_response(
        message="预览完成，未写库" if dry_run else f"已补齐 {result['enabled']} 篇",
        data=result,
    )


@review_router.get("/overview")
async def review_overview(
    month: str | None = Query(None, description="YYYY-MM，不传就是本月"),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """月度总览：复习日历 + 计划完成度。

    一次请求同时给两个维度，前端那张卡片切换 tab 时不用再打一次网络。
    口径见 `stats_service` 模块头：复习只认流水；被拖走的计划计入当天分母。
    """
    today = date.today()
    if month:
        try:
            year, mon = (int(part) for part in month.split("-", 1))
            if not 1 <= mon <= 12:
                raise ValueError
        except (ValueError, TypeError):
            return success_response(message="month 需要 YYYY-MM 格式", data=None)
    else:
        year, mon = today.year, today.month

    return success_response(data=await stats_service.month_overview(db, user_id, year, mon))


@review_router.get("/day-note")
async def get_day_note(
    day: date | None = Query(None, alias="date", description="哪一天，默认今天"),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """取某天手写的「我的想法」。"""
    return success_response(data=await day_service.get_note(db, user_id, day or date.today()))


@review_router.put("/day-note")
async def save_day_note(
    payload: DayNoteUpdate,
    day: date | None = Query(None, alias="date", description="哪一天，默认今天"),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """覆盖写某天的「我的想法」。空内容会清空原文，不留空行。"""
    return success_response(
        message="已保存",
        data=await day_service.save_note(db, user_id, day or date.today(), payload.content),
    )


@review_router.get("/day-summary")
async def get_day_summary(
    day: date | None = Query(None, alias="date", description="哪一天，默认今天"),
    refresh: bool = Query(False, description="true=忽略缓存，重新生成"),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """取 AI 写的「今日小结」；有缓存不计费，`refresh=true` 才重新生成。"""
    return success_response(
        data=await day_service.get_summary(db, user_id, day or date.today(), refresh=refresh)
    )


@review_router.get("/footprint")
async def get_day_footprint(
    day: date | None = Query(None, alias="date", description="哪一天，默认今天"),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """今日足迹：统计 + 时间线。纯查库，不调模型。

    与 `/day-summary` 分开：足迹不能因为模型超时而整页空白，
    AI 小结由前端单独拉、单独失败。
    """
    return success_response(
        data=await day_service.get_footprint(db, user_id, day or date.today())
    )


@review_router.get("/summary-prompt")
async def get_summary_prompt(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """取「今日小结」的提示词：用户改过就是他的版本，否则内置默认。"""
    default = load_prompt("daily_summary_prompt")
    custom = await prompt_override_service.get(db, user_id, "daily_summary")
    return success_response(data={
        "content": custom or default,
        "default": default,
        "is_custom": custom is not None,
    })


@review_router.put("/summary-prompt")
async def save_summary_prompt(
    payload: DaySummaryPromptUpdate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """保存用户自定义的「今日小结」提示词。占位符不强制校验。

    🔴 不自动重生成当天小结：改完提示词就调一次模型等于白烧钱，
    用户想立刻看到效果，去足迹里点「重新生成」。
    """
    result = await prompt_override_service.save(db, user_id, "daily_summary", payload.content)
    return success_response(
        message="已保存" if result.get("saved") else result.get("message", "保存失败"),
        data=result,
    )


@review_router.delete("/summary-prompt")
async def reset_summary_prompt(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """恢复内置提示词：删掉覆盖行，下一次生成自动回落文件。"""
    await prompt_override_service.reset(db, user_id, "daily_summary")
    return success_response(
        message="已恢复默认",
        data={"is_custom": False, "content": load_prompt("daily_summary_prompt")},
    )
