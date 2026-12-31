# 资料库检索服务

这个独立程序属于证据上下文，提供健康检查、状态、检索、精排和资料写入接口；HTTP 请求和响应以仓库根目录的 `contracts/CONTRACTS.md` 中 `lib.*` 约定为准。

## 目录

| 路径 | 内容 |
|---|---|
| `app.py` | FastAPI 应用与 HTTP 入口 |
| `config.py` | 运维环境配置及启动校验 |
| `runner.py` | FAISS、SQLite 等阻塞调用的线程池入口 |
| `backfill.py` | 写入和启动触发的逐库向量补算 |
| `contracts.py` | 由服务导出的 Pydantic 契约模型 |
| `storage/` | 唯一允许访问 SQLite 的层 |
| `search.py`、`ranking.py`、`model_client.py` | 全文检索、结果融合、向量化和精排 |
| `storage/index_manager.py` | 启动索引载入及索引状态 |

## 存储

服务通过 `LibraryRegistry` 把不透明库标签映射到配置的数据目录下的单个 SQLite 文件。每个文件保留现有 `chunks`、FTS 和 visual 表；服务只新增 `library_documents`、`library_passages`、`library_vectors`、`library_vector_parameters`。新写入的资料号和段号按后端契约原样保存。`library_passages.internal_chunk_id` 连接全文 `chunks.id`，持久化的服务级序列表分配唯一 63 位 `row_id` 供 FAISS 使用，跨库移动时服务编号和 FAISS row id 都不变。

历史全文索引的资料号来自库内路径，段号由资料号和段内容计算；相同文件放进两个库会重复。一次性导入时，服务表中的历史资料号和段号分别用 UUIDv5 确定：对固定命名空间下的 `gradus-library-import-v1`、库标签、编号类别和旧编号计算 UUID，字段之间用 NUL 分隔。类别和库标签都参与计算，因此同一个旧编号在两个库会得到不同的新 UUID，重复运行仍得到相同结果。`service-row-ids.sqlite3` 中的 `library_id_map` 保存 `(库标签、编号类别、旧编号) → 新编号`，只供迁移脚本重写引用，不出现在 HTTP 契约中。全文 `chunks`、FTS 和 visual 表保持原编号不动；映射把它们和服务表中的新编号对应起来。

`LIBRARY_SEARCH_DATA_DIR` 配置服务数据目录。导入既有版本时，先把后端发布版本的全文数据库连同未合并的日志复制到这个目录下的暂存文件 `<标签>.sqlite3.partial`，在暂存文件上导入，完成后才改名为该标签自己的库文件 `<标签>.sqlite3`；服务不载入暂存文件，后端的版本目录不改。服务容器只挂载自己的数据目录，打不开后端的库目录，而且服务是库文件唯一的写者，所以不登记后端的文件位置；早先原地导入登记在目录表里的位置，重新导入时删去。服务级目录表和编号序列共用 `service-row-ids.sqlite3`，备份时应与各库文件一起保存。

向量行保存 SQ8 原始字节及其内容 SHA-256。`library_passages.vector_pending` 记录启用向量但尚未补算完成的段。存储层可列出待补算段、在核对当前内容指纹后写入编码，并在编码仍与当前内容一致时清除待补算标记。启动载入时只接收当前段内容指纹吻合、资料启用了向量且没有待补算标记的行，所以待补算段只参加关键词检索。状态里的 disabled、complete、backfilling 数量按资料统计；一份资料只要有一个段待补算，就计入 backfilling。centroid、每维最小值和范围、维度及模型标识存在每库一行参数表。FAISS 以 IVF1、SQ8、内积建立内存索引，直接把原始 codes 放入 inverted list，不解码或重新编码。

向量载入和跨库移动按 `row_id` 顺序读取，保证同一批编码在重启或移动后顺序确定。

