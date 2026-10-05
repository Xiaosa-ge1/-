"""报告落盘的测试：归档行为 + 配置指纹"""

import json

from eval.report_io import AUTOSAVE_PREFIX, archive_report, config_fingerprint


class TestArchiveReport:
    def test_把两份报告都归档(self, tmp_path):
        j, m = tmp_path / "report.json", tmp_path / "report.md"
        j.write_text('{"a":1}', encoding="utf-8")
        m.write_text("# 报告", encoding="utf-8")

        saved = archive_report(j, m, tmp_path / "_history", stamp="20261005-100000")

        assert len(saved) == 2
        names = sorted(p.name for p in saved)
        assert names == [
            f"{AUTOSAVE_PREFIX}20261005-100000.json",
            f"{AUTOSAVE_PREFIX}20261005-100000.md",
        ]

    def test_归档内容与原文一致(self, tmp_path):
        j = tmp_path / "report.json"
        payload = {"layer1": {"refusal_correct": 8}}
        j.write_text(json.dumps(payload), encoding="utf-8")

        saved = archive_report(j, tmp_path / "report.md", tmp_path / "_history", stamp="s1")

        assert len(saved) == 1  # .md 不存在 → 只归档 json
        assert json.loads(saved[0].read_text(encoding="utf-8")) == payload

    def test_原文不会被删除或改动(self, tmp_path):
        j = tmp_path / "report.json"
        j.write_text('{"a":1}', encoding="utf-8")

        archive_report(j, tmp_path / "report.md", tmp_path / "_history", stamp="s1")

        assert j.exists()
        assert j.read_text(encoding="utf-8") == '{"a":1}'

    def test_没有旧报告时返回空(self, tmp_path):
        saved = archive_report(
            tmp_path / "nope.json", tmp_path / "nope.md", tmp_path / "_history"
        )
        assert saved == []

    def test_归档目录不存在会自动建(self, tmp_path):
        j = tmp_path / "report.json"
        j.write_text("{}", encoding="utf-8")
        history = tmp_path / "deep" / "_history"

        saved = archive_report(j, tmp_path / "m.md", history, stamp="s1")

        assert history.is_dir()
        assert saved[0].parent == history

    def test_两次归档不互相覆盖(self, tmp_path):
        j = tmp_path / "report.json"
        j.write_text('{"round":"C"}', encoding="utf-8")
        first = archive_report(j, tmp_path / "m.md", tmp_path / "_h", stamp="round-c")
        j.write_text('{"round":"D"}', encoding="utf-8")
        second = archive_report(j, tmp_path / "m.md", tmp_path / "_h", stamp="round-d")

        assert first[0].name != second[0].name
        assert json.loads(first[0].read_text(encoding="utf-8"))["round"] == "C"
        assert json.loads(second[0].read_text(encoding="utf-8"))["round"] == "D"


class TestConfigFingerprint:
    def test_含切分参数(self):
        fp = config_fingerprint()
        # 正常环境下应能读到笔记侧切分常量
        assert "note_chunking" in fp
        assert "note_recall_expansion" in fp

    def test_含知识库切分参数(self):
        fp = config_fingerprint()
        assert "kb_chunking" in fp
        assert set(fp["kb_chunking"]) >= {"chunk_size", "max_chunk_size", "semantic_merge_threshold"}

    def test_含开关项(self):
        fp = config_fingerprint()
        assert fp["rerank_enabled"] in ("0", "1", "true", "false")
        assert "bm25_enabled" in fp

    def test_任何情况都返回dict不抛(self):
        """指纹是辅助信息，读失败也只能降级（带 error 键），绝不能拦住评测

        注：不 mock import —— `from app.rag import note_chunker` 触发的是
        `__import__('app.rag')`，且模块可能已在 sys.modules 里，
        mock 容易「假通过」。这里只锁契约。
        """
        fp = config_fingerprint()
        assert isinstance(fp, dict)
        assert fp, "指纹不该是空字典"
