from app.rag.source_formatter import (
    assign_chunk_ids,
    build_source_id,
    build_source_item,
    derive_chunk_id,
)


def test_source_id_stable_across_content_change():
    """笔记内容修订后，只要 note_id 不变，source_id 必须保持不变（不依赖内容 hash）"""
    before = {"source_type": "note", "note_id": "n_001", "title": "红黑树"}
    after = {"source_type": "note", "note_id": "n_001", "title": "红黑树（修订版）"}
    assert build_source_id(before) == build_source_id(after)


def test_source_id_distinguishes_note_and_kb():
    """笔记与知识库文档 ID 空间可能冲突，必须带类型前缀"""
    note_meta = {"source_type": "note", "note_id": "same_id"}
    kb_meta = {"source_type": "knowledge_base", "source": "doc.pdf"}
    assert build_source_id(note_meta) != build_source_id(kb_meta, chroma_id="same_id")


def test_build_source_item_has_required_fields():
    """结构化条目必须含溯源所需的全部字段"""
    item = build_source_item(
        page_content="索引失效的常见原因",
        metadata={"source_type": "note", "note_id": "n_001", "title": "MySQL 索引"},
        chroma_id="n_001",
    )
    assert {"source_id", "source_type", "title", "snippet"} <= set(item)
    assert item["source_id"] == "note:n_001"
    assert item["source_type"] == "note"


# ---------- 知识库切片 ID（二级检索的命脉） ----------

def test_build_source_id_prefers_chunk_id_from_metadata():
    """知识库来源必须用写入时落下的 chunk_id，它是二级检索唯一的钥匙"""
    meta = {"source_type": "knowledge_base", "chunk_id": "c_abc_3", "source": "/tmp/tmp9x.md"}
    assert build_source_id(meta) == "kb:c_abc_3"


def test_build_source_id_avoids_temp_file_path_when_chunk_id_present():
    """有 chunk_id 时绝不能用临时文件路径——那指向磁盘上已被删除的文件"""
    meta = {"source_type": "knowledge_base", "chunk_id": "c_abc_0", "source": "/tmp/tmpdead.md"}
    assert "/tmp" not in build_source_id(meta)


def test_derive_chunk_id_is_stable_for_same_md5_and_index():
    """同一文件同一位置必须推导出同一个 id，否则重复上传会产生重复来源"""
    assert derive_chunk_id("md5xyz", 2) == derive_chunk_id("md5xyz", 2)


def test_derive_chunk_id_differs_by_index_and_md5():
    """同文件的不同切片、不同文件的同序号都不能撞 id"""
    assert derive_chunk_id("md5xyz", 0) != derive_chunk_id("md5xyz", 1)
    assert derive_chunk_id("md5aaa", 0) != derive_chunk_id("md5bbb", 0)


class _Doc:
    """最小 Document 替身：只需要 metadata 属性"""

    def __init__(self, metadata=None):
        self.metadata = dict(metadata or {})


def test_assign_chunk_ids_writes_metadata_and_returns_matching_ids():
    """分配的 id 必须与切片一一对应，并写进 metadata（检索侧读的就是它）"""
    docs = [_Doc(), _Doc(), _Doc()]
    ids = assign_chunk_ids(docs, "md5xyz")
    assert len(ids) == 3
    assert [d.metadata["chunk_id"] for d in docs] == ids


def test_assign_chunk_ids_preserves_existing():
    """调用方已设定 chunk_id 时不能覆盖，稳定标识优先于默认推导"""
    docs = [_Doc({"chunk_id": "my_own_id"}), _Doc()]
    ids = assign_chunk_ids(docs, "md5xyz")
    assert ids[0] == "my_own_id"
    assert ids[1] == derive_chunk_id("md5xyz", 1)


def test_assign_chunk_ids_handles_missing_metadata():
    """metadata 为 None 的切片也要能处理，不能崩"""
    doc = _Doc()
    doc.metadata = None
    ids = assign_chunk_ids([doc], "md5xyz")
    assert ids == [derive_chunk_id("md5xyz", 0)]
    assert doc.metadata["chunk_id"] == ids[0]


def test_assign_chunk_ids_empty_list():
    assert assign_chunk_ids([], "md5xyz") == []