服务写入连接使用 SQLite rollback journal 与 `synchronous=FULL`。跨库移动通过单个连接 `ATTACH` 目标文件并在同一事务提交资料、段、FTS、visual 定位、向量和资料设置。SQLite 对多个已附加数据库的崩溃原子提交依赖 rollback journal；WAL 不能提供这个保证。迁移脚本只新增向量表内容，dry-run 不写数据库，可重复执行，原 `.npy` 保留到回退期结束。

资料编号全服务唯一，库标签只是逻辑分组；有附件的对话各有一个对话附件库，删对话时应删整个库，避免空标签和库文件越积越多。`add_document` 在一个事务内替换资料的全文、图表和段记录，同时删除被替换段的旧向量；`remove_document` 原子删除全文和向量，资料编号为 null 时清空该标签下的资料并保留空库。`delete_library`（`lib.delete_library.v1`）则移除整个库标签、其所有资料/段落/向量/图表定位、SQLite 文件和服务目录登记；重复删除成功返回 `removed=false, passage_count=0`。删除和索引更新按库串行，服务进程中的 FAISS 索引同步移除；删除后检索该标签返回 `library_not_found`，待补算任务遇到已删除库会跳过。提交后只从内存索引移除已失效的段，补算完成后只读取并追加新编码，未改动的段始终保留向量召回。FAISS 扫描和内存索引修改通过同一把锁隔开。

加书成功后立即返回，不等待外部向量接口。补算按库标签合并：等待已进入接口的写入完成后读取待补算段；任务运行中再有写入，就记录该标签需要再跑一轮，同一轮里的多次写入只触发一轮后续补算。没有定时等待或轮询。失败只记警告并保留待补算标记，下次加书或服务启动时接着算；旧快照中的段已被替换、删除或移走时跳过它，不写回旧编码。重启从已提交的全文、编码和待补算标记恢复。

移动创建目标文件前，服务级目录表文件中的 `move_targets` 持久记录源、目标位置。失败后先恢复 SQLite 日志，再删除本次创建且仍无资料、全文、图表、向量或参数的目标文件；重启时首次读取目录也执行同样恢复。既有空库和已提交的非空目标保留。移动和恢复持有同一个进程间文件锁，避免恢复误删尚在移动的空目标。目录表中的恢复记录和锁文件属于服务元数据，不是库标签。只读导入 dry-run 不执行恢复，也不创建目录或锁文件。

旧导出没有每段指纹，导入时必须先核对清单中的全文快照指纹，再把当前每段指纹与原编码一起保存；快照不符就拒绝导入。此校验只用于一次性迁移，服务启动和检索不依赖整库指纹。重复导入校验编码与参数均相同后不写入，也不刷新时间戳。

## 检索

后端的检索计划、调用边界和失败处理见[后端检索编排](integration.md)。

`/internal/lib/search` 接收后端写好的一个 `SearchPlan`。每条 `keyword_queries` 按计划顺序独立执行全文检索（SQLite FTS5），取 `recall_count` 条命中。构造查询前会去掉高频英文停用词（混合大小写及中英混排查询中的大写标识如 `vitamin A`、`matrix I`、`NOT gate`、`维生素 A`、`矩阵 I`、`NOT 门` 予以保留；整条查询全是停用词时回退原词，避免返回空结果）。对实时行数 `>= 1,000` 段的大库，先执行一次多词 `AND` 查询，命中不足时再退回 `OR` 查询并按常量上限过滤高频词（`OR_FALLBACK_MAX_DF = 80,000`，与总段数无关）；若所有词均超过上限，依次尝试相邻词对 `AND` 与常量候选上限（`OR_FALLBACK_CANDIDATE_CAP = 20,000`）打分，避免 `bm25()` 扫描近乎全库的倒排表。存在资料、页码或行排除范围时，若过滤后命中不足则在该范围内重试全词 `OR`，保证范围内命中的高频词不丢失。资料权重、资料范围和行排除条件在 SQLite FTS5 `bm25()` 排序和 `LIMIT` 截断前应用。关键词列表和保留的定位段按 RRF 合并；可选学科补搜同样以 RRF 合并宽查询结果并补足候选缺口。服务对原问题执行一次向量召回，再以 RRF 合并、按资料范围稳定分层、按同一资料和页内正文去重、截断，并只精排一次。`keyword_groups` 计划跳过向量召回，按正文分组精排后展开副本。`/internal/lib/rerank` 只给后端已选出的段落排序，最多 200 条并按 50 条一批传给模型服务。查询改写、权限和来源选择仍由后端负责。

