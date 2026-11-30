"""浏览器桥的边界测试（2026-11-27）。

只测「不该做的事」：nonce 不对、内容为空。真实写库留给真机联调。
"""
import sys
from pathlib import Path

# browser_window.py 在仓库根目录（启动器同级），pytest 的 cwd 是 backend
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from browser_window import BrowserBridge  # noqa: E402


class FakeHost:
    port = 9  # 不会真的发请求
    token = "t"
    nonce = "good"


def _bridge() -> BrowserBridge:
    return BrowserBridge(FakeHost())


def test_bridge_rejects_wrong_nonce():
    bridge = _bridge()
    assert bridge.save_page("bad", "note", {"text": "x"})["ok"] is False
    assert bridge.quick("bad", "explain", "x")["ok"] is False
    assert bridge.study("bad", "study_qa", "x", "t", "u", "")["ok"] is False
    assert bridge.capture("bad", "{}", 100, "t", "u")["ok"] is False


def test_bridge_rejects_empty_text():
    bridge = _bridge()
    result = bridge.save_page("good", "note", {"title": "t", "url": "https://e.com", "text": "  "})
    assert result["ok"] is False
    assert "没有可保存" in result["message"]
