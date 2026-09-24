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
