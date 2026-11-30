import os
import sys
import time

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.staticfiles import StaticFiles

from app.core.background_init import init_manager
from app.core.failed_response_register import register_exception_handlers
from app.core.logger_handler import logger
from app.core.memory_audit import memory_audit_scheduler
from app.core.plan_reminder import reminder_scheduler
from app.db.db_config import init_db, seed_test_user
from app.db.redis_config import close_redis, connect_redis
from app.router.chat import chat_router
from app.router.health import health_router
from app.router.browser_router import browser_router
from app.router.knowledge_router import knowledge_router
from app.router.memory_router import memory_router
from app.router.model_config_router import model_config_router
from app.router.note_media_router import note_media_router
from app.router.note_router import note_router
from app.router.note_template_router import note_template_router
from app.router.review_router import review_router
from app.router.skill_router import skill_router
from app.router.user import file_router, user_router
from app.services.database_session_manager import init_database_session_manager
from app.services.mcp_server_manager import mcp_server_manager
from app.utils.paths import MEDIA_ROOT, ensure_dir

# 加载环境变量
load_dotenv()

app = FastAPI(
    # 填了title/version，/docs 与导出的 OpenAPI 才是本项目而不是默认的 "FastAPI 0.1.0"
    # （此前未设置，导致导出的 openapi.json 看起来像官方模板，掩盖了它内容过期的事实）
    title="云笔迹 RAGNotebook",
    version="0.1.0",
)

# 限流目前只挂在具体路由上（`Depends(rate_limit(...))`），没有全局中间件。
# 调试阶段可以用 RATE_LIMIT_ENABLED=false 一键关掉所有限流。

@app.middleware("http")
async def add_process_time_header(request: Request, call_next):
    start_time = time.time()
    response = await call_next(request)
    process_time = time.time() - start_time
    response.headers["X-Process-Time"] = str(round(process_time, 4))
    return response

# 集成API路由
app.include_router(chat_router)
app.include_router(browser_router)
app.include_router(knowledge_router)
app.include_router(health_router)
app.include_router(user_router)
app.include_router(file_router)
app.include_router(note_router)
# 附件上传/解析：必须在 note_router 之后注册 —— 它有 `GET /note/{note_id}`，
# 虽然路径不冲突（这里是 POST 且多一层），但顺序一致能少一类踩坑
app.include_router(note_media_router)
app.include_router(note_template_router)
app.include_router(review_router)
app.include_router(memory_router)
app.include_router(model_config_router)
app.include_router(skill_router)




app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], # 允许访问的源
    allow_credentials=True, # 允许携带cookie
    allow_methods=["*"], # 允许的请求方法
    allow_headers=["*"], # 允许的请求头
)

# 挂载媒体文件目录（头像、笔记插图与附件）
# 🔴 目录只从 app.utils.paths 取：这里、user.py、note_media_router.py 此前各算一遍，
#    层级或打包形态一变三处就分叉，表现为「传上去了但打不开」
app.mount("/media", StaticFiles(directory=ensure_dir(MEDIA_ROOT)), name="media")

# 注册异常处理函数
register_exception_handlers(app)


# ---------------------------------------------------------------
# 前端静态托管（启动器 / 打包形态）
#
# 🔴 必须注册在所有 API 路由之后：mount("/") 是 catch-all，
#    放在前面会把 /chat/* /note/* /media/* 一起吃掉。
# 🔴 dist 不存在时（开发期未构建）不报错，退回到旧的 root 行为。
# ---------------------------------------------------------------


def _resolve_dist_dir() -> str | None:
    """定位 front/dist

    :return: 含 index.html 的目录；找不到返回 None

    PyInstaller 打包后资源解压在 sys._MEIPASS；源码运行时在项目根 front/dist。
    两种形态都要能找到，否则打包后就是一片白屏。
    """
    if getattr(sys, "frozen", False):
        candidates = [os.path.join(sys._MEIPASS, "dist")]  # type: ignore[attr-defined]
    else:
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        candidates = [os.path.join(project_root, "front", "dist")]

    for path in candidates:
        if os.path.isfile(os.path.join(path, "index.html")):
            return path
    return None