降级策略如下：向量阶段失败（索引缺失、加载中、损坏、模型不匹配或向量服务不可用）时，按库记录向量降级并保留可用向量结果，仍对关键词（或已融合）候选执行精排；只有精排本身失败时才退回关键词顺序并返回空匹配分。失败原因在 `degradations` 中说明，并按库记录警告日志（不含查询词和正文）；每条的 `behavior` 写本次实际做了什么：精排成功时向量降级记 `keyword_and_rerank`，精排也失败时记 `keyword_only`。后端只在有 `stage=rerank` 的降级时把匹配判为没测出；只丢了向量召回的，照常按精排分判断，并在交给讲解的说明里写明语义召回不可用。精排按 50 条分批并发调用，并共用单次总超时预算（`LIBRARY_SEARCH_TIMEOUT`）。SQLite 与 FAISS 工作经有界线程池运行。

### 各种情况下的降级行为

| 情况 | `reason_code` | 向量召回 | 关键词召回 | 精排 / `match_score` | 日志记录 |
|---|---|---|---|---|---|
| 没建（已启用向量但尚无索引） | `vector_index_missing` | 跳过该库 | 正常 | 正常执行，返回 `match_score` | 按库记录警告（`stage=vector`） |
| 补算中（部分段仍待补算） | 无（不触发整库降级） | 已完成段正常召回 | 正常（含待补算段） | 正常执行，返回 `match_score` | 不记降级警告 |
| 损坏（索引文件或数据不可读） | `vector_index_corrupt` | 跳过该库 | 正常 | 正常执行，返回 `match_score` | 按库记录警告（`stage=vector`） |
| 模型不符（索引与配置模型不一致） | `vector_model_mismatch` | 跳过该库 | 正常 | 正常执行，返回 `match_score` | 按库记录警告（`stage=vector`） |
| 外部向量服务不可用 | `vector_service_unavailable` | 跳过受影响库 | 正常 | 正常执行，返回 `match_score` | 按库记录警告（`stage=vector`） |
| 载入中（启动预加载未完成） | `service_loading` | 跳过该库 | 正常 | 正常执行，返回 `match_score` | 按库记录警告（`stage=vector`） |
| 精排失败（不可用或超时） | `rerank_service_unavailable` | 不受影响 | 正常 | 退回关键词顺序，`match_score` 为 `null` | 按实际提供候选的库逐库记录警告（`stage=rerank`）；`/internal/lib/rerank` 无库标签时记 `<none>` |

检索模型的运维配置均从服务环境读取：`LIBRARY_SEARCH_EMBED_URL`、`LIBRARY_SEARCH_RERANK_URL`、`LIBRARY_SEARCH_EMBED_MODEL`、`LIBRARY_SEARCH_RERANK_MODEL`、`LIBRARY_SEARCH_API_KEY_ENV`、`LIBRARY_SEARCH_CONCURRENCY`、`LIBRARY_SEARCH_QUEUE_SIZE`、`LIBRARY_SEARCH_ATTEMPTS` 和 `LIBRARY_SEARCH_TIMEOUT`。前四项分别给出端点和模型标识；令牌值只在请求时从 `LIBRARY_SEARCH_API_KEY_ENV` 指定的环境变量读取，不写日志。未设置时默认变量名为 `LIBRARY_SEARCH_API_KEY`。重试次数、超时、并发和排队上限沿用原有默认值。全文检索直接使用 SQLite FTS5 内置 `bm25()` 打分，不再需要额外缓存或 `b` 参数配置。

