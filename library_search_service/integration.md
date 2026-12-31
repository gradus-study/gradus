# 后端检索编排

后端保留查询改写、语言 lane、概念计划、学科范围、定位读取、图表选择和网页补搜策略。编排代码在 `deeptutor/services/rag/pipelines/library_search/`：`search.search_kb()` 将关键词查询、文档权重与范围、定位段落、学科补位和排除条件合并成一个 `lib.search.v2` 请求，`own_libraries.py` 组织学生资料检索，`recall.py` 组织召回计划与定位读取，`other_language.py` 处理异语言候选。资料库检索服务负责全文/BM25、向量召回、融合和精排；后端按返回顺序使用 passage identity 和 `match_score`。

学生自己的资料库沿用查询改写、库选择上限、等待时间和来源放置策略；关键词召回计划使用 `vector_mode="disabled"`。服务标签沿用已授权的资料库名；服务契约不接受的名称会映射为 `kb-` 加名称 UTF-8 字节 SHA-256 的前 32 位十六进制，服务导入时必须使用同一标签。附件使用证据登记的对话附件库标签，后端核对账号和对话后，经 `lib.search.v2` 做关键词召回与精排，不用向量；异语言候选从服务读入同一次查询计划。

服务请求失败会作为检索不可用返回，不作为“没有材料”处理，也不会触发网页补搜。`score` 是匹配程度，不是正确概率。`DEEPTUTOR_KB_HYBRID_WEB_THRESHOLD` 仍由后端用于弱匹配和网页补搜判断。连接服务使用 `LIBRARY_SEARCH_SERVICE_URL` 和 `LIBRARY_SEARCH_TOKEN`。

## 后端解析与读取

后端保留解析、切段和解析缓存签名：`document_parsing.py` 的 `LibraryDocumentParser` 产出段落交给服务，`chunking.py` 定义切段参数，`parse_signatures.py` 保存解析缓存签名，`tokenizer.py`、`slides.py`、`section_view.py` 和 `errors.py` 供判定、目录读取和错误处理使用。后端不直接打开全文索引 SQLite 文件；按资料列段落、读文档清单、读段落引用和读图走 `deeptutor/services/rag/library_search_readers.py`（经 `lib.read.v1`）。

## 建向量索引

向量索引由本服务维护，通过 `POST /internal/lib/rebuild`（`lib.rebuild.v1`）按库标签触发重建。后端不再提供本地构建脚本；重建期间检索继续使用旧向量。
