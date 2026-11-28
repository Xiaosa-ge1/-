#!/usr/bin/env python3
"""云笔迹 · 桌面启动器

双击运行（或 `python launcher.py`）后会：

  1. 找一个空闲端口（不占 8000，避免和你正在跑的后端冲突）
  2. 在同进程后台启动 FastAPI，由它托管 `front/dist`
  3. 打开一个独立窗口（装了 pywebview）或系统浏览器（没装时自动降级）
  4. 独立窗口模式下静默启动常驻语音监听（托盘显示状态，不抢焦点）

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
  - Redis 不再要求你手动开：启动时会先探 `REDIS_PORT`，没在跑就自动拉起本机
    `redis-server.exe`（目录可用 `REDIS_HOME` 覆盖）；找不到或起不来时仍可运行，
    只是缓存与 JWT 黑名单降级为无。
  - 常驻语音监听只在独立窗口（pywebview）模式下开，因为 token 要走 `js_api`
    从页面推过来。`--no-voice` 或 `VOICE_ENABLED=0` 可关；语音层启动失败一律降级，
    不影响笔记本身。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import socket
import subprocess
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
# Redis
# --------------------------------------------------------------------------

#: 已知的 Redis 安装目录，按顺序找。第一个来自 start_rag.bat 的既有约定。
REDIS_DIR_CANDIDATES = (
    Path(r"E:\Redis-7.4.3-Windows-x64-msys2\Redis-7.4.3-Windows-x64-msys2"),
    Path(r"C:\Redis"),
    Path(r"D:\Redis"),
)


def read_backend_env() -> dict[str, str]:
    """读 `backend/.env` 的键值对（只为取 Redis 配置，不额外引入 dotenv 依赖）"""
    env_path = BACKEND_DIR / ".env"
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values

    for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def find_redis_server() -> tuple[Path, Path | None] | None:
    """找 `redis-server.exe`，返回 (可执行文件, 配置文件或 None)"""
    dirs: list[Path] = []
    for env_key in ("REDIS_HOME", "REDIS_DIR"):
        raw = os.getenv(env_key)
        if raw:
            dirs.append(Path(raw))
    dirs.extend(REDIS_DIR_CANDIDATES)

    for directory in dirs:
        exe = directory / "redis-server.exe"
        if exe.is_file():
            conf = directory / "redis.conf"
            return exe, (conf if conf.is_file() else None)

    found = shutil.which("redis-server")
    return (Path(found), None) if found else None


def ensure_redis() -> str:
    """确保本机 Redis 在跑。

    :return: "running" 本来就在 / "started" 本次拉起 / "skipped" 非本机 / "failed" 起不来

    🔴 为什么让启动器来起：双击快捷方式时没人会记得先开 Redis，而缺了它
       每个请求都会打一条「黑名单检查失败」告警（鉴权降级、不报错），
       看起来像后端坏了。拉起它只是省一步手动操作，**不是新增硬依赖** ——
       找不到或起不来时照常启动后端。
    """
    env = read_backend_env()
    host = env.get("REDIS_HOST", "localhost")
    try:
        port = int(env.get("REDIS_PORT", "6379"))
    except ValueError:
        logger.warning("backend/.env 的 REDIS_PORT 不是数字，跳过 Redis 自启")
        return "skipped"

    if host not in ("localhost", "127.0.0.1", "::1"):
        logger.info("Redis 指向 %s（非本机），不自动启动", host)
        return "skipped"

    if port_in_use(port):
        logger.info("Redis 已在运行（端口 %s）", port)
        return "running"

    found = find_redis_server()
    if found is None:
        logger.warning(
            "Redis 未运行，也没找到 redis-server.exe —— 缓存与 JWT 黑名单将降级。"
            "可用 REDIS_HOME 指定安装目录。"
        )
        return "failed"

    exe, conf = found
    # 🔴 msys2 版 redis-server 不认 Windows 绝对路径：传 `E:\...\redis.conf`
    # 会被拼成 `<根>/E:/.../redis.conf` 并报 can't open config file。
    # 必须 cwd 到它自己的目录、只给文件名 —— start_rag.bat 也是这么做的。
    cmd = [str(exe)] + ([conf.name] if conf else [])
    # DETACHED_PROCESS：Redis 不挂在启动器的控制台/进程组下，
    # 这样关掉应用不会把它一起带走（它是常驻服务，下次启动直接复用）。
    if sys.platform == "win32":
        creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        creationflags = 0

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        # 子进程留着自己的句柄，父进程这边 close 掉即可
        with open(LOG_DIR / "redis.log", "ab") as log_file:
            subprocess.Popen(
                cmd,
                cwd=str(exe.parent),
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )
    except OSError as exc:
        logger.warning("启动 Redis 失败：%s", exc)
        return "failed"

    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if port_in_use(port):
            logger.info("Redis 已启动：%s（端口 %s）", exe.parent, port)
            return "started"
        time.sleep(0.2)

    logger.warning("Redis 启动后 10 秒内端口 %s 仍未就绪，继续启动后端（黑名单降级）", port)
    return "failed"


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


def start_voice(port: int) -> tuple[object | None, object | None, object | None]:
    """静默启动原生常驻语音层，返回 (js_api, tray, listener)。

    三层都在启动器进程里跑，不依赖 WebView2 页面 —— 窗口最小化、焦点在别的
    软件、页面被节流，会话都不受影响。任何一层起不来都只降级并记日志。
    """
    try:
        from voice.ack import ACK_TEXTS  # noqa: PLC0415
        from voice.bridge import VoiceBridge  # noqa: PLC0415
        from voice.config import VoiceConfig  # noqa: PLC0415
        from voice.recorder import VoiceRecorder  # noqa: PLC0415
        from voice.session import VoiceSession  # noqa: PLC0415
        from voice.tray import TrayIcon  # noqa: PLC0415
        from voice.wake_listener import WakeListener  # noqa: PLC0415

        config = VoiceConfig()
        if not config.enabled:
            logger.info("VOICE_ENABLED=0，跳过常驻语音监听")
            return None, None, None

        # 托盘左键 = 中止当前这一轮（思考中）或结束会话（在听）。
        # 思考期间麦克风是关的，喊不停，必须有一个「点一下」的出口。
        session_ref: dict[str, object] = {}

        def _on_tray_click() -> None:
            current = session_ref.get("session")
            if current is not None:
                current.cancel()  # type: ignore[attr-defined]

        tray = TrayIcon(on_click=_on_tray_click)
        tray.start()
        listener = WakeListener(f"http://127.0.0.1:{port}", config, tray=tray)
        # 本地记录（优化阶段）：指标 + 转写 + 提问音频，全在 backend/logs/voice/
        recorder = VoiceRecorder.from_config(config)
        if recorder.enabled:
            # 清理旧日期目录可能要遍历几千个文件，不能挡住启动
            threading.Thread(target=recorder.prune, name="voice-record-prune", daemon=True).start()
        # 会话层后挂（它需要 listener，listener 又要把两个回调交给它）
        session = VoiceSession(listener, recorder=recorder)
        session_ref["session"] = session
        listener.set_callbacks(on_wake=session.on_wake, on_utterance=session.handle_utterance)
        # 断网时留下的提问由 worker 线程定期补传
        listener.set_retry_hook(session.retry_pending)
        listener.start()
        # 后台预生成应答短句（「好的，正在找笔记」等 9 条）并落盘缓存：
        # 之后每轮播出零网络、零模型成本。只有第一次启动需要联网合成。
        if config.ack_enabled:
            threading.Thread(
                target=session.speaker.prepare_phrases,
                args=(ACK_TEXTS,),
                name="voice-ack-prepare",
                daemon=True,
            ).start()
        logger.info("常驻语音监听已启动（唤醒词「小薇小薇」，会话与播报已接线）")
        return VoiceBridge(listener, session), tray, listener
    except Exception as exc:  # noqa: BLE001 —— 语音是附加能力，绝不能拖垮启动器
        logger.warning("语音层启动失败，已跳过：%s", exc)
        return None, None, None


def stop_voice(voice_layer: tuple[object | None, object | None, object | None]) -> None:
    _, tray, listener = voice_layer
    if listener is not None:
        listener.stop()  # type: ignore[attr-defined]
    if tray is not None:
        tray.stop()  # type: ignore[attr-defined]


def attach_voice_window(voice_layer: tuple[object | None, object | None, object | None], window) -> None:
    """把语音回合回推到页面 —— 唤醒发起的对话要直接出现在 AI 对话页。

    原生侧拿不到前端 state，只能用 `evaluate_js` 投递一个事件；页面在
    `voiceBridge.ts` 里挂了 `window.__ragVoiceEvent` 接住。窗口不在前台、
    页面被节流都不影响投递（这条通道不依赖定时器）。
    """
    bridge = voice_layer[0] if voice_layer else None
    tray = voice_layer[1] if voice_layer else None

    # 计划闹钟 / 回顾提醒（2026-11-27）：后端调度器通过 notifier 直接调这里。
    # 🔴 放在语音判断之前：VOICE_ENABLED=0 时提醒照样要响，只是没有托盘气泡。
    if window is not None:
        from app.core.notifier import register_sink  # noqa: PLC0415

        def reminder_sink(payload: dict) -> None:
            is_plan = payload.get("kind") == "plan"
            if tray is not None:
                tray.show_balloon(  # type: ignore[attr-defined]
                    "计划到点" if is_plan else "该回顾一下了",
                    payload.get("title") or "",
                )
            data = json.dumps({"type": "reminder", **payload}, ensure_ascii=False)
            try:
                window.evaluate_js(f"window.__ragReminder && window.__ragReminder({data})")
            except Exception:  # noqa: BLE001 - 窗口已关，气泡已经弹过就够了
                pass

        register_sink(reminder_sink)

    session = getattr(bridge, "session", None)
    if session is None or window is None:
        return

    def sink(kind: str, payload: dict) -> None:
        data = json.dumps({"kind": kind, **payload}, ensure_ascii=False)
        window.evaluate_js(f"window.__ragVoiceEvent && window.__ragVoiceEvent({data})")

    session.set_event_sink(sink)
    # 状态变化也走同一条通道：页面浮层从「1.5 秒轮询」改成「一变就到」
    listener = getattr(bridge, "listener", None)
    if listener is not None:
        listener.set_state_hook(session.notify_state)
    logger.info("语音回合与状态已接通页面回推")


def attach_browser(window, port: int) -> None:
    """把浏览器视图控制器注册给后端，并绑定主窗口。

    内嵌版需要主窗口对象（要把视图挂成它的子窗体），所以只能在窗口创建后接，
    不能像上一版那样提前注册一个闭包。`--browser` 模式下不调用，接口返回 unsupported。
    """
    try:
        from browser_window import create_controller  # noqa: PLC0415

        from app.core.browser_host import set_browser_controller  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001 —— 缺 pywebview 时整个功能不可用，不影响主流程
        logger.info("内置浏览器不可用：%s", exc)
        return
    controller = create_controller(port)
    controller.attach(window)
    # 🔴 关闭主窗口时必须先把子窗体拆掉：实测不拆的话 webview.start() 不返回，
    #    进程会挂在后台（只剩主窗口时是正常退出的）。
    try:
        window.events.closing += lambda: controller.shutdown()
    except Exception:  # noqa: BLE001 —— 事件接不上顶多多一个残留进程，不该拦住启动
        logger.warning("浏览器视图关闭钩子接线失败", exc_info=True)
    set_browser_controller(controller)
    logger.info("内置浏览器已就绪（内嵌视图）")


def open_window(url: str, prefer_browser: bool, js_api=None, on_window=None) -> str:
    """打开界面，返回实际使用的模式（"webview" / "browser"）

    :param on_window: 窗口创建后、进入消息循环前的回调（用来接语音回推）
    :return: "webview" 表示调用会**阻塞**到窗口关闭；"browser" 立即返回
    """
    if not prefer_browser:
        try:
            import webview  # noqa: PLC0415
        except ImportError:
            logger.info("未安装 pywebview，改用系统浏览器。想要独立窗口：pip install pywebview")
        else:
            window = webview.create_window(
                APP_TITLE,
                url,
                width=DEFAULT_WIDTH,
                height=DEFAULT_HEIGHT,
                min_size=(960, 640),
                js_api=js_api,
            )
            if on_window is not None:
                try:
                    on_window(window)
                except Exception:  # noqa: BLE001 —— 回推接不上不影响窗口本身
                    logger.warning("语音回推接线失败", exc_info=True)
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
    parser.add_argument("--no-voice", action="store_true", help="不启动常驻语音监听（也可用 VOICE_ENABLED=0）")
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

    # 先把 Redis 备好：缺了不会阻断启动，但每个请求都会刷一条降级告警
    ensure_redis()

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

    # 语音层只在独立窗口模式下有意义：token 靠 pywebview 的 js_api 从页面推过来
    voice_layer: tuple[object | None, object | None, object | None] = (None, None, None)
    if not args.browser and not args.no_window and not args.no_voice:
        voice_layer = start_voice(port)

    try:
        if args.no_window:
            logger.info("已按 --no-window 跳过界面。按 Ctrl+C 退出。")
            block_until_interrupted(thread)
        elif open_window(
            url,
            prefer_browser=args.browser,
            js_api=voice_layer[0],
            on_window=lambda window: (
                attach_browser(window, port),
                attach_voice_window(voice_layer, window),
            ),
        ) == "browser":
            logger.info("已在浏览器打开 %s。关闭本窗口（或 Ctrl+C）即停止服务。", url)
            block_until_interrupted(thread)
    finally:
        stop_voice(voice_layer)
        server.should_exit = True
        thread.join(5.0)
        logger.info("已停止")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
