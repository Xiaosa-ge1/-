#!/usr/bin/env python3
"""云笔迹 · 桌面启动器

双击运行（或 `python launcher.py`）后会：

  1. 找一个空闲端口（不占 8000，避免和你正在跑的后端冲突）
  2. 在同进程后台启动 FastAPI，由它托管 `front/dist`
  3. 打开一个独立窗口（装了 pywebview）或系统浏览器（没装时自动降级）

与 `start_rag.bat` 的分工
-------------------------
| | start_rag.bat | launcher.py |
|---|---|---|
| 用途 | **开发** | **使用** |
| 进程数 | 3 个（Redis + 后端 + vite dev） | 1 个 |
| 前端 | vite dev server，改代码热更新 | 托管 dist，需先 build |
| 依赖 Node | 是 | 否 |

所以：**改前端用 bat，想完整用一下用这个。** 两者可以并存。

⚠️ 已知限制
  - 仍依赖本机 MySQL（迁 SQLite 之前绕不开）。MySQL 没起时会启动失败并给出提示。
  - Redis 缺失不影响启动，只是缓存和 JWT 黑名单退化为无。
"""

from __future__ import annotations

import argparse
import logging
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND_DIR = ROOT / "backend"
DIST_DIR = ROOT / "front" / "dist"
LOG_DIR = BACKEND_DIR / "logs"

APP_TITLE = "云笔迹 · RAGNotebook"
DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 840

logger = logging.getLogger("launcher")


# --------------------------------------------------------------------------
# 基础设施
# --------------------------------------------------------------------------


def setup_logging() -> None:
    """同时写文件和控制台

    ⚠️ 用 pythonw.exe 启动时 `sys.stdout is None`，
    直接建 StreamHandler 会在启动瞬间抛异常 ⇒ 必须判空。
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.FileHandler(LOG_DIR / "launcher.log", encoding="utf-8"),
    ]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
        force=True,
    )


def find_free_port() -> int:
    """向系统要一个当前空闲的端口

    绑 0 让内核分配，拿到后立刻释放。释放到真正监听之间有极小的竞态窗口，
    本机单用户场景下可以忽略；真撞上了 uvicorn 会报 EADDRINUSE，重跑即可。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


# --------------------------------------------------------------------------
# 后端进程内启动
# --------------------------------------------------------------------------


def start_server(port: int):
    """在后台线程里跑 uvicorn

    :return: (server, thread, error_box)
        error_box 用来接住线程里的异常 —— uvicorn 起不来时线程会静默结束，
        不接住的话主流程只能看到一个「就绪超时」，排查不到根因。

    🔴 `install_signal_handlers` 必须置空：Python 只允许主线程注册信号处理器，
       在子线程里调 `signal.signal()` 会抛 `ValueError: signal only works in main thread`。
    """
    os.chdir(BACKEND_DIR)
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))

    import uvicorn

    from main import app  # noqa: PLC0415  —— 必须在 chdir 之后导入，load_dotenv 才能找到 backend/.env

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="info",
        access_log=False,
        # 日志交给 root logger，避免它自己再配一套 handler 造成重复输出
        log_config=None,
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    error_box: dict[str, BaseException] = {}

    def _run() -> None:
        try:
            server.run()
        except BaseException as exc:  # noqa: BLE001 —— 要把所有异常都带回去
            error_box["exc"] = exc
            logger.error("uvicorn 线程异常退出: %s", exc, exc_info=True)

    thread = threading.Thread(target=_run, name="uvicorn", daemon=True)
    thread.start()
    return server, thread, error_box


def wait_until_ready(port: int, thread: threading.Thread, timeout: float = 90.0) -> bool:
    """轮询 /health/live 判断服务是否真的起来了

    用 live 而不是 ready：`/health/ready` 要求 MySQL 和 Redis 同时可达
    （`app/router/health.py:25-35`），开发机没开 Redis 时会一直 503，
    拿它判断会把「服务正常」误判成「启动失败」。
    """
    url = f"http://127.0.0.1:{port}/health/live"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not thread.is_alive():
            return False
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:  # noqa: BLE001 —— 连接被拒/超时都属于「还没起来」
            pass
        time.sleep(0.3)
    return False


