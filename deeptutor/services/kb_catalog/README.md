# 书目和阅读位置

`BookCatalog` 列出账号可见的资料。`find(kb_id, document_id)` 和
`document(library, document_id, rows)` 只接受登记在 `metadata.json` 的资料编号。
`book_id` 由资料库标识和资料编号生成，不随库内改名、移动而变。

`/api/kb-catalog/book` 和 `/api/kb-catalog/book/position` 用 `kb`、
`document_id` 指定资料。书目返回 `document_id`；`path`、`file_name` 只供显示。
尚未入库的上传行没有资料编号，不能保存阅读位置。

`reading_positions` 按账号、资料库和 `document_id` 保存阅读位置。
`doc_meta.json` 的条目、页数缓存和文档权重也以资料编号为键。
旧数据不在这些读写入口迁移，也不按旧路径回查。

行为规则见[证据](../../../docs/rules/evidence.md)，
测试见 `tests/services/kb_catalog/`、`tests/multi_user/test_kb_catalog_api.py`、
`tests/multi_user/test_reading_positions.py` 和 `tests/api/test_kb_catalog_search.py`。
