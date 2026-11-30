"""记忆管理 API —— 列表 / 删除 / 手动晋升 / 触发审计 / 调度状态。

🔴 这些接口的存在理由是「可见可删」：
记忆一旦不可见，用户就无法判断 Agent 是不是记住了错的东西，
而错记忆比没有记忆更糟。

🔴 审计报告**不落库**，所以 `/memory/audit` 返回的是**本次**报告，
`/memory/status` 返回的是进程内存态（重启即清零）。没有历史记录可查——这是设计选择。
"""
from fastapi import Depends
from fastapi.routing import APIRouter
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.memory_audit import memory_audit_scheduler
from app.core.success_response import success_response
from app.db.db_config import get_db
from app.services.memory_service import MemoryConfig, memory_service
from app.utils.auth_utils import get_current_user_id

memory_router = APIRouter(prefix="/memory", tags=["memory"])


class MemoryUpdateBody(BaseModel):
    """只允许改这三项。信任等级与 scope 不给改 ——
    前者由来源决定，后者只能靠晋升规则，开放给前端等于绕过 T3 隔离。"""

    purpose: str | None = None
    content: str | None = None
    volatility: str | None = None


def _to_dict(m) -> dict:
    return {
        "id": m.id,
        "scope": m.scope,
        "kind": m.kind,
        "purpose": m.purpose,
        "content": m.content,
        "trust_level": m.trust_level,
        "volatility": m.volatility,
        "status": m.status,
        "read_count": m.read_count or 0,
        "system_version": m.system_version,
        "evidence_refs": m.evidence_refs or [],
        "valid_to": m.valid_to.isoformat() if m.valid_to else None,
        "recorded_at": m.recorded_at.isoformat() if m.recorded_at else None,
        "last_used_at": m.last_used_at.isoformat() if m.last_used_at else None,
        "last_verified_at": m.last_verified_at.isoformat() if m.last_verified_at else None,
    }


@memory_router.get("/status")
async def get_memory_status():
    """审计调度状态。内存态，重启清零；不含审计历史。"""
    cfg = MemoryConfig.from_env()
    return success_response(data={
        **memory_audit_scheduler.status(),
        "l1_max_items": cfg.l1_max_items,
        "l1_max_chars": cfg.l1_max_chars,
        "promote_min_reads": cfg.promote_min_reads,
        "system_version": cfg.system_version,
    })


@memory_router.post("/audit")
async def run_audit(
    deep: bool = False,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """手动触发一次审计（只跑当前用户）。

    报告直接返回，**不写库**，所以接口本身不留痕迹。

    `deep=true` 时额外做**语义核验**：拿证据回头核对结论本身对不对。
    它要调模型、每条一次，所以默认关（`MEMORY_DEEP_AUDIT=0`），且每次限量。
    """
    report = await memory_service.audit_user(db, user_id)
    if deep:
        report["deep"] = await memory_service.deep_audit_user(db, user_id)
    return success_response(data=report, message="审计完成（报告未落库）")


@memory_router.get("/list")
async def list_memories(
    status: str | None = None,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    rows = await memory_service.list_memories(db, user_id, status)
    return success_response(data={"items": [_to_dict(m) for m in rows], "total": len(rows)})


@memory_router.put("/{memory_id}")
async def update_memory(
    memory_id: str,
    payload: MemoryUpdateBody,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """人工修订。改完会把 `stale` 拉回 `active`（动手改 = 已确认）。"""
    result = await memory_service.update_memory(
        db, user_id, memory_id,
        purpose=payload.purpose,
        content=payload.content,
        volatility=payload.volatility,
    )
    if not result["ok"]:
        return success_response(message=f"未修改：{result['reason']}", data=result)
    return success_response(message="已更新", data=result)


@memory_router.post("/{memory_id}/promote")
async def promote_memory(
    memory_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """手动晋升到 L1。外部来源（T3）会被拒绝，没有后门。"""
    result = await memory_service.promote_one(db, user_id, memory_id)
    if not result["ok"]:
        return success_response(message=f"未能晋升：{result['reason']}", data=result)
    return success_response(message="已晋升到常驻层", data=result)


@memory_router.delete("/{memory_id}")
async def delete_memory(
    memory_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
):
    """软删一条记忆（保留决策链条，不物理删除）。"""
    ok = await memory_service.forget(db, user_id, memory_id)
    return success_response(
        message="记忆已删除" if ok else "记忆不存在",
        data={"deleted": ok},
    )