def explain_failure(error_box: dict[str, BaseException]) -> str:
    """把启动失败翻译成能照做的提示"""
    exc = error_box.get("exc")
    text = f"{type(exc).__name__}: {exc}" if exc else ""

    if any(k in text for k in ("Can't connect to MySQL", "2003", "Connect call failed", "ConnectionRefused")):
        return (
            "连不上 MySQL。请确认本机 MySQL 已启动，且 backend/.env 里的\n"
            "  MYSQL_HOST / MYSQL_PORT / MYSQL_USER / MYSQL_PASSWORD 正确。"
        )
    if "Access denied" in text:
        return "MySQL 账号或密码不对，请检查 backend/.env 里的 MYSQL_USER / MYSQL_PASSWORD。"
    if "Unknown database" in text:
        return "MySQL 里没有 backend/.env 中 MYSQL_DATABASE 指定的库，请先建库。"
    if exc:
        return f"后端启动失败：{text}\n完整堆栈见 backend/logs/launcher.log"
    return "后端在限时内没有就绪，但也没有抛出异常。请查看 backend/logs/launcher.log。"


# --------------------------------------------------------------------------
# 界面
# --------------------------------------------------------------------------


def open_window(url: str, prefer_browser: bool) -> str:
    """打开界面，返回实际使用的模式（"webview" / "browser"）

    :return: "webview" 表示调用会**阻塞**到窗口关闭；"browser" 立即返回
    """
    if not prefer_browser:
        try:
            import webview  # noqa: PLC0415
        except ImportError:
            logger.info("未安装 pywebview，改用系统浏览器。想要独立窗口：pip install pywebview")
        else:
            webview.create_window(
                APP_TITLE,
                url,
                width=DEFAULT_WIDTH,
                height=DEFAULT_HEIGHT,
                min_size=(960, 640),
            )
            webview.start()
            return "webview"

    webbrowser.open(url)
    return "browser"


def block_until_interrupted(thread: threading.Thread) -> None:
    """无窗口时阻塞住，直到服务退出或用户 Ctrl+C

    用 join 轮询而不是 sleep 死循环：服务挂了要能立刻感知并退出，
    否则会留下一个「窗口关不掉」的僵尸进程。
    """
    try:
        while thread.is_alive():
            thread.join(0.5)
    except KeyboardInterrupt:
        logger.info("收到 Ctrl+C，准备退出")


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="云笔迹桌面启动器：单进程启动后端并托管前端",
    )
    parser.add_argument("--port", type=int, default=0, help="指定端口，默认自动挑一个空闲的")
    parser.add_argument("--browser", action="store_true", help="强制用系统浏览器，不开独立窗口")
    parser.add_argument("--no-window", action="store_true", help="只起服务，不打开任何界面")
    parser.add_argument("--timeout", type=float, default=90.0, help="等待后端就绪的秒数")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    setup_logging()

    if not (BACKEND_DIR / "main.py").is_file():
        logger.error("找不到 backend/main.py，launcher.py 必须放在项目根目录")
        return 2

    if not (DIST_DIR / "index.html").is_file():
        logger.error(
            "找不到 front/dist/index.html。\n"
            "  请先在 front/ 下执行：npm run build\n"
            "  （开发期改前端请直接用 start_rag.bat 起 vite dev server）"
        )
        return 2

    port = args.port or find_free_port()
    if port_in_use(port):
        logger.error("端口 %s 已被占用，请换一个或省略 --port 让程序自动挑选", port)
        return 2

    url = f"http://127.0.0.1:{port}"
    logger.info("启动中… 端口 %s", port)

    server, thread, error_box = start_server(port)

    if not wait_until_ready(port, thread, timeout=args.timeout):
        server.should_exit = True
        logger.error(explain_failure(error_box))
        return 1

    logger.info("后端就绪：%s", url)

    try:
        if args.no_window:
            logger.info("已按 --no-window 跳过界面。按 Ctrl+C 退出。")
            block_until_interrupted(thread)
        elif open_window(url, prefer_browser=args.browser) == "browser":
            logger.info("已在浏览器打开 %s。关闭本窗口（或 Ctrl+C）即停止服务。", url)
            block_until_interrupted(thread)
    finally:
        server.should_exit = True
        thread.join(5.0)
        logger.info("已停止")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
