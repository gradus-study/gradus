# rag

证据的主要代码：资料库、找材料、课本里的图。职责、接口和用词见 [AGENTS.md](AGENTS.md)。

资料进入库的 `raw/` 时，经 `knowledge.staging.stage_source` 登记资料编号，不受解析结果影响；列文件和书目只读登记表，未登记的存量原文件须先运行资料编号迁移。移动和删除在同一个 `metadata.json` 锁内同步修改原文件和登记表，删除检索服务中的书在锁外执行。

| 位置 | 内容 |
|---|---|
| `pipelines/` | 后端的检索编排、解析与切段；全文检索和排序由独立的资料库检索服务执行 |
| `pipelines/library_search/search.py`、`own_libraries.py`、`recall.py`、`other_language.py` | 后端的检索编排，见[编排说明](../../../library_search_service/integration.md) |
| `pipelines/library_search/document_parsing.py`、`chunking.py`、`parse_signatures.py`、`tokenizer.py`、`slides.py`、`section_view.py`、`errors.py` | 解析、切段、解析签名、分词、幻灯片和章节标题等后端仍要用的部分；全文索引只由检索服务读写，后端不打开索引文件 |
| `visual_assets.py`、`visual_asset_index.py`、`source_visuals.py`、`source_pages.py` | 课本里的图和原页 |
| `attachment*.py` | 对话附件 |
| `opening_index.py` | 让大的 PDF 很快打开的“打开索引”，和检索索引无关 |

## 课本里的图

解析时得到的图存在资料库的 `visual_assets/`，和检索索引分开。每张图有固定的 ID，记录原文件的哈希、页码、图注和附近的文字。新图存成 WebP：公式和颜色少的无损，其余质量 90。

- 图从 `/api/knowledge-bases/<库>/visual-assets/<ID>` 读，要检查权限。读出来都要核对大小、类型和哈希。
- 没有提取到图，不代表原文没有图：纯矢量图和没识别的扫描页会漏。这时用 `source_pages.py` 直接渲染 PDF 原页。
- 原文件变了，旧的引用要报告“已变化”或“不存在”，不能指向新内容。
- 图注相同但来自不同文件时，是有歧义，要让对方选。
- 模型看不了图时，要明说它没看到图，只给图注和文字。

### 读清单

`visual_assets/manifest.json` 会很大，整份解析要占它几倍的内存。所以逐条流式读，只在内存里留一个小索引，最多两份、96 MiB。

- 手上已经有数据库里那一行时，用 `read(asset_id, row=…)`，不碰清单。没有时用 `resolve()`；要扫描用 `iter_records()` 或 `find()`。
- 不要写 `dict(store.records())`，它对每个键重新打开一次文件；要整份复制用 `.items()`。
- 新增 `read()` 的调用，要么带 `row=`，要么在 `tests/services/rag/test_visual_asset_callers.py` 的名单里写明理由。
- 写入、删除和移动仍会重写整份清单。

| 状态 | 什么时候 | 会记住吗 | HTTP |
|---|---|---|---|
| `OK` | 图在，核对通过 | 会 | 200 |
| `NOT_FOUND` | 清单完整，里面没有 | 到清单变化为止 | 404 |
| `INVALID` | 文件在，但核对不通过 | 不会 | 500 |
| `ABSENT` | 还没有清单 | 1 秒 | 404 |
| `CORRUPT` | 清单损坏 | 到清单变化为止 | 503 |
| `UNAVAILABLE` | 暂时读不了 | 不会，隔 250 毫秒再试 | 503 |

**只有确认不存在，才记成“没有”。** 一次读盘出错不能让整个库一直报 404。

## PDF 的打开索引

很多 PDF 把所有页挂在同一个节点下，PDF.js 要先读遍每一页的字典才能显示第一页。打开索引是接在原文件后面读的一小段：分好组的页目录，加一张压缩的对象位置表。

- 存在资料库的 `.opening/`，可以随时删掉重建。`.tail` 是索引，`.refused` 写着这份文件为什么不能做。原文件从不改动。
- 1 MB 以上的 PDF 才做：文件一进资料库就在后台做（`files_added`，主要挂在 `DocumentAdder.add_documents` 和新建资料库的 `process_documents`；存进识别队列和移动文件不经过这两处，另外各挂一次）；还没做好就被打开的，最多等 2.5 秒。以前就有的书在后端启动后补一遍。原文件变了就重做，删文件时一起删。
- 阅读器用 `/api/knowledge-bases/<库>/files/<文件>?opening_index=latest` 问有没有，从 `X-Opening-Index` 拿到版本，之后带着版本读。版本固定，读的中途长度不会变。
- **不带这个参数，拿到的总是原文件。** 下载和外部打开不要带：接起来的文件只给 PDF.js 看，别的阅读器可能认错页面大小。
- 有密码、有损坏、页数对不上的，一律不做，照旧读原文件。**宁可慢，不能少页或错页。**

## 建索引和恢复

每次建索引的过程记在资料库的 `.indexing-run.json`，由 `deeptutor/knowledge/indexing_run.py` 管理。

- 每个文件分别记成功或失败，可以只成功一部分。中断后不清楚的就是“不清楚”，不算成功。
- 进度到了最后一批，不等于索引可用。新版本检查通过后才换上，失败时原来的版本照样能查。
- 建索引期间原文件变了，这次的结果不发布。
- 重试会复用解析缓存，条件是原文件和解析设置都没变，而且缓存里确实有内容。换嵌入模型只重建向量，不重新解析。
- 取消要等到安全的位置才生效。
- `GET /api/knowledge-bases/<库>/indexing-readiness` 只检查格式和配置，不下载模型、不发请求，不能保证后面一定成功。