跨库移动在一个 rollback-journal 事务中提交。目标还没有向量，或目标与源的 SQ8 参数相同时，原样带走编码；目标没有向量时采用源参数。若目标已有向量且参数不同，移动仍提交，但丢弃移动资料的旧编码，并把启用向量的段标成待补算。单组 IVF1/SQ8 参数无法解释另一组参数；待补算让目标索引保留自己的量化参数，同时新移入的资料仍可被关键词检索，后续补算沿用新资料的正常路径。

一次性导入命令和删除条件见 [`scripts/migrate/README.md`](../scripts/migrate/README.md)。

SQLite 和 FAISS 文件只在 `storage/` 里读写；HTTP、检索和写入流程只调用本层公开的函数，不直接导入 `sqlite3`。`storage/` 里，`library.py` 管库标签、持久编号、附加表、待补算段和跨库事务；`vectors.py` 原样装载 SQ8；`index_manager.py` 管启动装载和逐库状态。修改公开入口时补行为测试，尤其保留指纹核对和跨文件崩溃恢复的验证。

## 运行

使用 Python 3.14（带 GIL）和本目录固定运行依赖。开发与测试环境另外安装 `requirements/library-search-service-dev.txt`。设置 `LIBRARY_SEARCH_TOKEN` 后运行：

```bash
uvicorn library_search_service.app:app --host 0.0.0.0 --port 8000
```

`LIBRARY_SEARCH_TOKEN` 必须配置。`LIBRARY_SEARCH_WORKER_THREADS` 默认 `4`，`LIBRARY_SEARCH_OMP_THREADS` 默认 `1`；二者是运维配置，必须为正整数。默认值基于下方 4 核受限的合成压测确定：`workers=4, omp=1` 与 `workers=4, omp=2` 表现相近（远好于 `workers=8` 在 4 核下的执行争用），选 `(4, 1)` 以避免 OpenMP 线程超订。FAISS/OpenMP 和 SQLite 阻塞调用走线程池；外部 HTTP 调用应直接异步等待。

## 压测

`benchmark.py` 通过存储层公开接口生成确定性的合成语料（不直接导入 `sqlite3`），并使用可配置延迟的进程内模拟 embed/rerank 传输层测量单路、并发与阶段耗时拆分。FTS5 与 FAISS 列统计的是工作线程内的纯执行时间（不含线程池排队），`total` 列统计完整的端到端耗时（含排队与模型等待）：

```bash
# 并发与线程扫描（带 1024 维 SQ8 向量，50 ms 模拟模型延迟）
taskset -c 0-3 python -m library_search_service.benchmark \
  --passages 50000 --passages-per-doc 1000 \
  --concurrency 8 --thread-sweep 4:1,4:2,8:1 \
  --model-latency-ms 50 --repeats 2

# 教材库规模的并发与线程扫描（330,000 段）
taskset -c 0-3 python -m library_search_service.benchmark \
  --passages 330000 --passages-per-doc 1000 \
  --concurrency 8 --thread-sweep 4:1,4:2,8:1 \
  --model-latency-ms 50 --repeats 4

# 2 倍教材规模纯 FTS5 延迟检查（简洁查询与高频英文停用词长句；可加 --compare-unfiltered 对照未过滤版本）
taskset -c 0-3 python -m library_search_service.benchmark \
  --passages 660000 --passages-per-doc 2000 \
  --scale-check --compare-unfiltered --scale-threshold-s 0.5 --repeats 2

# 自动并发回归门槛（合并 5 轮 × 8 组查询 × 8 次重复 = 320 个样本）
taskset -c 0-3 python -m library_search_service.benchmark \
  --passages 330000 --passages-per-doc 1000 \
  --concurrency 8 --thread-sweep 4:1 \
  --model-latency-ms 50 --repeats 8 \
  --check-rounds 5 --concurrency-check \
  --concurrency-threshold-ms 680
```

