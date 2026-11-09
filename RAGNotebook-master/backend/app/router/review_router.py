"""
回顾提醒 API 路由 —— 今日回顾列表、标记已回顾、获取回顾选择题。
"""
from fastapi import Depends, Query
from fastapi.routing import APIRouter
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.success_response import success_response
from app.db.db_config import get_db
from app.schemas.models import ReviewSettingsUpdate
from app.services.review_service import review_service
from app.utils.auth_utils import get_current_user_id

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
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """
    标记笔记已回顾。更新 review_count 并根据艾宾浩斯算法计算下次回顾时间。

    成功与失败都返回 200，但 `data.success` 明确区分 —— 前端据此决定
    是否提示用户。此前失败时 data 为 None，前端 `.catch()` 又吞掉异常，
    结果标记失败也显示「已完成」，下次进来还是同一批（2026-11-05 修）。
    """
    result = await review_service.mark_reviewed(db, note_id, user_id)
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
