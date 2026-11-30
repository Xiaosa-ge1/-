"""
对话模型配额探活（长跑评测的前置检查）

为什么需要它（2026-09-29 实测教训）：
    全量 99 条跑到 q_043 时对话模型返回 `403 insufficient_quota`
    （`Free quota exhausted`），此后 55 条全部失败——尾部（工具型 / 管理 /
    回顾 / 多来源）全落在死区，`create_note` 清理链路根本没被实测，
    报告里那些数字是「拿一个死掉的 API 在测」，不是拿系统在测。
    代价：13 分钟白跑 + 一份具误导性的报告。

    **教训**：长跑前先用一条命令花 30 秒探活，403 就停、别开跑。

用法：
    python -m eval.probe_quota                 # 只探对话模型（长跑真正依赖的那个）
    python -m eval.probe_quota --with-peer     # 同时对照几个同系列模型，定位是否单模型限额

退出码：
    0  → 对话模型可用（HTTP 200），可以开跑
    2  → 403 额度耗尽（环境问题，非系统缺陷）→ 禁止开跑
    3  → 其他失败（网络 / 401 / 模型名错等）→ 需排查配置
"""

import argparse
import os
import sys

import httpx
from dotenv import load_dotenv

load_dotenv()

# 探活用最小请求：1 条消息 + 极小 max_tokens，花费可忽略
PROMPT = "hi"
MAX_TOKENS = 5
TIMEOUT = 30.0

# 对照模型：同系列里挑几个已知可用的，用于区分「账户整体没额度」还是「单模型限额」
PEER_MODELS = ["qwen3.8-max", "qwen3-max", "qwen3.8-27b"]


def _chat_url(base_url: str) -> str:
    return f"{base_url.rstrip('/')}/chat/completions"


def probe_model(client: httpx.Client, base_url: str, api_key: str, model: str) -> tuple[int, str]:
    """
    探活单个模型

    :return: (HTTP 状态码, 错误摘要；成功时为 '')
    """
    try:
        resp = client.post(
            _chat_url(base_url),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user", "content": PROMPT}],
                "max_tokens": MAX_TOKENS,
            },
        )
    except httpx.HTTPError as exc:  # 网络层失败，不是配额问题
        return 0, f"网络错误: {exc}"

    if resp.status_code == 200:
        return 200, ""

    # 尽量把网关的 message 抠出来，便于人一眼分辨错误类型
    try:
        detail = resp.json().get("error", {}).get("message", "")
    except Exception:
        detail = resp.text[:200]
    return resp.status_code, detail


def main() -> int:
    parser = argparse.ArgumentParser(description="对话模型配额探活")
    parser.add_argument(
        "--with-peer",
        action="store_true",
        help="同时探几个同系列对照模型（用于区分「账户没额度」还是「单模型限额」）",
    )
    parser.add_argument("--model", default=None, help="覆盖要探活的模型（默认读 CHAT_MODEL）")
    args = parser.parse_args()

    model = args.model or os.getenv("CHAT_MODEL", "")
    base_url = os.getenv("CHAT_BASE_URL", "")
    api_key = os.getenv("CHAT_API_KEY", "")

    if not (model and base_url and api_key):
        print("❌ 缺少配置：请确认 backend/.env 里有 CHAT_MODEL / CHAT_BASE_URL / CHAT_API_KEY")
        return 3

    print(f"探活目标：{model} @ {base_url}")

    with httpx.Client(timeout=TIMEOUT) as client:
        code, detail = probe_model(client, base_url, api_key, model)

        if code == 200:
            print("✅ 对话模型可用（HTTP 200）——可以开跑")
        elif code == 403:
            print("🔴 403 额度耗尽（环境问题，非系统缺陷）：")
            print(f"   {detail}")
            print("   → 禁止开跑。到控制台给该模型充值，或关掉它的「仅免费额度」开关。")
        else:
            print(f"⚠️ 探活失败（HTTP {code}）：{detail}")
            print("   → 非配额问题，请排查网络 / key / 模型名。")

        if args.with_peer:
            print("\n对照模型（区分「账户没额度」还是「单模型限额」）：")
            for peer in PEER_MODELS:
                pcode, _ = probe_model(client, base_url, api_key, peer)
                mark = "✅ 200" if pcode == 200 else f"❌ {pcode}"
                print(f"   {peer:<18} {mark}")

    if code == 200:
        return 0
    return 2 if code == 403 else 3


if __name__ == "__main__":
    sys.exit(main())