### 实测结果（CPython 3.14，`taskset -c 0-3` 四核限制）

50,000 段合成语料（含 1024 维 SQ8 向量，每次 embed/rerank 模拟延迟 50 ms，单组 `n=16`；FTS/FAISS 为工作线程内执行时间）：

| 并发 | `workers` | `omp` | 总 p50 (ms) | 总 p95 (ms) | FTS p50/p95 (ms) | FAISS p50/p95 (ms) | 模型 p50/p95 (ms) | QPS |
|---|---|---|---|---|---|---|---|---|
| 1 | 4 | 1 | 151.11 | 162.72 | 28.58 / 36.67 | 8.46 / 10.32 | 100.34 / 100.62 | 6.58 |
| 8 | 4 | 1 | 190.75 | 266.44 | 33.25 / 45.06 | 21.37 / 36.10 | 102.01 / 104.13 | 34.93 |
| 1 | 4 | 2 | 147.83 | 153.91 | 26.41 / 32.28 | 7.91 / 9.75 | 100.31 / 101.84 | 6.73 |
| 8 | 4 | 2 | 195.35 | 256.05 | 33.06 / 44.31 | 23.38 / 34.90 | 102.34 / 105.84 | 35.37 |
| 1 | 8 | 1 | 146.62 | 154.58 | 26.26 / 34.14 | 7.90 / 8.67 | 100.29 / 100.40 | 6.75 |
| 8 | 8 | 1 | 170.68 | 264.63 | 37.69 / 86.63 | 16.34 / 56.46 | 102.00 / 105.57 | 37.26 |

教材库规模并发扫描（330,000 段合成语料，含 1024 维 SQ8 向量；embed 与 rerank 各模拟 50 ms；每种配置 `n=32`；同一组简洁查询）：

| 并发 | `workers` | `omp` | 总 p50 (ms) | 总 p95 (ms) | FTS p50/p95 (ms) | FAISS p50/p95 (ms) | 模型 p50/p95 (ms) | QPS |
|---|---|---|---|---|---|---|---|---|
| 1 | 4 | 1 | 185.81 | 193.16 | 16.96 / 19.39 | 57.50 / 64.52 | 100.30 / 100.36 | 5.37 |
| 8 | 4 | 1 | 465.76 | 603.53 | 19.20 / 40.86 | 206.50 / 256.91 | 101.87 / 104.25 | 15.30 |
| 1 | 4 | 2 | 186.61 | 199.07 | 17.44 / 19.96 | 58.10 / 71.33 | 100.31 / 100.37 | 5.31 |
| 8 | 4 | 2 | 471.27 | 589.33 | 19.18 / 27.95 | 207.82 / 250.08 | 102.87 / 106.22 | 15.50 |
| 1 | 8 | 1 | 186.06 | 193.19 | 17.05 / 20.27 | 58.00 / 65.21 | 100.29 / 100.48 | 5.36 |
| 8 | 8 | 1 | 488.74 | 595.99 | 18.92 / 85.01 | 355.94 / 394.15 | 101.23 / 103.33 | 15.03 |

该规模下三种线程配置的 8 路总 p95 接近（589–604 ms）；保留默认 `workers=4, omp=1`，因为与最快配置差异很小且不会让 FAISS/OpenMP 线程数超过四核预算。自动并发检查对 5 轮各自 64 个请求的逐请求端到端耗时做合并 nearest-rank p95，默认门槛为 **680 ms**；不能只看单轮 p95。此阈值是本机基准、同硬件和固定合成数据条件下的比较门槛，不是适用于所有生产硬件的 SLA。

稳定性与坏路径对照（CPython 3.14、`taskset -c 0-3`、330,000 段、8 路并发、4:1、每次模型调用模拟 50 ms；每轮 `n=64`，合并 `n=320`）：

