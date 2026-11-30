"""系统托盘状态图标（Windows 原生 Shell_NotifyIcon，零新增 pip 依赖）。

pywebview 没有托盘 API。这里直接用 ctypes 调 Win32 建一个隐藏窗口 + 托盘图标，
自己跑一条消息循环，全程不抢焦点、不弹窗、不 SetForegroundWindow。

状态含义（都是闪烁，不越「唤醒后只闪托盘」这条界）：
    idle      待唤醒，常亮
    listening 会话中 / 在听，慢闪
    thinking  请求处理中，快闪（批次 2 用）
    error     失败，常亮红
"""
from __future__ import annotations

import ctypes
import queue
import sys
import threading
from ctypes import wintypes

_WIN = sys.platform == "win32"

if _WIN:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.LoadIconW.restype = wintypes.HICON
    user32.RegisterClassW.argtypes = [ctypes.c_void_p]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.c_void_p]
    user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
    user32.SetTimer.argtypes = [wintypes.HWND, wintypes.WPARAM, wintypes.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = wintypes.WPARAM
    user32.KillTimer.argtypes = [wintypes.HWND, wintypes.WPARAM]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.c_void_p]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", ctypes.c_void_p),  # wintypes 在 3.12 没有 HCURSOR
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", ctypes.c_byte * 16),
            ("hBalloonIcon", wintypes.HICON),
        ]

    NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
    NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
    #: 气泡通知（2026-11-27）：计划闹钟与回顾提醒走这条，Windows 10+ 会进通知中心
    NIF_INFO = 0x10
    NIIF_INFO = 0x1
    WM_DESTROY, WM_TIMER, WM_LBUTTONUP = 0x2, 0x113, 0x202
    WM_APP_STATE, WM_APP_STOP, WM_TRAY, WM_APP_BALLOON = 0x8001, 0x8002, 0x8003, 0x8004
    TIMER_ID = 1
    CLASS_NAME = "RAGNotebookVoiceTray"

    # 系统预置图标，省掉生成 .ico 资源文件
    IDI_APPLICATION, IDI_ERROR, IDI_QUESTION, IDI_INFORMATION = 32512, 32513, 32515, 32516

    def _stock_icon(icon_id: int):
        return user32.LoadIconW(None, ctypes.cast(ctypes.c_void_p(icon_id), wintypes.LPCWSTR))


STATE_CODES = {"idle": 0, "listening": 1, "thinking": 2, "error": 3}
CODE_STATES = {v: k for k, v in STATE_CODES.items()}


class TrayIcon:
    """线程安全的状态图标。非 Windows 平台退化成只记日志的空实现。"""

    def __init__(self, on_click=None) -> None:
        self._on_click = on_click
        self._updates: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()
        self._balloons: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd = None
        self._state = "idle"
        self._tip = "云笔迹 · 待唤醒"
        self._tick_count = 0
        self._icons: dict[str, object] = {}

    def start(self) -> None:
        if not _WIN or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="voice-tray", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)

    def set_state(self, state: str, tip: str = "") -> None:
        if state not in STATE_CODES:
            return
        self._updates.put((state, tip or self._tip))
        if _WIN and self._hwnd:
            user32.PostMessageW(self._hwnd, WM_APP_STATE, STATE_CODES[state], 0)

    def stop(self) -> None:
        if _WIN and self._hwnd:
            user32.PostMessageW(self._hwnd, WM_APP_STOP, 0, 0)
        if self._thread is not None:
            self._thread.join(2.0)
            self._thread = None

    def show_balloon(self, title: str, text: str) -> None:
        """弹一条系统气泡通知（计划闹钟 / 回顾提醒）。

        线程安全：只往队列放，由托盘自己的消息循环去弹。
        `_hwnd` 还没建好（或非 Windows）就静默丢弃 ——
        提醒是锦上添花，不能因为它把调度循环或启动流程打挂。
        """
        if not _WIN or not self._hwnd:
            return
        self._balloons.put((title, text))
        user32.PostMessageW(self._hwnd, WM_APP_BALLOON, 0, 0)

    # ------------------------------------------------------------------
    # 以下全部在托盘自己的线程里跑
    # ------------------------------------------------------------------

    def _run(self) -> None:
        if not _WIN:
            self._ready.set()
            return
        try:
            self._setup()
        except Exception:  # noqa: BLE001 —— 托盘挂掉绝不能拖垮启动器
            self._ready.set()
            return
        self._ready.set()
        msg = wintypes.MSG()
        while True:
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self._teardown()

    def _setup(self) -> None:
        self._icons = {
            "idle": _stock_icon(IDI_APPLICATION),
            "listening": _stock_icon(IDI_INFORMATION),
            "thinking": _stock_icon(IDI_QUESTION),
            "error": _stock_icon(IDI_ERROR),
        }
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_cb = WNDPROC(self._proc)  # 保持引用，防 GC
        wc.hInstance = hinst
        wc.lpszClassName = CLASS_NAME
        user32.RegisterClassW(ctypes.byref(wc))
        # 不设 WS_VISIBLE：隐藏窗口，只用来收消息，永远不会抢焦点
        self._hwnd = user32.CreateWindowExW(0, CLASS_NAME, "", 0, 0, 0, 0, 0, None, None, hinst, None)
        self._notify(NIM_ADD, self._icons["idle"], self._tip)
        user32.SetTimer(self._hwnd, TIMER_ID, 300, None)

    def _notify(self, action: int, icon, tip: str) -> None:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = icon
        nid.szTip = tip[:127]
        shell32.Shell_NotifyIconW(action, ctypes.byref(nid))

    def _apply_state(self) -> None:
        try:
            self._state, self._tip = self._updates.get_nowait()
        except queue.Empty:
            pass
        self._tick()

    def _show_balloon(self) -> None:
        try:
            title, text = self._balloons.get_nowait()
        except queue.Empty:
            return
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_INFO | NIF_ICON | NIF_TIP
        nid.hIcon = self._icons.get(self._state) or self._icons.get("idle")
        nid.szTip = self._tip[:127]
        nid.szInfoTitle = (title or "云笔迹")[:63]
        nid.szInfo = (text or "")[:255]
        nid.dwInfoFlags = NIIF_INFO
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _tick(self) -> None:
        self._tick_count += 1
        state = self._state
        if state == "listening":
            highlight = (self._tick_count // 2) % 2 == 0
        elif state == "thinking":
            highlight = self._tick_count % 2 == 0
        else:
            highlight = True
        icon = self._icons[state] if highlight else self._icons["idle"]
        self._notify(NIM_MODIFY, icon, self._tip)

    def _teardown(self) -> None:
        if self._hwnd:
            user32.KillTimer(self._hwnd, TIMER_ID)
            self._notify(NIM_DELETE, self._icons.get("idle"), "")
            self._hwnd = None

    def _proc(self, hwnd, msg, wparam, lparam):  # noqa: ANN001
        if msg == WM_APP_STATE:
            self._apply_state()
            return 0
        if msg == WM_APP_BALLOON:
            self._show_balloon()
            return 0
        if msg == WM_APP_STOP:
            self._teardown()
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_TIMER and wparam == TIMER_ID:
            self._tick()
            return 0
        if msg == WM_TRAY and lparam == WM_LBUTTONUP and self._on_click:
            try:
                self._on_click()
            except Exception:  # noqa: BLE001
                pass
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
