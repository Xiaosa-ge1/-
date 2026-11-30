"""知识库文件夹树的边界约束（纯单元断言，不连数据库）。

锁住的是三类容易在重构里走样、且后果不明显的事：
1. 文件夹计数必须是**递归**的 —— 只算直属会让父夹显示 0，看着像丢文档；
2. 子孙收集遇到脏数据成环时不能死循环，也不能把根自己算进去；
3. 换父夹时「没传 parent_id」和「显式传 null（移到根）」必须能区分，
   混掉的话「移到根」会变成静默无操作。
"""
import pytest
from fastapi import HTTPException

from app.models.kb_folder import KBDocument, KBFolder
from app.schemas.models import KnowledgeFolderUpdate
from app.services.kb_service import (
    folder_counts,
    folder_descendants,
    merge_documents,
    normalize_folder_name,
)


def _folders():
    return [
        {"id": "a", "parent_id": None, "name": "项目"},
        {"id": "b", "parent_id": "a", "name": "RAG"},
        {"id": "c", "parent_id": "b", "name": "评测"},
        {"id": "d", "parent_id": None, "name": "论文"},
    ]


def test_folder_name_is_trimmed():
    assert normalize_folder_name("  项目  ") == "项目"


@pytest.mark.parametrize("raw", ["", "   ", None])
def test_folder_name_rejects_blank(raw):
    with pytest.raises(HTTPException):
        normalize_folder_name(raw)


def test_folder_name_rejects_overlong():
    """超长名必须拒，不能静默截断 —— 截断会造出两个看起来一样的文件夹"""
    with pytest.raises(HTTPException):
        normalize_folder_name("名" * 61)


def test_descendants_collect_all_levels():
    assert folder_descendants(_folders(), "a") == {"b", "c"}
    assert folder_descendants(_folders(), "b") == {"c"}
    assert folder_descendants(_folders(), "d") == set()


def test_descendants_never_include_root_itself():
    assert "a" not in folder_descendants(_folders(), "a")


def test_descendants_survive_dirty_cycle():
    """历史脏数据成环时不能无限循环（a→b→a）"""
    folders = [
        {"id": "a", "parent_id": "b"},
        {"id": "b", "parent_id": "a"},
    ]
    assert folder_descendants(folders, "a") == {"b"}


def test_counts_are_recursive():
    docs = [
        {"filename": "x.pdf", "folder_id": "c"},
        {"filename": "y.pdf", "folder_id": "a"},
        {"filename": "z.pdf", "folder_id": None},
    ]
    counts = folder_counts(_folders(), docs)
    assert counts["c"] == 1
    assert counts["b"] == 1   # 子夹里那篇
    assert counts["a"] == 2   # 自己 1 + 子孙 1
    assert counts["d"] == 0


def test_counts_ignore_unfiled():
    counts = folder_counts(_folders(), [{"filename": "z.pdf", "folder_id": None}])
    assert counts == {"a": 0, "b": 0, "c": 0, "d": 0}


def test_counts_survive_dirty_cycle():
    """成环时只要不无限递归即可；回边按 0 截断，直属文档不能丢"""
    folders = [
        {"id": "a", "parent_id": "b"},
        {"id": "b", "parent_id": "a"},
    ]
    counts = folder_counts(folders, [{"filename": "x", "folder_id": "a"}])
    assert counts["a"] == 1
    assert counts["b"] == 0


def test_merge_documents_keeps_unmapped_as_unfiled():
    docs = [
        {"filename": "new.pdf", "created_at": "2026-11-02"},
        {"filename": "old.pdf", "created_at": "2026-11-01"},
    ]
    merged = merge_documents(docs, {"old.pdf": "a"})
    assert [d["filename"] for d in merged] == ["new.pdf", "old.pdf"]  # 时间倒序
    assert merged[0]["folder_id"] is None
    assert merged[1]["folder_id"] == "a"


def test_merge_documents_tolerates_missing_created_at():
    merged = merge_documents([{"filename": "x.pdf"}], {})
    assert merged[0]["created_at"] is None or merged[0]["created_at"] == ""


def test_folder_update_distinguishes_absent_and_null_parent():
    """PUT 不带 parent_id = 不改父夹；显式带 null = 移到根。混掉就是静默不生效"""
    assert "parent_id" not in KnowledgeFolderUpdate().model_fields_set
    assert "parent_id" in KnowledgeFolderUpdate(parent_id=None).model_fields_set


def test_model_columns_and_unique_key():
    assert {"id", "user_id", "parent_id", "name", "sort_order"} <= {
        c.name for c in KBFolder.__table__.columns
    }
    assert {"user_id", "filename", "folder_id"} <= {
        c.name for c in KBDocument.__table__.columns
    }
    unique = {
        constraint.name for constraint in KBDocument.__table__.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert "uq_kb_document_user_filename" in unique