| 路径 | 5 轮各自总 p95 (ms) | 合并总 p95 (ms) | 与 680 ms 门槛 | 结果 |
|---|---|---:|---:|---|
| FAISS 在线程池 | 610.97 / 632.55 / 610.43 / 582.81 / 669.13 | 624.16 | 55.84 ms 余量 | PASS |
| FAISS 在线程池（独立复跑） | 685.00 / 648.35 / 611.27 / 644.50 / 594.92 | 642.45 | 37.55 ms 余量 | PASS |
| benchmark-only 同步 FAISS 故障注入 | 714.80 / 702.63 / 726.19 / 735.32 / 715.60 | 725.90 | 超出 45.90 ms | FAIL（exit 1） |

坏路径复现只在 benchmark `TimingRunner` 中把 FAISS 调用同步放到事件循环执行，不改生产检索代码。验证门槛失败路径时可在上面的命令后增加 `--inline-faiss`；预期打印 `concurrency-check inline-faiss FAIL` 并返回退出码 1。通过路径打印 `concurrency-check PASS` 并返回 0。检查聚合 320 个请求而非单轮 64 个请求，降低 nearest-rank p95 被单个尾部样本主导的波动。

330,000 段、4:1 线程设置下，含向量导入、载入及 8 路检索的单进程峰值 RSS 为 1,319,428 KiB（约 1.26 GiB）；部署的 2 GiB 限额为进程和容器开销留出约 0.74 GiB。

可用 `/usr/bin/time -v` 复核该峰值 RSS（单进程、330,000 段合成语料、默认 4:1 线程配置、8 路并发）：

```bash
/usr/bin/time -v taskset -c 0-3 python -m library_search_service.benchmark \
  --passages 330000 --passages-per-doc 1000 \
  --concurrency 8 --thread-sweep 4:1 \
  --model-latency-ms 50 --repeats 4
```

在命令输出中读取 `Maximum resident set size`（单位 KiB）；该值应与上面的峰值 RSS 量级相符。语料由 benchmark 生成，保持为合成数据。

多规模合成语料纯 FTS5 压测（均经同一条 `run_workload` + `TimingRunner` 路径，单路 `workers=4, omp=1` 无排队，模型延迟 0 ms；1×/2× 为 `n=16`，10× 为 `n=8`）：

| 规模（段数 / 库大小） | 查询类型 | 阶段 | 总 p50 (ms) | 总 p95 (ms) | FTS p50/p95 (ms) | QPS | 阈值 |
|---|---|---|---|---|---|---|---|
| 1×（330,000 / 327.7 MB） | 简洁关键词 | 改后（常量上限） | 24.56 | 59.47 | 22.73 / 54.42 | 35.65 | — |
| 1×（330,000 / 327.7 MB） | 停用词密集长句 | 改前（未过滤） | 454.61 | 502.05 | 450.86 / 500.42 | 2.27 | — |
| 1×（330,000 / 327.7 MB） | 停用词密集长句 | 改后（常量上限） | 198.74 | 280.39 | 196.66 / 278.34 | 5.40 | — |
| 2×（660,000 / 644.9 MB） | 简洁关键词 | 改后（常量上限） | 38.84 | 46.47 | 36.19 / 44.25 | 25.07 | 通过（≤ 0.5 s） |
| 2×（660,000 / 644.9 MB） | 停用词密集长句 | 改前（未过滤） | 930.10 | 1030.44 | 928.15 / 1028.56 | 1.09 | 未通过 |
| 2×（660,000 / 644.9 MB） | 停用词密集长句 | 改后（常量上限） | 93.69 | 111.24 | 92.13 / 109.67 | 11.41 | 通过（≤ 0.5 s） |
| 10×（3,300,000 / 3,274.4 MB） | 简洁关键词 | 改后（常量上限） | 138.23 | 151.51 | 136.86 / 149.90 | 7.13 | — |
| 10×（3,300,000 / 3,274.4 MB） | 停用词密集长句 | 改前（未过滤） | 4570.53 | 5611.76 | 4569.00 / 5610.19 | 0.21 | — |
| 10×（3,300,000 / 3,274.4 MB） | 停用词密集长句 | 改后（常量上限） | 247.33 | 285.36 | 245.72 / 283.74 | 4.26 | 通过（≤ 0.5 s） |

