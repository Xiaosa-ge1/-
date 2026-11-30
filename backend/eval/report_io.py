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

import json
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


def _first_query(record: dict) -> str | None:
    """取该样本 Agent 的**首次**检索 query（后续重试的 query 语义已偏移，不作数）"""
    for attempt in record.get("search_attempts") or []:
        q = attempt.get("query")
        if q:
            return q
    return None


def compare_comparability(current: list[dict], previous: list[dict]) -> dict:
    """
    检查本轮与上一轮的**输入是否一致**（A/B 可归因性的前提）。

    🔴 **为什么必须显式检查**（2026-10-21 实测教训）：
    评测链路里 Agent 会**自己改写 query**，而这是 LLM 非确定性生成的。
    实测两次相邻的评测，**45.5% 的样本首次 query 不同** ——
    其中 q_037 只是分词差一个空格（`缓存处理` vs `缓存 处理`），
    标准来源就从第 4 名掉出 top5，导致全量对比看起来是
    「Recall@5 −4.92pt、L4 −12.50pt」的**全线回归**。

    而那其实是**输入变了**造成的假象 —— 与被测的阈值改动无关。
    本项目已经踩过两次同类坑（15.7 分母变了、16.9 输入变了），
    所以「A/B 的前提是除被测变量外一切不变」必须**被验证**，不能靠默认成立。

    :param current: 本轮 results（每项含 id / search_attempts）
    :param previous: 上一轮 results
    :return: {"comparable": bool, "same_query": int, "total": int,
              "query_changed": [...], "note": str}
    """
    cur = {r.get("id"): _first_query(r) for r in current or []}
    pre = {r.get("id"): _first_query(r) for r in previous or []}
    # 只比「两侧都有检索 query」的样本 —— 否则「没调检索」与「调了」不可比
    common = [qid for qid in cur if qid in pre and cur[qid] and pre[qid]]

    changed = [qid for qid in common if cur[qid] != pre[qid]]
    total = len(common)
    same = total - len(changed)

    if total == 0:
        return {
            "comparable": False,
            "same_query": 0,
            "total": 0,
            "query_changed": [],
            "note": "两轮都没有可比的检索 query —— 无法判断可比性",
        }

    # 全部一致才可归因；部分不一致时给出「受控子集」的口径
    ratio = same / total
    if ratio == 1.0:
        note = "两次评测的首次检索 query 完全一致 ⇒ 指标差异可归因于被测变量"
    else:
        note = (
            f"⚠️ 只有 {same}/{total}（{ratio:.1%}）的样本首次检索 query 一致 ⇒ "
            f"全量指标差异**不可**归因于被测变量；"
            f"请改用「首次 query 相同」的子集做对比（本次 A/B 应基于这 {same} 条）"
        )
    return {
        "comparable": ratio == 1.0,
        "same_query": same,
        "total": total,
        "query_changed": sorted(changed),
        "note": note,
    }


def load_previous_results(history_dir: Path) -> list[dict] | None:
    """
    读**最近一份**归档报告里的 records（用于可比性检查）。

    优先 `report.autosave-*`（自动归档），回退到任意 `report*.json`。
    读不到返回 None —— 调用方应把它当成「无可比基线」而不是报错。
    """
    if not history_dir.exists():
        return None
    candidates = sorted(history_dir.glob("report.autosave-*.json"), reverse=True)
    if not candidates:
        candidates = sorted(history_dir.glob("report*.json"), reverse=True)
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # pragma: no cover - 归档文件坏了就跳过
            continue
        records = data.get("records")
        if isinstance(records, list) and records:
            return records
    return None