class SPAStaticFiles(StaticFiles):
    """静态文件 + 前端路由回退

    前端用 BrowserRouter，用户直接在地址栏访问 /notes/123 时服务端并没有这个文件，
    需要回退到 index.html 交给前端路由。

    ⚠️ **只对无扩展名的路径回退**：否则 /assets/index-xxx.js 丢失时会返回 HTML，
    浏览器按 JS 解析报 MIME 错误 —— 比直接 404 更难排查。
    """

    async def get_response(self, path, scope):
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code == 404 and "." not in path.rsplit("/", 1)[-1]:
                response = await super().get_response("index.html", scope)
            else:
                raise

        # 🔴 HTML 必须禁缓存（2026-11-06 实测踩坑）：
        # 桌面壳走 pywebview/WebView2，它把 index.html 存进磁盘缓存。
        # 重新 build 后 assets 的 hash 变了，但壳里还拿着旧 index.html，
        # 于是加载的仍是旧资源 —— 表现就是「代码改了、界面没变」，
        # 本轮为此白排查一次。
        # assets 文件名带 hash，撞不了名，不需要禁缓存。
        if "text/html" in (response.headers.get("content-type") or ""):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response


_dist_dir = _resolve_dist_dir()
if _dist_dir:
    logger.info(f"前端静态托管已启用：{_dist_dir}")
    app.mount("/", SPAStaticFiles(directory=_dist_dir, html=True), name="spa")
else:
    logger.info("未找到 front/dist，跳过前端托管（开发期请用 vite dev server）")

    @app.get("/")
    async def root():
        return {
            "message": "Hello World",
            "hint": "front/dist 不存在，先在 front/ 下执行 npm run build",
        }


@app.on_event("startup")
async def startup_event():
    """应用启动时初始化会话管理器"""
    # 初始化数据库表结构（自动创建/迁移）
    await init_db()
    logger.info("数据库表结构初始化完成")

    # 确保测试用户存在
    await seed_test_user()

    # 使用数据库版本的会话管理器
    await init_database_session_manager()
    logger.info("数据库会话管理器初始化完成")

    # 连接Redis
    await connect_redis()
    logger.info("Redis连接初始化完成")

    # 检查并重排序模型（在后台异步加载）
    await init_manager.start()
    logger.info("部分资源正在初始化（模型加载、ChromaDB初始化等将在后台继续加载）")

    # 记忆审计：启动时一次 + 之后按 MEMORY_AUDIT_INTERVAL_HOURS 周期触发。
    # 放在 init_db 之后，否则表还没建；start() 内部是后台任务，不阻塞启动。
    await memory_audit_scheduler.start()

    # 计划闹钟 + 回顾提醒：同样是进程内 asyncio 循环。
    # 10 秒后才开始扫，避开启动瞬间和模型/Chroma 初始化抢资源。
    await reminder_scheduler.start()

    # 浏览器 MCP 服务：同样只排后台任务。首次要 npx 下载包，几十秒才就绪，
    # 不能让整个应用等它；就绪前网页工具不出现，就绪后下一轮对话自动可用。
    await mcp_server_manager.start()

@app.on_event("shutdown")
async def shutdown_event():
    """应用关闭时清理资源"""
    # 先停浏览器服务：它是个 Node 进程树（npx → node → chromium），
    # 不主动杀会留下孤儿浏览器一直占内存
    await mcp_server_manager.stop()
    # 停掉审计循环（进程内任务，不取消会在引擎 dispose 后再碰数据库）
    await memory_audit_scheduler.stop()
    # 同理：先停提醒循环，否则它可能在引擎 dispose 后再查计划表
    await reminder_scheduler.stop()

    # 关闭 Redis 连接
    await close_redis()
    logger.info("Redis连接已关闭")

    # 关闭 SQLAlchemy 引擎（释放 aiomysql 连接池，避免 GC 时事件循环已关闭）
    from app.db.db_config import async_engine
    await async_engine.dispose()
    logger.info("数据库引擎已关闭")