10× 规模目标：单路合成语料上停用词密集长句 FTS5 p95 **≤ 500 ms**（实测 **283.74 ms**，较未过滤 5,610.19 ms 快 **19.77×**；`_bounded_or_candidates` 限制了进入 `bm25()` 打分的候选基数上限 `OR_FALLBACK_CANDIDATE_CAP = 20,000`，在 1×→2×→10× 实测中停用词长句 p95 为 `278.34 ms → 109.67 ms → 283.74 ms`；简洁关键词经 `AND` 快路径从 1,839.69 ms 降至 **149.90 ms**）。

标注集 Top-10 命中率与延迟对比（纯 FTS5，100 题：英文 50 + 中文 50；2× 倍增语料通过复制段落并改写编号与对应相关段标签构造）：

| 语料规模 | 查询组 | 阶段 | Top-10 命中（英文 / 中文） | p50 (ms) | p95 (ms) | 0.5 s 阈值 |
|---|---|---|---|---|---|---|
| 1×（333,122 段） | 学生原问句 | 改前（未过滤） | 83/100（39/50 / 44/50） | 318.3 | 588.3 | 未通过 |
| 1×（333,122 段） | 学生原问句 | 改后（去停用词） | 84/100（40/50 / 44/50） | 93.5 | 220.6 | 通过 |
| 2×（666,244 段） | 学生原问句 | 改前（未过滤） | 77/100（36/50 / 41/50） | 723.5 | 1377.0 | 未通过 |
| 2×（666,244 段） | 学生原问句 | 改后（常量上限） | 79/100（38/50 / 41/50） | 196.2 | 431.2 | 通过 |
| 2×（666,244 段） | 真实检索词 | 改前（未过滤） | 73/100（36/50 / 37/50） | 40.2 | 288.8 | 通过 |
| 2×（666,244 段） | 真实检索词 | 改后（常量上限） | 77/100（36/50 / 41/50） | 50.5 | 130.8 | 通过 |

选定策略与舍弃方案：

- **已采用：SQLite FTS5 原生 `bm25()` + 高频英文停用词过滤（保留混合大小写及中英混排学术标识如 `vitamin A`、`matrix I`、`NOT gate`、`维生素 A`、`矩阵 I`、`NOT 门`；全为停用词时回退原词）+ 大库 `AND` 优先、常量词频上限（`80,000`）与全高频词对 `AND` / 常量候选上限（`20,000`）回退，并保留范围内重试。**
- **未采用：在常规 `bm25()` 之前全局做无序 `LIMIT` 候选截断。** 实测 2000 / 5000 候选上限虽能把延迟压到 ~55–65 ms，但 Top-10 命中率暴跌至 6/100 与 8/100。
- **未采用：只保留最稀有的 3–5 个词（`rarest-k`）。** 学生原句常含 1–2 个拼写或口语低频词，2× 标注集上 Top-10 命中率从 77/100 跌至 25–39/100。
- **未采用：按语料规模放大 `bm25_cache` 或调整 SQLite `cache_size` / `mmap_size`。** `bm25_cache` 已移除；在页缓存热态下把 `cache_size` 调至 64 MB 或开启 `mmap_size` 对 FTS5 `bm25()` CPU 耗时无明显改善。

## 测试

```bash
python -m pytest -q --confcutdir=tests/library_search_service tests/library_search_service
python -m pytest -q --noconftest tests/checks/test_library_service_boundaries.py
python library_search_service/export_contracts.py --check
```

容器从仓库根目录构建：`podman build -f library_search_service/Dockerfile -t gradus-lss:dev .`。
