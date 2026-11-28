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


def judge_memory(mem: dict | None, baseline_mem: dict | None = None) -> tuple[bool, str]:
    """
    判定内存是否够跑（纯函数，便于单测）。

    ⚠️ 两个阈值都要满足：物理不够 → 换页抖动；**commit 不够 → 直接崩**。

    🔴 **baseline_mem：修正「自身开销」造成的误判**（2026-10-15）

    现象：`run_eval` 反复报「物理可用 3.0GB < 需 3.5GB」拒绝启动，
    而同一时刻在另一个进程里测却是 3.78GB（多次采样稳定）。

    根因（实测定位）：`import langchain_text_splitters` 会连带拉入
    **1197 个 torch 子模块、约 0.8GB**。`run_eval.py` 在文件顶部就import 了它
    （经 eval.trace → knowledge_search → note_chunker），**然后**才调检查
    ⇒ 拿「扣掉自己 0.8GB 开销后的余额」去比阈值，把够用的机器误判成内存不足。

    因此调用方必须在**重 import 之前**先测一次 `read_memory()` 并传进来；
    判定时取「基线」与「当前」中**物理可用更大者**。

    ⚠️ 基线**只修正自身开销，不是无条件放行**：基线本身不达标、或 commit 不够，
    一律照拦（见 tests/test_precheck_memory_timing.py 的两条护栏测试）。

    :param mem: 当前时刻的内存读数
    :param baseline_mem: 进程刚启动（重 import 之前）的内存读数；None 时只用 mem
    """
    if mem is None and baseline_mem is None:
        return True, "非 Windows 或取数失败，跳过内存检查（不阻塞）"

    # 基线可用取「物理可用更大者」；其余字段沿用当前读数（commit/负载看当下更准）
    if baseline_mem is not None:
        used = mem if mem is not None else baseline_mem
        effective = (
            baseline_mem
            if mem is None or baseline_mem["avail_phys_gb"] > mem["avail_phys_gb"]
            else used
        )
    else:
        effective = mem

    phys_ok = effective["avail_phys_gb"] >= MIN_AVAIL_PHYS_GB
    commit_ok = effective["avail_commit_gb"] >= MIN_AVAIL_COMMIT_GB

    if baseline_mem is not None and effective is baseline_mem and mem is not None:
        # 说明用的是基线读数——必须写进详情，否则事后无法判断这个「通过」可不可信。
        # ⚠️ 无基线时保持原格式（1 位小数），既有测试断言的是 "2.0GB" 这种写法。
        detail = (
            f"物理可用 基线（进程启动时）{effective['avail_phys_gb']:.2f}GB（需 >= {MIN_AVAIL_PHYS_GB}）"
            f" · 当前 {mem['avail_phys_gb']:.2f}GB（含本进程导入 torch 的开销）"
            f" · commit 可用 {effective['avail_commit_gb']:.1f}GB（需 >= {MIN_AVAIL_COMMIT_GB}）"
            f" · 负载 {effective['load_pct']}%"
        )
    else:
        detail = (
            f"物理可用 {effective['avail_phys_gb']:.1f}GB（需 >= {MIN_AVAIL_PHYS_GB})"
            f" · commit 可用 {effective['avail_commit_gb']:.1f}GB（需 >= {MIN_AVAIL_COMMIT_GB})"
            f" · 负载 {effective['load_pct']}%"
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


def check_rerank(timeout: float = 30.0) -> tuple[bool, str]:
    """真实打一发重排请求。

    🔴 **为什么必须有**（2026-11-28）：CHAT / JUDGE 两个角色对调后，重排的密钥
    回退链（原本只退 `JUDGE_API_KEY`）指向了阿里云 maas，而 `RERANK_API_BASE`
    仍是 SiliconFlow → **401 Token is invalid**。要命的是 `_rerank_items`
    捕获异常后**静默降级为向量顺序**，于是 23 分钟的全量评测整轮没有重排，
    报告头却写着「重排序：已加载（与线上一致）」，指标全部偏低却无人察觉。

    探活成本约 1 秒（一次两文档的打分），能把这个静默故障挡在开跑之前。
    """
    provider = (os.getenv("RERANK_PROVIDER") or "local").strip().lower()
    if (os.getenv("RERANK_ENABLED") or "1").strip().lower() in ("0", "false", "no", "off"):
        return True, "已关闭（RERANK_ENABLED=0）"
    if provider == "off":
        return True, "已关闭（RERANK_PROVIDER=off）"
    if provider != "api":
        return True, f"provider={provider}，本地模型不在此探活"

    from app.rag.rerank_api import HostedReranker

    try:
        scores = HostedReranker().predict([
            ("缓存击穿是什么", "缓存击穿是指热点 key 失效，请求直接打到数据库"),
            ("缓存击穿是什么", "今天天气不错，适合出门散步"),
        ])
    except Exception as exc:  # noqa: BLE001 —— 探活要把任何异常变成明确的失败
        return False, (
            f"🔴 不可用：{type(exc).__name__}: {str(exc)[:120]}"
            f" → 会静默降级成向量顺序，指标全偏低"
        )

    if len(scores) != 2:
        return False, f"返回条数异常：{len(scores)}（应为 2）"
    if scores[0] <= scores[1]:
        return False, (
            f"分数反了（相关 {scores[0]:.4f} <= 无关 {scores[1]:.6f}）"
            f" → 检查 RERANK_API_MODEL 是否为重排模型"
        )
    return True, f"可用（相关 {scores[0]:.3f} / 无关 {scores[1]:.6f}）"


def run_precheck(
    skip_judge: bool = False,
    skip_memory: bool = False,
    skip_rerank: bool = False,
    verbose: bool = True,
    baseline_mem: dict | None = None,
) -> dict:
    """
    跑完整前置检查。

    :param skip_judge: 跳过裁判探活（不跑裁判的场景）
    :param skip_memory: 跳过内存检查。🔴 **`--rejudge` 必须跳过** ——
        复算复用已有轨迹、`ensure_initialized(need_reranker=False)` **不加载重排器**，
        而下面的内存阈值是**按加载 2.27GB reranker 标定的**，对复算是误拦。
    :param skip_rerank: 跳过重排探活（复算等不复用检索的场景）
    :param verbose: 是否打印明细
    :param baseline_mem: 进程启动时（重 import 之前）的内存读数。
        🔴 **调用方必须传**：`run_eval.py` 顶部import `langchain_text_splitters`
        会连带拉入 1197 个 torch 子模块（约 0.8GB），不传基线就会把够用的机器
        误判成内存不足而拒绝启动（2026-10-15 实测踩到）。
    :return: {"ok": bool, "checks": [{"name", "ok", "detail"}], "failed": [name, ...]}
    """
    svc_ok, svc_detail = check_services()

    if skip_memory:
        mem_check = {"name": "内存", "ok": True, "detail": "已跳过（复算不加载重排器）"}
    else:
        mem_ok, mem_detail = judge_memory(read_memory(), baseline_mem=baseline_mem)
        mem_check = {"name": "内存", "ok": mem_ok, "detail": mem_detail}

    checks = [mem_check, {"name": "依赖服务", "ok": svc_ok, "detail": svc_detail}]

    if skip_rerank:
        checks.append({"name": "重排", "ok": True, "detail": "已跳过（不跑检索的场景）"})
    else:
        rerank_ok, rerank_detail = check_rerank()
        checks.append({"name": "重排", "ok": rerank_ok, "detail": rerank_detail})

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
    parser = argparse.ArgumentParser(description="评测前置检查（内存 / 依赖服务 / 重排 / 裁判额度）")
    parser.add_argument("--skip-judge", action="store_true", help="跳过裁判探活（不跑裁判的场景）")
    parser.add_argument(
        "--skip-memory",
        action="store_true",
        help="跳过内存检查（复算等不加载重排器的场景）",
    )
    parser.add_argument(
        "--skip-rerank",
        action="store_true",
        help="跳过重排探活（复算等不跑检索的场景）",
    )
    args = parser.parse_args()

    result = run_precheck(
        skip_judge=args.skip_judge,
        skip_memory=args.skip_memory,
        skip_rerank=args.skip_rerank,
    )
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
