# hybrid：混合检索

课本文字材料的检索：同时按关键词和按意思找，合起来再精排。入口是 `search.search_kb()`，由 `CheapFirstPipeline.search()` 调用。选图和题库不经过这里。

## 怎么找

1. 关键词：把问题改写成检索词，查 `tm_fts.sqlite3`，各条结果按名次融合，取前 100。
2. 按意思：用 bge-m3 求问题的向量，在向量索引里取前 100。限定的书目、已给过的段落和答案页，在这里同样排除。
3. 两份名次用 RRF 合并（`k=60`），取前 50 条送去精排。学科对口的始终排在补位的前面。
4. 精排给每条 0–1 的匹配分。这门课的书加 0.02，只影响排序，不改返回的分数。
5. 检索词分中英两路，中文问题也找得到英文书。学生自己的资料库另走 `own_libraries.py`，只按关键词找，再把另一种语言的片段直接送去精排（`other_language.py`）。

`score` 是匹配程度，不是正确的概率，也不说明材料够不够用。`concept_coverage` 里的 `covered`，只表示这个概念至少有一条材料达到门槛。

**少了哪一步就退回关键词结果。** 没有索引、没配端点或密钥、排队满了、请求失败或时间不够时，按关键词的名次返回，`score` 为空，日志是 `kb_hybrid_degraded code=<原因>`，原因也写进 `retrieval.warnings`。不返回只做了一半的排序。

默认门槛 0.5 没有按题目逐条校准过。

## 配置

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `DEEPTUTOR_KB_EMBED_URL`、`DEEPTUTOR_KB_RERANK_URL` | 空 | 向量和精排的完整地址，不会自动加路径；缺一个就只用关键词 |
| `DEEPTUTOR_KB_EMBED_MODEL` | `BAAI/bge-m3` | 建索引和查询必须相同 |
| `DEEPTUTOR_KB_RERANK_MODEL` | `BAAI/bge-reranker-v2-m3` | |
| `DEEPTUTOR_KB_API_KEY_ENV` | `SILICONFLOW_API_KEY` | 存放密钥的变量名；设成空表示不需要密钥 |
| `HYBRID_DENSE_THREADS` | 4 | 扫描向量的线程数，1–32 |
| `DEEPTUTOR_KB_HYBRID_CONCURRENCY`、`_QUEUE_SIZE` | 2、64 | 同时请求数和排队上限，向量与精排共用 |
| `DEEPTUTOR_KB_HYBRID_ATTEMPTS`、`_TIMEOUT` | 4、15 | 最多请求几次（遵守 `Retry-After`）；单次超时秒数 |
| `DEEPTUTOR_KB_HYBRID_WEB_THRESHOLD` | 0.5 | 匹配分的门槛，也决定要不要补搜网页 |

清单只记模型名，查不出两个服务的同名模型权重是否相同。换服务后要重新测量。

## 建向量索引

```bash
python scripts/build_kb_dense_index.py --kb <库> --kb-base-dir <data>/knowledge_bases
```

`--version` 选版本，默认最新的可用版本。`--embed-url`、`--embed-model`、`--key-env` 优先于环境变量，本机不要密钥的端点用 `--key-env ''`。

- 只读已发布的关键词索引，不改它，也不解析原书。同一版本同时只能有一个在建。
- 中断后重跑同一条命令会接着做；`--restart` 从头来，旧的进度改名保留。
- 进度文件每个片段约占 4 KB，事先留够磁盘。旧索引和进度不会自动清理，确认没有进程在用再删。
- 重新导入或增删片段后，索引和内容对不上，会退回关键词结果，要重建。

索引在关键词索引的同一个目录，由 `bge_m3.numpy.manifest.json` 指向，它最后写入。被它指向的文件不能再改。向量每维压成 1 字节，用 NumPy 直接扫描全部片段，不依赖 FAISS。

有的索引是从旧的 FAISS 格式转来的，清单的 `source` 不是 `native`。它仍要读旧清单 `bge_m3.manifest.json` 和它指向的编号文件，这两个不能删。

`numpy_dense.py` 按 FAISS 的规则处理同分的先后，结果和旧索引在误差内一致。`scripts/measure_dense_retrieval.py` 用来测量检索效果。

## 载入索引

载入时要核对索引和内容对得上，这一步读全部片段，大库要读很久。读出的结果记在同目录的 `bge_m3.fingerprint.json`，连同数据库和 `-wal` 两个文件的设备号、inode、大小、修改时间与变更时间。下次进程启动，这些都没变就直接用；变了，或者文件坏了、读不了，就再读一遍。文件刚改过两秒内读出的结果不记，因为同一个时钟刻度里再改一次，修改时间可能不变。用记下的结果之前，读完它还要再看一次文件，防止中间有写入。变更时间改不回去，所以把修改时间改回原值也看得出来；看不出来的是时间精度粗于两秒的文件系统，和往回调超过两秒的系统时钟。这个文件随时可以删。

应用启动后，`preload.py` 在后台依次载入各共享库当前版本的索引，课本库在前，并把向量文件读一遍，放进系统的文件缓存。它不拖住启动和健康检查，失败只记警告。预载还没轮到的库，第一次检索自己载入；正在载入的库，检索等它载完，不重复读。一个进程最多同时保留 16 个载入的索引。
