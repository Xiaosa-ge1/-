"""
评测前置检查：内存 / 裁判额度 / 依赖服务

为什么需要它（2026-10-05 实测教训，加起来白跑一个多小时）：
    ① **内存不足** → 加载 reranker 时崩：原生路径报 `OSError 1455 页面文件太小`，
       走 `CrossEncoder` 则被 C++ 层吞成 **Segmentation fault (139)**（同一种病两种死法）。
       实测物理可用 2.0GB / commit 可用 4.2GB 时必崩；加载 2.27GB 模型峰值要 6~8GB commit。
    ② **裁判额度耗尽** → 99 条跑完才发现 L3 全是废数据（实测 111 次 `402 Insufficient Balance`，
       片段口径只判了 49/99）。⚠️ `probe_quota` **只探 CHAT**，而裁判走的是**另一个端点**
       （CHAT @ maas 网关 / JUDGE @ DeepSeek 官方）→ **探到 200 不代表裁判有额度**，
       必须**单独真实打一发**。
    ③ **MySQL / Redis 没起** → 初始化阶段就失败（`start_rag.bat` 不管 MySQL）。

用法：
    python -m eval.precheck              # 人肉跑（打印明细 + 退出码）
    from eval.precheck import run_precheck  # run_eval 启动时调用

退出码：0 全过 / 2 内存不足 / 3 裁判不可用 / 4 依赖服务缺失 / 5 多项失败
"""

from __future__ import annotations

import argparse
import ctypes
import os
import socket
import sys

import httpx
from dotenv import load_dotenv

load_dotenv()

# --- 阈值（均来自 10-05 实测，见模块 docstring）---
MIN_AVAIL_PHYS_GB = 3.5
MIN_AVAIL_COMMIT_GB = 6.0

# 依赖服务端口：MySQL 必须自起，Redis 由 start_rag.bat 带起
REQUIRED_PORTS = {"MySQL": 3306, "Redis": 6379}

_GIB = 2 ** 30


class _MemoryStatusEx(ctypes.Structure):
    """Windows `GlobalMemoryStatusEx` 的结构体（本环境 wmic / PowerShell 均不可用）"""

    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def read_memory() -> dict | None:
    """
    读系统内存实况（Windows）。

    :return: {avail_phys_gb, avail_commit_gb, load_pct}；非 Windows 或取数失败返回 None
    """
    if sys.platform != "win32":
        return None
    try:
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
    except Exception:
        return None
    return {
        "avail_phys_gb": status.ullAvailPhys / _GIB,
        "avail_commit_gb": status.ullAvailPageFile / _GIB,
        "load_pct": status.dwMemoryLoad,
    }


def judge_memory(mem: dict | None) -> tuple[bool, str]:
    """
    判定内存是否够跑（纯函数，便于单测）。

    ⚠️ 两个阈值都要满足：物理不够 → 换页抖动；**commit 不够 → 直接崩**。
    """
    if mem is None:
        return True, "非 Windows 或取数失败，跳过内存检查（不阻塞）"
    phys_ok = mem["avail_phys_gb"] >= MIN_AVAIL_PHYS_GB
    commit_ok = mem["avail_commit_gb"] >= MIN_AVAIL_COMMIT_GB
    detail = (
        f"物理可用 {mem['avail_phys_gb']:.1f}GB（需 >= {MIN_AVAIL_PHYS_GB}）"
        f" · commit 可用 {mem['avail_commit_gb']:.1f}GB（需 >= {MIN_AVAIL_COMMIT_GB}）"
        f" · 负载 {mem['load_pct']}%"
    )
    return (phys_ok and commit_ok), detail


def probe_port(port: int, host: str = "127.0.0.1", timeout: float = 1.5) -> bool:
    """探测本机端口是否在监听"""
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def check_services(ports: dict[str, int] | None = None) -> tuple[bool, str]:
    """检查依赖服务端口是否在监听"""
    ports = ports if ports is not None else REQUIRED_PORTS
    missing = [name for name, port in ports.items() if not probe_port(port)]
    if missing:
        return False, f"未启动：{'、'.join(missing)}（MySQL 不会随 start_rag.bat 启动，需手动起）"
    return True, "、".join(f"{name}:{port}" for name, port in ports.items()) + " 均在监听"


