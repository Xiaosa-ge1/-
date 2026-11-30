"""
重排模型路径解析（2026-10-15）

`find_model_path` 曾有两个问题，修在一起：

1. 🔴 **未绑定变量**：找不到 `config.json` 时会走到底部日志分支，
   而那里打印 `root` —— `root` 是 `os.walk` 的循环变量，
   路径不存在时 `os.walk` **迭代 0 次**，`root` 根本没绑定 ⇒ `NameError`。
   实测确认：`os.walk("不存在的路径")` 产出 0 次迭代。
   它与硬编码的 Windows 路径叠加会放大：非 Windows 部署且未配环境变量
   ⇒ 路径不存在 ⇒ NameError ⇒ **整个重排链路崩**。

2. 🔴 **硬编码机器路径**：某个 Windows 绝对路径曾作为
   `os.getenv` 的默认值出现在两个地方。在 Linux/Docker 上该路径不存在，
   POSIX 会把它当**单层目录名**建出来（反斜杠是合法文件名字符，不报错但目录畸形）。

注意第 2 条修复的行为变化：模型路径**不再有默认值**。
本机靠 `.env` 里的 `RERANKER_MODEL_PATH` 提供（已核实存在）。
"""


import pytest

from app.rag.reorder_service import (
    RERANKER_MODEL_PATH_ENV,
    find_model_path,
    resolve_model_path,
)

# ---------- find_model_path ----------

def test_returns_base_path_when_config_directly_inside(tmp_path):
    """最常见情形：模型就放在配置目录下"""
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")

    assert find_model_path(str(tmp_path)) == str(tmp_path)


def test_finds_nested_model_dir(tmp_path):
    """模型可能嵌套一层（如 <base>/BAAI/<model>/config.json），必须递归找到"""
    nested = tmp_path / "BAAI" / "bge-reranker-v2-m3"
    nested.mkdir(parents=True)
    (nested / "config.json").write_text("{}", encoding="utf-8")

    assert find_model_path(str(tmp_path)) == str(nested)


def test_missing_path_does_not_raise_name_error(tmp_path):
    """
    🔴 核心回归：路径不存在时**绝不能抛 NameError**。

    修复前 `os.walk` 零迭代 → `root` 未绑定 → 打印 `root` 时 NameError，
    而这条路径恰好是「模型缺失、准备下载」的前置步骤，等于**下载永远走不到**。
    """
    missing = str(tmp_path / "definitely_not_here")

    result = find_model_path(missing)  # 修复前：NameError
    assert result == missing


def test_empty_dir_returns_base_path(tmp_path):
    """空目录（0 次迭代的边界）也要安全返回"""
    empty = tmp_path / "empty"
    empty.mkdir()

    assert find_model_path(str(empty)) == str(empty)


def test_dir_without_config_returns_base_path(tmp_path):
    """有目录但没有 config.json 时返回原路径，不抛错"""
    some_dir = tmp_path / "no_config"
    some_dir.mkdir()
    (some_dir / "random.txt").write_text("x", encoding="utf-8")

    assert find_model_path(str(some_dir)) == str(some_dir)


# ---------- resolve_model_path（替代硬编码默认值）----------

def test_resolve_reads_from_env(monkeypatch, tmp_path):
    model_dir = tmp_path / "my-model"
    model_dir.mkdir()
    monkeypatch.setenv(RERANKER_MODEL_PATH_ENV, str(model_dir))

    assert resolve_model_path() == str(model_dir)


def test_resolve_raises_clear_error_when_env_missing(monkeypatch):
    """
    🔴 核心回归：未配置时必须给**可操作的报错**，而不是静默用一个畸形的 Windows 路径。

    报错信息要说出「配哪个环境变量」，否则部署时无从下手。
    """
    monkeypatch.delenv(RERANKER_MODEL_PATH_ENV, raising=False)

    with pytest.raises(RuntimeError) as exc:
        resolve_model_path()

    assert RERANKER_MODEL_PATH_ENV in str(exc.value)


def test_resolve_error_does_not_leak_windows_path(monkeypatch):
    """
    🔴 报错信息里**不能出现** `D:\\` 这类机器特定路径。

    修复前硬编码的 Windows 绝对路径作为默认值，会让 Linux 部署建出畸形目录。
    """
    monkeypatch.delenv(RERANKER_MODEL_PATH_ENV, raising=False)

    with pytest.raises(RuntimeError) as exc:
        resolve_model_path()

    assert "D:\\" not in str(exc.value)
    assert "Hugging_Face" not in str(exc.value)


def test_blank_env_is_treated_as_missing(monkeypatch):
    """空字符串 / 纯空格等于没配，不能当成合法路径"""
    monkeypatch.setenv(RERANKER_MODEL_PATH_ENV, "   ")

    with pytest.raises(RuntimeError):
        resolve_model_path()


def test_no_hardcoded_windows_path_in_source():
    """
    🔴 源码里不应再有机器特定的 Windows 绝对路径（`D:\\Hugging_Face`）。

    用源码检查而不是 grep 全项目——文档里提及历史路径是允许的。
    """
    import re
    from pathlib import Path

    source = (
        Path(__file__).resolve().parent.parent / "app" / "rag" / "reorder_service.py"
    ).read_text(encoding="utf-8")

    # 直接断言那个具体目录名不存在，比正则更明确
    assert "Hugging_Face" not in source
    # 也不该有任何 Windows 盘符绝对路径字面量
    assert re.search(r'"[A-Za-z]:\\\\', source) is None
