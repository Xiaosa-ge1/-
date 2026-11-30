"""
评测引导：启动应用初始化

评测必须跑在**真实的检索链路上**（真嵌入、真 Chroma、真 reranker 配置），
所以脚本不能绕过 FastAPI 启动时的后台初始化——
`init_manager.note_service` 与 `embed_model` 都只在那里被赋值，
不初始化直接检索会得到「embed 模型尚未初始化」与 notes_store 为 None。

这是实测踩出来的：先直接调 search_unified，两源都报错、命中 0 条。
"""

import asyncio
import time

from app.core.logger_handler import logger

DEFAULT_TIMEOUT = 300.0


async def ensure_initialized(need_reranker: bool = False, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """
    触发并等待后台初始化完成

    :param need_reranker: 是否等待重排序模型（要加载 torch，明显更慢）
    :param timeout: 单阶段超时秒数
    :return: {"elapsed", "reranker_ready"} 便于调用方记录
    """
    from app.core.background_init import init_manager

    start = time.time()
    await init_manager.start()

    for name, event in (
        ("models_ready", init_manager.models_ready),
        ("note_service_ready", init_manager.note_service_ready),
    ):
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            logger.info(f"【评测引导】{name} 就绪，累计 {time.time() - start:.1f}s")
        except TimeoutError:
            raise RuntimeError(f"【评测引导】等待 {name} 超时（{timeout}s），评测无法继续")

    if need_reranker:
        try:
            await asyncio.wait_for(init_manager.reranker_ready.wait(), timeout=timeout)
        except TimeoutError:
            logger.warning("【评测引导】重排序模型未就绪，检索质量可能低于线上")

    return {
        "elapsed": round(time.time() - start, 1),
        "reranker_ready": init_manager.reranker_ready.is_set(),
    }


async def preflight_search(user_id: str, query: str = "工作记忆 缓存 预算超支") -> dict:
    """
    检索链路**预检**：确认 `search_unified` 真的能跑通并返回结果。

    🔴 **为什么必须有这个**：2026-10-21 踩过一次 ——
    标定脚本启动了 26 分钟的长跑，而运行中的进程 import 的是**半成品模块**
    （`merge_sources` 已引用 `NOTE_DISTANCE_CEILING`、常量尚未定义），
    于是 `search_unified` 全程抛 `NameError: name 'NOTE_DISTANCE_CEILING' is not defined`。
    表面现象只是日志里一片「统一知识检索失败」，Agent 拿到的是工具错误信息、
    被迫反复换词 —— **产出的是被污染的距离数据，却没有任何一层报警**。

    教训：**长跑任务启动前必须验证运行时**，不能靠「代码看着对」。
    预检放在 `ensure_initialized` 之后，成本约 1~2 秒（检索一次），
    却能把「跑 26 分钟拿到废数据」变成「启动即失败」。

    :param user_id: 评测账号（`eval.corpus_spec.EVAL_USER_ID`）
    :param query: 预检用的检索词
    :return: {"ok", "count", "reason"}
    :raises RuntimeError: 预检失败（检索链路不可用）—— 宁可启动失败也不要产出废数据
    """
    from app.rag.knowledge_search import search_unified

    try:
        items = await search_unified(user_id, query, top_k=5)
    except Exception as exc:  # noqa: BLE001 —— 预检要把任何异常都变成明确的失败
        raise RuntimeError(
            f"【评测引导】检索链路预检失败：{type(exc).__name__}: {exc} —— "
            f"检索不可用，继续跑只会产出被污染的评测数据，请勿继续。"
        ) from exc

    if not items:
        raise RuntimeError(
            f"【评测引导】检索链路预检失败：查询「{query}」返回 0 条 —— "
            f"检索链路不可用，继续跑只会产出被污染的评测数据，请勿继续。"
        )

    return {"ok": True, "count": len(items), "reason": ""}