def check_judge(timeout: float = 30.0) -> tuple[bool, str]:
    """
    真实打一发裁判请求（**不能复用 probe_quota** —— 它只探 CHAT）。

    判据：HTTP 200 = 可用；402/403 = 额度问题；其他 = 配置 / 网络问题。
    """
    from eval.probe_quota import probe_model

    base_url = os.getenv("JUDGE_BASE_URL", "")
    api_key = os.getenv("JUDGE_API_KEY", "")
    model = os.getenv("JUDGE_MODEL", "")
    if not (base_url and api_key and model):
        return False, "缺少 JUDGE_BASE_URL / JUDGE_API_KEY / JUDGE_MODEL 配置"

    with httpx.Client(timeout=timeout) as client:
        code, detail = probe_model(client, base_url, api_key, model)

    if code == 200:
        return True, f"{model} 可用（HTTP 200）"
    if code in (402, 403):
        return False, f"🔴 额度耗尽（HTTP {code}）：{detail} → 充值后再跑，否则 L3 全是废数据"
    return False, f"不可用（HTTP {code}）：{detail}"


def run_precheck(
    skip_judge: bool = False, skip_memory: bool = False, verbose: bool = True
) -> dict:
    """
    跑完整前置检查。

    :param skip_judge: 跳过裁判探活（不跑裁判的场景）
    :param skip_memory: 跳过内存检查。🔴 **`--rejudge` 必须跳过** ——
        复算复用已有轨迹、`ensure_initialized(need_reranker=False)` **不加载重排器**，
        而下面的内存阈值是**按加载 2.27GB reranker 标定的**，对复算是误拦。
    :param verbose: 是否打印明细
    :return: {"ok": bool, "checks": [{"name", "ok", "detail"}], "failed": [name, ...]}
    """
    svc_ok, svc_detail = check_services()

    if skip_memory:
        mem_check = {"name": "内存", "ok": True, "detail": "已跳过（复算不加载重排器）"}
    else:
        mem_ok, mem_detail = judge_memory(read_memory())
        mem_check = {"name": "内存", "ok": mem_ok, "detail": mem_detail}

    checks = [mem_check, {"name": "依赖服务", "ok": svc_ok, "detail": svc_detail}]

    if skip_judge:
        checks.append({"name": "裁判额度", "ok": True, "detail": "已跳过（--skip-judge）"})
    else:
        judge_ok, judge_detail = check_judge()
        checks.append({"name": "裁判额度", "ok": judge_ok, "detail": judge_detail})

    failed = [c["name"] for c in checks if not c["ok"]]

    if verbose:
        print("=" * 60)
        print("评测前置检查")
        print("=" * 60)
        for c in checks:
            print(f"  {'✅' if c['ok'] else '🔴'} {c['name']:<8} {c['detail']}")
        print()
        if failed:
            print(f"🔴 未通过：{'、'.join(failed)} → 禁止开跑（先修再跑，否则白跑）")
        else:
            print("✅ 全部通过，可以开跑")

    return {"ok": not failed, "checks": checks, "failed": failed}


def main() -> int:
    parser = argparse.ArgumentParser(description="评测前置检查（内存 / 裁判额度 / 依赖服务）")
    parser.add_argument("--skip-judge", action="store_true", help="跳过裁判探活（不跑裁判的场景）")
    parser.add_argument(
        "--skip-memory",
        action="store_true",
        help="跳过内存检查（复算等不加载重排器的场景）",
    )
    args = parser.parse_args()

    result = run_precheck(skip_judge=args.skip_judge, skip_memory=args.skip_memory)
    if result["ok"]:
        return 0
    if result["failed"] == ["内存"]:
        return 2
    if result["failed"] == ["裁判额度"]:
        return 3
    if result["failed"] == ["依赖服务"]:
        return 4
    return 5


if __name__ == "__main__":
    sys.exit(main())
