"""
评测报告落盘：配置指纹 + 旧报告自动归档

为什么需要（2026-10-05 实测教训）：
    `run_eval` 是**覆盖式**写 `report.json` / `report.md`，而报告里只有 `generated_at`，
    没有「这套配置是什么」的记录。结果是**光看指标数字无法判断某份报告是哪轮跑出来的** ——
    当时差点把 D 轮（拒答 7/8、MRR 0.6613）当作基线 C（拒答 8/8、MRR 0.6664）归档。

    对策两条：
    1. **配置指纹**：把切分参数、重排开关落进 `meta.config`，一眼可辨。
    2. **自动归档**：每次写报告前先把旧报告存进 `_history/`（带时间戳），不再「覆盖即丢失」。

用法：
    from eval.report_io import archive_report, config_fingerprint

    archive_report(REPORT_JSON, REPORT_MD, HISTORY_DIR)   # 写之前先归档
    report["meta"]["config"] = config_fingerprint()
"""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path

# 归档文件名前缀（`.autosave-` 便于与手工归档的 `report.C-baseline-*` 区分）
AUTOSAVE_PREFIX = "report.autosave-"


def archive_report(
    json_path: Path,
    md_path: Path,
    history_dir: Path,
    stamp: str | None = None,
) -> list[Path]:
    """
    把现有报告复制归档到 `_history/`；不存在则跳过。

    :param json_path: 现有 `report.json`
    :param md_path: 现有 `report.md`
    :param history_dir: 归档目录（通常 `eval/_history`）
    :param stamp: 时间戳串；缺省用当前时间
    :return: 实际归档出的文件路径列表（无旧报告时为空）
    """
    stamp = stamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    saved: list[Path] = []
    for src in (json_path, md_path):
        if not src.exists():
            continue
        history_dir.mkdir(parents=True, exist_ok=True)
        dst = history_dir / f"{AUTOSAVE_PREFIX}{stamp}{src.suffix}"
        shutil.copy2(src, dst)
        saved.append(dst)
    return saved


def config_fingerprint() -> dict:
    """
    本轮报告对应的关键配置（切分粒度 / 合并阈值 / 重排开关）。

    读不到时返回带 `error` 的字典，**不抛异常** —— 指纹是辅助信息，不该拦住评测。
    """
    fingerprint: dict = {}
    try:
        from app.rag import note_chunker as nc

        fingerprint["note_chunking"] = {
            "fine_chunk_size": nc.NOTE_FINE_CHUNK_SIZE,
            "max_chunk_len": nc.NOTE_MAX_CHUNK_LEN,
            "merge_threshold": nc.NOTE_SEMANTIC_MERGE_THRESHOLD,
            "min_chunk_length": nc.NOTE_CHUNK_MIN_LENGTH,
        }
        fingerprint["note_recall_expansion"] = nc.NOTE_RECALL_EXPANSION
    except Exception as exc:  # pragma: no cover - 正常环境下读得到
        fingerprint["note_chunking_error"] = f"{type(exc).__name__}: {exc}"

    fingerprint["kb_chunking"] = _kb_chunking()

    from os import getenv

    fingerprint["rerank_enabled"] = getenv("RERANK_ENABLED", "1")
    fingerprint["bm25_enabled"] = getenv("BM25_ENABLED", "0")
    return fingerprint


def _kb_chunking() -> dict:
    """知识库侧切分参数（在 `app/config/chroma.yaml`）"""
    try:
        import yaml

        cfg_path = (
            Path(__file__).resolve().parent.parent / "app" / "config" / "chroma.yaml"
        )
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        return {
            key: cfg.get(key)
            for key in ("chunk_size", "max_chunk_size", "semantic_merge_threshold")
        }
    except Exception as exc:  # pragma: no cover
        return {"error": f"{type(exc).__name__}: {exc}"}
