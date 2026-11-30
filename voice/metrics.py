"""读本地语音记录，打一份「时间花在哪一段」的报告。

跑法（在仓库根目录）：

    backend/.venv/Scripts/python.exe -m voice.metrics --days 1

只读 `backend/logs/voice/<日期>/metrics.jsonl`，**不碰转写和音频** ——
想知道慢在哪一段不需要读对话内容。
"""
from __future__ import annotations

import argparse
import json
from datetime import date, timedelta
from pathlib import Path

from voice.recorder import DEFAULT_ROOT

#: 报告字段：key → 中文名。顺序就是链路顺序。
STAGES = (
    ("asr_ms", "语音转写"),
    ("ack_ms", "应答开播"),
    ("first_text_ms", "Agent 首字"),
    ("first_play_ms", "首句出声"),
    ("total_ms", "整轮"),
)


def load_rows(root: Path | str = DEFAULT_ROOT, days: int = 1) -> list[dict]:
    """读最近 `days` 天的指标行。按时间升序。"""
    root = Path(root)
    if not root.is_dir():
        return []
    since = date.today() - timedelta(days=max(1, days) - 1)
    rows: list[dict] = []
    for folder in sorted(root.iterdir()):
        if not folder.is_dir():
            continue
        try:
            day = date.fromisoformat(folder.name)
        except ValueError:
            continue
        if day < since:
            continue
        path = folder / "metrics.jsonl"
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    rows.sort(key=lambda item: item.get("ts", 0))
    return rows


def percentile(values: list[int], ratio: float) -> int:
    """线性插值分位数；空列表返回 0。"""
    if not values:
        return 0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * ratio
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    weight = position - low
    return int(ordered[low] * (1 - weight) + ordered[high] * weight)


def summarize(rows: list[dict]) -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    for key, _label in STAGES:
        values = [int(row[key]) for row in rows if isinstance(row.get(key), (int, float))]
        result[key] = {
            "n": len(values),
            "p50": percentile(values, 0.5),
            "p90": percentile(values, 0.9),
        }
    return result


def format_report(rows: list[dict], days: int = 1) -> str:
    if not rows:
        return f"最近 {days} 天没有语音记录（VOICE_RECORD=off？）"
    stats = summarize(rows)
    lines = [f"最近 {days} 天：{len(rows)} 轮", "", f"{'阶段':<10}{'p50':>8}{'p90':>8}{'样本':>8}"]
    for key, label in STAGES:
        item = stats[key]
        if not item["n"]:
            continue
        lines.append(f"{label:<10}{item['p50']:>8}{item['p90']:>8}{item['n']:>8}")
    cancelled = sum(1 for row in rows if row.get("cancelled"))
    interrupted = sum(1 for row in rows if row.get("interrupted"))
    errors = sum(1 for row in rows if row.get("error"))
    lines += ["", f"取消 {cancelled} · 打断 {interrupted} · 失败 {errors}"]
    slowest = max(
        ((int(row.get("total_ms") or 0), row.get("id", "")) for row in rows),
        default=(0, ""),
    )
    if slowest[0]:
        lines.append(f"最慢一轮 {slowest[0] / 1000:.1f}s（{slowest[1]}）")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="语音链路耗时报告（只读本地记录）")
    parser.add_argument("--days", type=int, default=1, help="看最近几天，默认 1")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="记录目录")
    args = parser.parse_args()
    print(format_report(load_rows(args.root, args.days), args.days))


if __name__ == "__main__":
    main()
