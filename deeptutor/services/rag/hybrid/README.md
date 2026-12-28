# hybrid：检索编排

`search.search_kb()` 保留后端的查询改写、语言 lane、概念计划、学科范围、定位读取、图表选择和网页补搜策略。它将一组关键词查询、文档权重与范围、定位段落、学科补位和排除条件合并成一个 `lib.search.v1` 请求。检索服务负责全文/BM25、向量召回、融合和精排，后端按返回顺序使用 passage identity 和 `match_score`。

学生自己的资料库沿用查询改写、库选择上限、等待时间和来源放置策略；关键词召回计划使用 `vector_mode="disabled"`。服务标签沿用已授权的资料库名；服务契约不接受的名称会映射为 `kb-` 加名称 UTF-8 字节 SHA-256 的前 32 位十六进制，服务导入时必须使用同一标签。附件候选目前仍在后端生成，使用 `lib.rerank.v1` 评分。服务请求失败会作为检索不可用返回，不作为“没有材料”处理，也不会触发网页补搜。

`score` 是匹配程度，不是正确概率。`DEEPTUTOR_KB_HYBRID_WEB_THRESHOLD` 仍由后端用于弱匹配和网页补搜判断。连接服务使用 `LIBRARY_SEARCH_SERVICE_URL` 和 `LIBRARY_SEARCH_TOKEN`。

## 建向量索引

```bash
python scripts/build_kb_dense_index.py --kb <库> --kb-base-dir <data>/knowledge_bases
```

`--version` 选版本，默认最新的可用版本。`--embed-url`、`--embed-model`、`--key-env` 优先于环境变量，本机不要密钥的端点用 `--key-env ''`。

- 只读已发布的关键词索引，不改它，也不解析原书。同一版本同时只能有一个在建。
- 中断后重跑同一条命令会接着做；`--restart` 从头来，旧的进度改名保留。
- 进度文件每个片段约占 4 KB，事先留够磁盘。旧索引和进度不会自动清理，确认没有进程在用再删。
- 重新导入或增删片段后，索引和内容对不上，会退回关键词结果，要重建。

此索引构建命令仍用于迁移期的索引写入；检索时后端不再加载或扫描它。索引在关键词索引的同一个目录，由 `bge_m3.numpy.manifest.json` 指向，它最后写入。被它指向的文件不能再改。向量每维压成 1 字节。

有的索引是从旧的 FAISS 格式转来的，清单的 `source` 不是 `native`。索引格式迁移完成前，写入和转换工具仍会读取旧清单 `bge_m3.manifest.json` 及其编号文件。
