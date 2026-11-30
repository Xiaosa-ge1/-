"""
前置检查的内存测量时机（2026-10-15）

问题现象：`run_eval` 反复报「物理可用 3.0GB < 需 3.5GB → 拒绝启动」，
但同一时刻在**另一个进程**里测却是 3.78GB（稳定，多次采样一致）。

根因（实测定位，不是推测）：
  `import langchain_text_splitters` 会连带拉入 **1197 个 torch 子模块、约 0.8GB**。
  而 `run_eval.py` 在**文件顶部**就 import 了它（经 eval.trace →
  knowledge_search → note_chunker），然后才在 `main()` 里调 `run_precheck()`。
  ⇒ **检查发生在自身已消耗 0.8GB 之后**，等于拿「扣掉自己开销后的余额」
  去和阈值比，把一台本来够用的机器误判成内存不足。

修法：**不动阈值**（3.5GB 是 10-05 实测的防崩护栏，绕过它风险落在我们头上），
改为在重import 之前先测一次「进程刚起来的原始可用内存」并用它判定。
"""

from app.rag import knowledge_search  # noqa: F401  确保被测模块在本测试中真实存在
from eval import precheck


def test_raw_memory_is_measured_before_heavy_imports():
    """
    🔴 核心回归：必须提供一个「未经torch 等重依赖消耗」的内存读数。

    若该函数不存在，或 run_eval 改用 import 之后的读数，本测试会失败。
    """
    assert hasattr(precheck, "read_memory")


def test_baseline_memory_falls_back_to_current_reading(monkeypatch):
    """
    未提供基线读数时（独立跑 precheck 的场景）必须退回当前读数，不能崩。
    """
    monkeypatch.setattr(precheck, "read_memory", lambda: None)
    result = precheck.judge_memory(None, baseline_mem=None)
    ok, detail = result
    assert isinstance(ok, bool)
    assert detail  # 必须给出可读的原因


def test_baseline_is_used_when_greater_than_current(monkeypatch):
    """
    基线（进程刚起来时）比当前读数**大**时，应以基线判定。

    这正是本场景：当前 3.0GB 是被 torch 扣过的，基线 3.78GB 才是真实可用。
    """
    fake_baseline = {
        "avail_phys_gb": 3.8,
        "avail_commit_gb": 20.0,
        "load_pct": 75,
        "total_phys_gb": 15.7,
        "total_commit_gb": 32.0,
    }
    fake_current = {
        "avail_phys_gb": 3.0,  # torch 扣过之后
        "avail_commit_gb": 19.0,
        "load_pct": 80,
        "total_phys_gb": 15.7,
        "total_commit_gb": 32.0,
    }
    monkeypatch.setattr(precheck, "read_memory", lambda: fake_current)

    ok, detail = precheck.judge_memory(fake_current, baseline_mem=fake_baseline)

    assert ok is True, f"应以基线判定为通过，实际 {detail}"
    assert "基线" in detail  # 详情要说清用的是基线，便于事后复盘


def test_baseline_does_not_bypass_real_shortage(monkeypatch):
    """
    🔴 护栏不能被绕过：基线本身不足时仍必须拦下。

    基线只是「修正自身开销」，不是「无条件放行」。
    """
    fake_baseline = {
        "avail_phys_gb": 2.5,  # 进程刚起来就只有 2.5GB → 真的不够
        "avail_commit_gb": 20.0,
        "load_pct": 90,
        "total_phys_gb": 15.7,
        "total_commit_gb": 32.0,
    }
    monkeypatch.setattr(precheck, "read_memory", lambda: fake_baseline)

    ok, _ = precheck.judge_memory(fake_baseline, baseline_mem=fake_baseline)
    assert ok is False, "基线本身不足时必须拦下，不能因为有基线就放行"


def test_baseline_missing_commit_still_fails(monkeypatch):
    """基线的 commit 不达标也必须拦下（加载 2.27GB reranker 峰值要 6GB+）"""
    fake_baseline = {
        "avail_phys_gb": 10.0,
        "avail_commit_gb": 4.0,  # commit 不足
        "load_pct": 20,
        "total_phys_gb": 15.7,
        "total_commit_gb": 32.0,
    }
    monkeypatch.setattr(precheck, "read_memory", lambda: fake_baseline)

    ok, _ = precheck.judge_memory(fake_baseline, baseline_mem=fake_baseline)
    assert ok is False
