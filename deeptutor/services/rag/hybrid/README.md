# hybrid：检索编排

`search.search_kb()` 保留后端的查询改写、语言 lane、概念计划、学科范围、定位读取、图表选择和网页补搜策略。它将一组关键词查询、文档权重与范围、定位段落、学科补位和排除条件合并成一个 `lib.search.v2` 请求。检索服务负责全文/BM25、向量召回、融合和精排，后端按返回顺序使用 passage identity 和 `match_score`。

学生自己的资料库沿用查询改写、库选择上限、等待时间和来源放置策略；关键词召回计划使用 `vector_mode="disabled"`。服务标签沿用已授权的资料库名；服务契约不接受的名称会映射为 `kb-` 加名称 UTF-8 字节 SHA-256 的前 32 位十六进制，服务导入时必须使用同一标签。附件使用证据登记的对话附件库标签，后端核对账号和对话后，经 `lib.search.v2` 做关键词召回与精排，不用向量；异语言候选从服务读入同一次查询计划。服务请求失败会作为检索不可用返回，不作为“没有材料”处理，也不会触发网页补搜。

`score` 是匹配程度，不是正确概率。`DEEPTUTOR_KB_HYBRID_WEB_THRESHOLD` 仍由后端用于弱匹配和网页补搜判断。连接服务使用 `LIBRARY_SEARCH_SERVICE_URL` 和 `LIBRARY_SEARCH_TOKEN`。

## 建向量索引

向量索引由 `library_search_service` 维护，通过 `POST /internal/lib/rebuild`（`lib.rebuild.v1`）按库标签触发重建。后端不再提供本地构建脚本；重建期间检索继续使用旧向量。
