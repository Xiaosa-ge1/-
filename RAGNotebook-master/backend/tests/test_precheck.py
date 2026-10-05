"""前置检查的纯函数测试（不联网、不依赖 MySQL/Redis）"""

from eval.precheck import (
    MIN_AVAIL_COMMIT_GB,
    MIN_AVAIL_PHYS_GB,
    check_services,
    judge_memory,
    probe_port,
    read_memory,
    run_precheck,
)


def _mem(phys: float, commit: float, load: int = 50) -> dict:
    return {"avail_phys_gb": phys, "avail_commit_gb": commit, "load_pct": load}


class TestJudgeMemory:
    def test_取数失败时不阻塞(self):
        """非 Windows 或 API 失败 → 跳过检查，不能因此拦住评测"""
        ok, detail = judge_memory(None)
        assert ok is True
        assert "跳过" in detail

    def test_两项都够则通过(self):
        ok, _ = judge_memory(_mem(MIN_AVAIL_PHYS_GB + 1, MIN_AVAIL_COMMIT_GB + 1))
        assert ok is True

    def test_物理不足则拦下(self):
        """10-05 实测：物理可用 2.0GB → 加载 reranker 必崩"""
        ok, detail = judge_memory(_mem(2.0, 30.0))
        assert ok is False
        assert "2.0GB" in detail

    def test_commit不足则拦下(self):
        """10-05 实测：commit 可用 4.2GB → CrossEncoder 段错误 / OSError 1455"""
        ok, _ = judge_memory(_mem(6.4, 4.2))
        assert ok is False

    def test_恰好等于阈值算通过(self):
        """阈值取「>=」，边界不能判失败"""
        ok, _ = judge_memory(_mem(MIN_AVAIL_PHYS_GB, MIN_AVAIL_COMMIT_GB))
        assert ok is True

    def test_物理够但commit不够仍拦下(self):
        """两项是「且」关系——commit 才是加载模型的真瓶颈"""
        ok, _ = judge_memory(_mem(10.0, MIN_AVAIL_COMMIT_GB - 0.1))
        assert ok is False


class TestProbePort:
    def test_未监听端口返回False(self):
        # 1 号端口不会有服务监听
        assert probe_port(1, timeout=0.5) is False


class TestCheckServices:
    def test_全部在监听则通过(self, monkeypatch):
        monkeypatch.setattr("eval.precheck.probe_port", lambda *a, **k: True)
        ok, detail = check_services({"MySQL": 3306, "Redis": 6379})
        assert ok is True
        assert "MySQL:3306" in detail
        assert "Redis:6379" in detail

    def test_缺一个则点名(self, monkeypatch):
        monkeypatch.setattr(
            "eval.precheck.probe_port", lambda port, *a, **k: port != 6379
        )
        ok, detail = check_services({"MySQL": 3306, "Redis": 6379})
        assert ok is False
        assert "Redis" in detail
        assert "MySQL" not in detail.split("未启动：")[1].split("（")[0]

    def test_缺服务时提示MySQL需手动起(self, monkeypatch):
        monkeypatch.setattr("eval.precheck.probe_port", lambda *a, **k: False)
        ok, detail = check_services({"MySQL": 3306})
        assert ok is False
        assert "start_rag.bat" in detail


class TestReadMemory:
    def test_返回结构正确(self):
        """Windows 上应能取到三个键；其他平台返回 None 也不该抛"""
        mem = read_memory()
        if mem is None:
            return
        assert set(mem) == {"avail_phys_gb", "avail_commit_gb", "load_pct"}
        assert mem["avail_phys_gb"] >= 0
        assert 0 <= mem["load_pct"] <= 100


class TestRunPrecheck:
    """`run_precheck` 的开关组合（不联网：服务与裁判都打桩）"""

    def _stub_services(self, monkeypatch):
        monkeypatch.setattr("eval.precheck.check_services", lambda *a, **k: (True, "ok"))

    def test_跳过内存时压根不读内存(self, monkeypatch):
        """🔴 `--rejudge` 不加载重排器 → 内存阈值对它无效，必须真跳过"""
        self._stub_services(monkeypatch)
        calls = {"n": 0}

        def _count():
            calls["n"] += 1
            return _mem(0.1, 0.1)  # 故意给一个必然不过的值

        monkeypatch.setattr("eval.precheck.read_memory", _count)
        res = run_precheck(skip_judge=True, skip_memory=True, verbose=False)
        assert res["ok"] is True
        assert calls["n"] == 0, "声称跳过却仍去读了内存"
        mem = next(c for c in res["checks"] if c["name"] == "内存")
        assert "跳过" in mem["detail"]

    def test_内存不足时整体失败并点名(self, monkeypatch):
        self._stub_services(monkeypatch)
        monkeypatch.setattr("eval.precheck.read_memory", lambda: _mem(1.0, 1.0))
        res = run_precheck(skip_judge=True, verbose=False)
        assert res["ok"] is False
        assert res["failed"] == ["内存"]

    def test_跳过裁判时不再探活(self, monkeypatch):
        self._stub_services(monkeypatch)
        monkeypatch.setattr("eval.precheck.read_memory", lambda: _mem(9.0, 9.0))

        def _boom(*a, **k):
            raise AssertionError("skip_judge=True 时不该探裁判")

        monkeypatch.setattr("eval.precheck.check_judge", _boom)
        res = run_precheck(skip_judge=True, verbose=False)
        assert res["ok"] is True

    def test_默认组合会真探裁判(self, monkeypatch):
        """不打桩裁判也要能被调用到（这里给它一个可控结果）"""
        self._stub_services(monkeypatch)
        monkeypatch.setattr("eval.precheck.read_memory", lambda: _mem(9.0, 9.0))
        monkeypatch.setattr("eval.precheck.check_judge", lambda *a, **k: (False, "额度耗尽"))
        res = run_precheck(verbose=False)
        assert res["ok"] is False
        assert res["failed"] == ["裁判额度"]
