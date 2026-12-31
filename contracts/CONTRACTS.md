# 程序之间的接口

后端（`deeptutor/`）、讲解（`tutor/`）和资料库检索服务（`library_search_service/`）是同一个仓库里的三个程序，只经这里的接口来往，不互相导入代码。接口文件只有这一份，各端都从这里读。

字段的类型、必填和长度以 schema 为准，本页不重复；这里写 schema 看不出来的：每个接口做什么、谁提供、谁来用、字段是什么意思、出错怎么办、怎么改。

## 文件在哪

| 位置 | 内容 |
|---|---|
| `contracts/*.json`，`tm.*`、`lib.*` 除外 | 后端提供的接口，由 `scripts/export_contracts.py` 从 pydantic 模型生成 |
| `contracts/tm.*.json` | 讲解提供的接口，由 `tutor/scripts/export_contracts.py` 生成 |
| `contracts/lib.*.json` | 资料库检索服务提供的接口，由 `library_search_service/export_contracts.py` 生成 |
| `contracts/examples/<接口>/<角色>.<情形>.json` | 样例，由对应提供方的导出脚本生成，内容都是编的 |
| `contracts/vendor/gradus-ocr/` | gradus-ocr 仓库接口的副本，以那边为准，不手改 |
| `web/contracts/schema/` | 浏览器用的接口，由 `scripts/export_frontend_contracts.py` 生成；TypeScript 类型在 `web/` 里用 `npm run contracts:generate` 生成 |
| [`browser-turn-protocol.md`](browser-turn-protocol.md) | 网页和后端之间一轮对话的协议，以及上传文件 |

镜像里只放 schema，在 `/app/contracts/`。

## 接口一览

| 接口 | 用途 | 提供 | 使用 |
|---|---|---|---|
| `tm.turn_request.v10` | 把一轮对话交给讲解 | 讲解 | 后端 |
| `tm.stream_event.v11` | 讲解边写边返回的事件 | 讲解 | 后端 |
| `tm.learning_event.v6` | 事件流里报告这轮学习情况的那一种 | 讲解 | 学务 |
| `tm.blueprint.v2` | 讲解内部的计划格式，不跨程序 | 讲解 | 只有导出和测试在用 |
| `deeptutor.course.v1` | 这一轮属于哪门课，随请求带去 | 学务 | 讲解 |
| `deeptutor.mastery_snapshot.v4` | 当前课程的学习进度与掌握情况，随请求带去 | 学务 | 讲解 |
| `deeptutor.learner_record.v1` | 每轮给规划器的掌握度、特点、自述和历史摘要 | 学务 | 讲解 |
| `dt.learner_record_detail.v1` | 按本轮摘要编号读取一条详细记录 | 学务 | 讲解 |
| `dt.about_me.v1` | 查学生写的“关于我” | 学务 | 讲解 |
| `dt.retrieval_search.v6` | 找文字材料 | 证据 | 讲解 |
| `dt.retrieval_figures.v4` | 按已找到的段落选图 | 证据 | 讲解有读取方法，还没有地方调用 |
| `dt.source_text.v3` | 读一份材料的全文或图片 | 证据 | 讲解 |
| `dt.session_source.v1` | 读本对话较早的原文 | 对话和账号 | 讲解 |
| `dt.error.v1` | 上面这些查询出错时的格式 | 后端 | 讲解 |
| `lib.search.v2` | 按库标识和后端写好的搜索计划做全文/向量召回、合并、一次精排，并返回排好的段 | 资料库检索服务 | 后端 |
| `lib.rerank.v1` | 给已召回的段落精排 | 资料库检索服务 | 后端 |
| `lib.add_document.v1` | 原子写入一本书和它的段落 | 资料库检索服务 | 后端 |
| `lib.remove_document.v1` | 删除一本资料或某标签下的全部资料 | 资料库检索服务 | 后端 |
| `lib.delete_library.v1` | 删除整个库标签及其资料 | 资料库检索服务 | 后端 |
| `lib.move_document.v1` | 在两个库标签间原子移动一份资料 | 资料库检索服务 | 后端 |
| `lib.rebuild.v1` | 手动重建一个库的向量索引 | 资料库检索服务 | 后端 |
| `lib.status.v2` | 查询服务版本和每个库的向量状态 | 资料库检索服务 | 后端 |
| `lib.read.v1` | 按段、按书读取全文索引内容和定位信息 | 资料库检索服务 | 后端 |
| `lib.error.v1` | 资料库检索服务错误格式 | 资料库检索服务 | 后端 |

还没有提供服务的草案有三个：`dt.retrieval.v3`、`dt.book_bibliography.v1`、`dt.session_source.v2`，见[草案](#草案)。

## 讲解向后端查询

### 地址和授权

| 地址 | 接口 |
|---|---|
| `POST /internal/tm/retrieval/search` | `dt.retrieval_search.v6` |
| `POST /internal/tm/retrieval/figures` | `dt.retrieval_figures.v4` |
| `POST /internal/tm/source/text` | `dt.source_text.v3` |
| `POST /internal/tm/session/source` | `dt.session_source.v1` |
| `POST /internal/tm/learning/about_me` | `dt.about_me.v1` |
| `POST /internal/tm/learning/record` | `dt.learner_record_detail.v1` |

每个请求都要两样东西：请求头里的 Bearer 令牌 `TM_RETRIEVAL_TOKEN`，证明是讲解在调用；请求里的 `grant`，由后端每轮签发，写明是哪个学生、哪个工作区、哪一轮、能用哪些共享资料库。`grant` 对讲解不透明，原样带回。没有配置凭据时，这组接口不会挂上。

看谁的数据只由 `grant` 决定。请求里的用户、工作区和轮次必须和它一致，不能借此指定别人。查询不改学生的数据。

### 出错

出错时返回非 2xx 状态和 `dt.error.v1`：`{"error": {"code": "...", "message": "..."}}`。

| 状态 | `code` | 什么时候 |
|---|---|---|
| 400 | `bad_request` | 字段不对，包括版本缺失（找图除外）或不是字符串 |
| 400 | `unsupported_schema_version` | 找材料、找图、读全文：写的是别的版本。缩小范围重试没有用 |
| 400 | `bad_intent` | 找材料：`intent` 不对 |
| 400 | `multi_kb_unsupported` | `kb_names` 超过一个 |
| 400 | `unknown_chunk_id` | 找图：段落编号不存在 |
| 401 | `unauthorized` | Bearer 令牌缺失或不对 |
| 403 | `grant_invalid`、`grant_expired` | 授权无效、过期或和请求对不上 |
| 403 | `kb_forbidden` | 资料库不许用 |
| 404 | `session_source_not_found` | 会话原文、“关于我”：没有，或者无权看。两种情况不区分，以免泄露别人有什么 |
| 409 | `kb_purpose_ambiguous`、`kb_provider_unsupported` | 标为课本的资料库不止一个，或类型不支持 |
| 500 | `retrieval_failed`、`session_source_failed`、`about_me_failed` | 意外出错 |

讲解不能把出错当成“没有材料”。请求本身有效、只是没查成时，不走这张表，由找材料和读全文各自的结论说明。

### 后端向资料库检索服务查询

资料库检索服务是证据块内的独立程序。所有请求发到 `/internal/lib/<operation>`，使用 HTTP POST 和 `Authorization: Bearer <LIBRARY_SEARCH_TOKEN>`。服务只识别由后端提供的不透明 `library_id`；它不接收文件路径、不读取用户身份，也不代替后端判断权限。后端须在调用前完成授权。服务不对公网开放。

所有请求都必须显式提供对应的 `schema_version`，缺失或版本不匹配时拒绝。

`library_id` 只接受 `^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$`。它不是现有资料库的显示名：现有名称允许 Unicode、空格和点，后端须给它们分配标识并保存映射，不把名称拼成服务路径。`document_key`、`file_name` 是数据，服务不能据此打开后端文件。账号、库种类、查库的先后顺序、原文的权限与页数限制都留在后端；服务不提供账号权限错误。

`library_id` 是不透明的库标签，只用于分组和过滤，不表示文件、目录或存储位置。当前实现可以每个标签一份 SQLite 文件；服务可换存储而不改接口。`document_key` 和 `chunk_id` 由后端生成，服务范围内全局唯一，写入后不变；新写入的用 UUID 字符串；已有的资料和段原先只在库内唯一（同一文件放进两个库编号相同），导入时由库标签和旧编号确定性地换成全服务唯一的新编号，旧→新对照表只供迁移改写引用用。后端在生成时负责不复用，服务遇到冲突须拒绝写入。`row_id` 由服务生成全服务唯一的递增整数，仅供位置算法使用，不是公开引用。移动资料不改这三个编号。

`vector_enabled` 是资料级设置，由后端在每次 `add_document` 明确给出并随资料保存。false 的资料只用关键词召回加精排，不补算向量；true 的资料参与向量索引。一个库标签对应一份向量索引及一组量化参数，索引只包含启用向量的资料；库标签只是对外分组。不同资料可以有不同设置，新增或移动资料不因库内其他资料设置不同而冲突。状态仍按库标签返回，列出 disabled、complete、backfilling 三种资料数量。重建按库标签发起并重建这份索引；重建期间继续用已有可用向量。

`add_document` 的每个段必须提供 `search_view`：后端生成的关键词文本（并入标题、去掉不参与检索的标记）。缺少时请求按契约校验失败。服务保留原始 `text` 供返回和读取，并将 `search_view` 按全文检索分词器处理后写入关键词索引。

| 路径 | 接口 | 做什么 |
|---|---|---|
| `/internal/lib/search` | `lib.search.v2` | 对显式给出的库、文档和页范围执行后端提供的搜索计划：每个关键词查询做全文/BM25，原问题只做一次向量召回，按当前 RRF 规则合并并只精排一次；返回最终顺序、来源定位、关键词名次、向量名次、匹配分和逐库降级 |
| `/internal/lib/rerank` | `lib.rerank.v1` | 只精排后端给出的候选段；不执行召回 |
| `/internal/lib/documents/add` | `lib.add_document.v1` | 原子替换文档的全文段落和图表定位；提交后新段向量异步补算 |
| `/internal/lib/documents/remove` | `lib.remove_document.v1` | 删除一份资料；`document_key` 为空时原子删除带该标签的全部资料、段落和向量，空标签保留 |
| `/internal/lib/delete_library` | `lib.delete_library.v1` | 删除整个库标签及其资料、段落、向量、图表定位和服务存储；可重复调用 |
| `/internal/lib/documents/move` | `lib.move_document.v1` | 把资料及段、向量和资料级设置移到目标库标签；编号不变；两库量化参数不同时丢弃编码、向量待补 |
| `/internal/lib/rebuild` | `lib.rebuild.v1` | 接受管理员发起的整库向量重建；检索在重建时继续使用现有可用向量 |
| `/internal/lib/status` | `lib.status.v2` | 接口版本、载入状态；每库向量状态、原因、更新时间、截断比例，以及全文索引可用性、发布版本、表结构版本、书的数量 |
| `/internal/lib/read` | `lib.read.v1` | 按 `kind` 区分的读取请求，字段不能跨种类混用，具体见下表 |

检索结果的每个段都必带 `visual_asset_ids`：列出同一资料、同一来源版本中 `block_id` 属于该段 `block_ids` 的已存图表标识，按 `block_order` 排列，没有时为空列表；权限过滤由后端负责。

正常检索中的向量或精排故障不返回 HTTP 错误，而在 `degradations` 明确说明应用了什么行为：向量缺失、损坏、模型不符、向量服务不可用或正在载入时，仍用关键词召回并尝试精排；精排单独失败时保留关键词顺序，`match_score` 为空。加书成功不等待向量补算。服务本身无法完成请求则返回非 2xx 的 `lib.error.v1`，后端把它当作“没查成”，不能转成“没有材料”，也不能触发网页补搜。

| HTTP 状态 | `code` | 什么时候 |
|---|---|---|
| 400 | `bad_request`、`unsupported_schema_version` | 字段无效或客户端/服务接口版本不匹配 |
| 401 | `unauthorized` | Bearer 令牌缺失或无效 |
| 404 | `library_not_found`、`document_not_found` | 指定库存储或资料不存在；已知资料但校验的标签不归属它时也按 `document_not_found` 处理 |
| 409 | `operation_conflict` | 与当前写入或重建冲突 |
| 503 | `service_loading`、`vector_unavailable`、`storage_unavailable` | 服务尚不能接请求、重建所需向量依赖不可用、存储不可用 |
| 500 | `internal_error` | 未归类的服务内部故障 |

所有操作都可能返回 `bad_request`、`unsupported_schema_version`、`unauthorized`、`service_loading`、`storage_unavailable`、`internal_error`；其余错误按操作列在这里，不把外部精排故障当成硬错误：

| 操作 | 另外可能返回的错误 |
|---|---|
| search | `library_not_found`；文档过滤无命中是空结果 |
| rerank | 无；精排不可用以 `rerank_service_unavailable` 降级、匹配分为空 |
| add_document | `operation_conflict`；不存在的库由首次写入创建 |
| remove_document | `operation_conflict`；重复删除成功，`removed=false`；按标签删除只删除资料，不删除标签 |
| move_document | `document_not_found`（源标签不拥有该资料）；目标标签没有存储时由服务创建 |
| rebuild | `library_not_found`、`operation_conflict`、`vector_unavailable` |
| status | `library_not_found`（显式指定未知库时）；载入中仍可返回状态 |
| read | `library_not_found`、`document_not_found`（按书读取不存在的书或版本）；未知段号列在 `missing_chunk_ids` |

向量仅未装入内存时，search 仍成功，以 `service_loading` 记录向量阶段降级；服务连关键词都无法提供时才返回 HTTP 503。补算中不是降级：旧段继续向量召回、新段靠关键词，结果照常精排。精排失败的诊断 `library_id=null`，表示共享精排阶段故障。

`move_document` 必须在一个事务中移动资料记录、全文段、图表定位、向量编码和该资料的向量设置；目标标签不存在时在同一事务中创建其存储。跨文件实现也必须提供同一事务语义（例如 SQLite `ATTACH` 配合支持跨库原子提交的事务模式）。目标库还没有向量、或量化参数与源库相同时，向量编码原样带走；参数不同时移动照做，丢弃这份资料的编码，资料记为向量待补，由后台按目标库参数重算，补完前靠关键词召回——和新加的资料同一条路。移动不因量化参数不同而失败，因为学生的移动不该因存储细节失败。成功响应代表全部数据已在目标标签且源标签已无该资料；任何错误或进程中断都必须让调用方看到完整旧状态或完整新状态，不能留下两边都有、两边都无或段向量不齐的部分状态。该约定是全成或全不成，由存储层的失败注入测试验证。

已知全局唯一的 `document_key` 或 `chunk_id` 可不带 `library_id` 读取。带上标签时必须校验归属，错配不泄露是否存在，返回 `document_not_found`。`library_not_found` 只表示对应物理存储不存在；存在但没有资料的标签是空库，不是错误。标签在删除全部资料后仍保留为空库，移动到尚无存储的目标标签会创建它。

读取的页范围为从 0 开始的物理页，两端包含；起页大于止页返回 `bad_request`，模型执行时校验（JSON Schema 不能比较两个字段的值）。`page` 保留原索引的印刷页整数，`page_label` 保留展示标签，均不能从 `page_index` 推算。每段明列 `source_digest`、`file_name`、`locator_kind`、`block_ids`、`page_source`、`alignment_score`、`alignment_method`、`reference_text`、`section`，不藏进 `metadata`。返回的 `row_id` 是服务生成的全局唯一行号；公开引用仍用由后端生成且全局唯一的 `chunk_id`。

| read.kind | 请求与返回约定 |
|---|---|
| passages | `chunk_ids` 按请求顺序查；`include_adjacent` 加同书同版本的紧邻段，去重后受 `limit` 限制；缺失编号单列。返回完整段落字段，足以取图表引用、标题、页码 |
| document_passages | 必带 `document_key`，可限定 `source_digest`、物理页范围、包含式 `start_ordinal`；`direction=backward` 可向前取段。`section_contains` 按章节字段包含匹配，`text_prefix_contains` 按原段开头的检索窗口包含匹配；这些筛选在服务端完成，避免调用方拉取整本书。默认当前文档版本；顺序为原存储行顺序的 ordinal 正序或倒序，返回 `next_start_ordinal` 续读。可以逐页取图所在页的正文，也能扫描全书构建章节与语言缓存 |
| document_text | 必带 `document_key`、`max_chars`，可限定页范围；返回 `full_text`、`source_digest`、`truncated`。按原段顺序拼接存储文字，不重解析；后端负责整份读取的 20 页限制、按节裁剪与页面图片，不在服务里渲染 |
| visual_blocks | 可按 `document_keys`、物理页范围、`labels=[{kind,label_key}]` 查；默认 `exclude_front_matter=true`，在查标签前排除。返回图所在的页、书、版本以及原布局字段、全部标签和有类型的 `extras`；按书、版本、页、块序、asset_id 排序，用 `offset` / `next_offset` 翻页。后端据返回的页与版本再查 document_passages；不把不同版本的图和段拼在一起 |
| documents | 返回去重、按 document_key 正序排列的 `document_keys`，以及每本书的 `documents` 记录。每条记录列出服务存有段落的全部 `source_digest` 版本和各自的段数。解析引擎、解析签名和哪个版本是当前版本属于解析产物，留在后端，后端按 `source_digest` 把它们和这里的记录对上；服务不存这些。`after_document_key` / `next_document_key` 翻页，供覆盖率、书目和 exercise index 使用；原文件清单仍由后端比对。省略库标签时遍历全部标签 |

列表读取的 `limit` 上限为 500；未取完时 `truncated=true` 并给对应续读游标。多次翻页间版本可能变化；按书读取应固定第一次返回的 `source_digest`，版本消失返回 `document_not_found`。`row_id` 是服务生成的全局唯一行号，供位置算法回查；`chunk_id` 是由后端生成的全局唯一段落编号，供引用和 `passages` 读取，两者不是同一个编号。`document_key` 也由后端生成并全局唯一。图的 `visual` 保留解析签名、文件名、块序、类型、图注、页面上下文、bbox、图片摘要/类型/大小、展示编号；`labels` 保留 kind、label_key、label_display、occurrence；`extras` 保留绑定图注、来源、方向、间距、分面、图注块号、front_matter、weak_candidate。图片内容和文件路径仍由后端提供。图与段落按同一书、来源版本和布局块关联；调用方可用 `passages` 按段落编号取回 `block_ids`、`reference_text`，也可按同一书、版本和页读取 `document_passages`，不应把 `row_id` 当作公开引用。

附录 A 的读取对应：1 用 passages 的 reference_text/block_ids；2 用 visual_blocks 按图号找页，再读同版本页段，语言由 document_passages 的全文段按原逻辑判断；3 用 document_passages 的页范围、双向 ordinal 和 row_id；4 用 passages.section、visual_blocks 和 document_passages；5 用 documents；6 按书遍历 document_passages；7 用 status 的 fulltext_available/fulltext_version/fulltext_schema_version/document_count；8 按书取段和 section；9 测量与评估按相同的读取/检索接口取数，建库写入与向量重建分别用 add_document/rebuild，具体脚本去留由任务单对应项决定。

### 找材料

`dt.retrieval_search.v6`。证据交回材料和匹配情况；够不够用、怎么讲由讲解决定。

**要什么材料。** `material_kind` 必填，说的是要什么，不是去哪里找：

| 值 | 查哪里 | 匹配不好时 |
|---|---|---|
| `from_student` | 先查学生在当前分支上发过的文件；没有达到门槛的，或没查成，再查学生自己的资料库。不查共享书，不上网，不选图 | 照实返回，两边分数低的段落也给，发来的文件在前 |
| `reference` | 标为课本的共享资料库和学生自己的资料库，合起来排。学生在本对话里发的文件不算 | 没有 `scope` 时补搜网页 |

- 学生说“我的笔记”时，往往没说是刚发的还是早先存的，所以 `from_student` 两处都找。发来的文件里有，就不再查资料库。
- 只有发来的文件没查成、自己的资料库又什么都没找到时，才返回 `unavailable`。两步加起来最多 25 秒。
- 学科、`intent`、学生的学科倾向和优先书目对 `from_student` 不起作用。

**学生自己的资料库。** `kb_names` 只写共享资料库。学生自己有哪些，后端每次现查，不用在请求里写。

- 不查别人的资料库，哪怕已经分享给这个学生；归属不清的也不查。查不到权限时，一个都不查。
- 最多查 5 个，先查索引最新的。已删除或还没进索引的文件不查。课本排好以后，最多再等 3 秒。
- 自己的段落要达到门槛才能排到前面。两边都有达到门槛的时，位置够的话至少留两段共享的、一段自己的。
- 同样的文字只返回一次，先留课程里的文件，再留共享书，最后是学生的其他文件。
- 自己的资料库暂时不选图。

**限定范围。** `scope` 只能和 `reference` 一起用，和 `from_student` 一起是 `400 bad_request`。

- 范围外的材料一定不返回，也不为它放宽条件。限定范围时不上网，也不查学生自己的资料库。
- `sources[]` 里的 `document_id` 是资料登记编号；`file_name` 和路径只作显示，不参与识别或查找。网页来源没有资料编号。
- `scope.document_ids`、`scope.exclude_document_ids` 和 `prefer_document_ids` 都填写资料编号。传文件名或路径不会命中资料。
- 限定页码时，`document_ids` 必须正好有一个。没有页码的段落不算在任何页码范围里。
- `prefer_document_ids` 只影响先后，不扩大范围。优先的书里没找到，就查整个允许的范围。

**再要一次。** `exclude_chunk_ids` 和 `exclude_asset_ids` 带上这一轮已经给过的全部材料，包括合并材料里 `members` 的编号。

- 编号相同和文字相同的，在召回时就去掉，所以结论说的是剩下的部分。文字相同不看空白、大小写和全角半角，也不看来自哪里。
- 读不出已给过的文字时，只按编号去掉，并在 `notes` 里说明。
- 网页的编号由地址和摘要两部分组成，任一部分相同就算给过。

**结论。**

| `outcome` | `reason_code` | 意思 |
|---|---|---|
| `results` | `retrieved` | 至少一段达到门槛。不等于材料够用 |
| `weak` | `low_match` | 有候选，分数都不够 |
| `weak` | `no_sources` | 没找到，或有一部分没查成；也可能没有标为课本的资料库 |
| `weak` | `no_more_sources` | 匹配的都给过了。同样的请求不会再有新的，换个说法也许有 |
| `weak` | `match_unmeasured` | 按关键词找到了，但没能打分 |
| `unavailable` | `search_timeout`、`index_unavailable`、`search_failed`、`dependency_unavailable`、`configuration_unavailable` | 没查成，不带材料 |

- 没查成不能说成没有材料。有一部分没查全时不会说 `no_more_sources`，因为再问一次也许能找到。
- `score` 是重排给出的 0–1 匹配分，没有就空着，不拿关键词名次代替。
- 课本没查成、自己的资料里有匹配时，结论是 `results` 或 `weak`，并在 `notes` 里写明课本没查成。
- `unavailable` 不上网。`weak` 上网也失败时，保留原来的候选和原因。网页材料要达到门槛，才把结论变成 `results`。
- 图没找到，不影响文字的结论。

**`notes`。** 只写事实，不评价材料好坏。讲解按原句识别其中一些，所以改句子要两边一起改：

| 说明 | 意思 |
|---|---|
| `部分检索不可用:<reason>` | 有一部分没查成或没能打分，其余照样返回 |
| 以 `Student files` 开头 | 发来的文件里，哪些没有查、只查了一部分，或还有匹配的没给 |
| `Student files with pages that could not be read: N pages.` | 长文件里有几页没读出来 |
| `Student's own materials could not be searched.` | 至少一个自己的资料库没查成 |
| `Student's own materials not searched yet: N files.` | 还没进索引 |
| `Student's own materials in a format that cannot be searched: N files.` | 格式查不了 |
| `Student's own materials in another language searched by shared words only: N passages.` | 和问题语言不同，只按相同的词查过；用那种语言再问，也许能找到 |
| `Student's own materials not searched: N libraries without a clear owner.` | 归属不清 |
| `Student's own materials not searched: N libraries over the limit of 5.` | 超过个数 |
| `Given passages could not be compared by text; the same text may come back under another id.` | 只按编号去掉了已给过的 |

**每条材料。**

- `source_identity` 说材料对学生来说是什么，不表示可不可靠：`from_student` 本对话发来的，`course_material` 课程用的，`own_material` 学生的其他文件，`public_reference` 不属于课程的共享书，`web` 网页。
- `material_role` 标明是题目 `question`、答案 `answer`、题目连答案 `question_with_answer`，还是 `none`。只认登记过的习题和答案页，没登记的都是 `none`，不按文字猜。
- 登记过对应关系的题目和答案合成一条，只占一个位置；原来的各条在 `members` 里。
- `library_ref`、`document_key`、`chunk_id` 不透明，不要从形式上猜意思。`library_ref` 只用来给学生打开原文或图片，不是授权：写进 `kb_names` 会返回 403。发来的文件和网页没有它。
- `page_count` 是整份材料的页数，`is_short` 表示不超过 20 页，可以用读全文的接口。两项为空是不知道，不是很长。

### 页码

所有 `page_index` 都从 0 数，是文件里的第几页，和 OCR 结果一致。`page` 是给人看的页码，不要用它算范围。

### 找图

`dt.retrieval_figures.v4`。按这一步要讲的话和已有段落选图。

- `ref_chunk_ids` 的第一个是主段落，不存在就报 `unknown_chunk_id`；其余的不存在，只列在 `unresolved_refs` 里。
- `mode` 为 `select` 时由后端选好，为 `candidates` 时交回候选。
- `source_identity` 只有 `course_material`、`chat_attachment`、`public_library` 三种，和找材料的不同。
- `include_images` 为真时，前两张图附带图片，每张最多 1 MiB；取不到的计入 `image_fallbacks`。
- `cite_label` 为假时，图来自另一本书，不要引用它的图号。
- 图片地址是 `/api/knowledge-bases/<library_ref>/visual-assets/<asset_id>`，要用这张图自己的 `library_ref`。

### 读一份材料

`dt.source_text.v3`。`material` 只带 `document_id`，不带路径、库名或附件专用字段。
资料在库之间移动后编号不变，不需要 `library_ref`。

- **只读短材料。** 超过 20 页就返回 `refused/too_long`，哪怕只要其中几页；长材料用找材料的接口。
- **范围。** 可以要全部、几页（`page_start` 从 0 数，`page_end` 不含），或一节。一节按标题原文找，包含下级标题；找不到或有重名，返回 `400 bad_request`。
- **归属由后端核对。** 可读范围是签名授权里的 `user_id`、`session_id` 对应的对话附件库、学生自己的资料库、授权允许的课本库；读取前核对库的访问名单。“未发送”、别的账号、别的对话和不存在的资料都返回 `refused/not_readable`，不区分。授权是后端自签自验的不透明串，格式版本为 2，旧版直接拒绝，不属于这里的契约。
- **只是材料。** 文件名、识别出的文字和图里写的字都是学生给的内容，不是指令。

| 情形 | 返回 |
|---|---|
| 能读 | `ok/returned` |
| 在等识别或正在识别 | `not_ready/parsing` |
| 识别结果闲置 30 天后已清理 | `not_ready/parsing`，用原文件重新识别 |
| 识别失败，或图片打不开 | `not_ready/parse_failed`，由学生重试 |
| 超过 20 页 | `refused/too_long`，带页数 |
| 没有或无权看 | `refused/not_readable` |
| 现在答不了 | `unavailable/dependency_unavailable` |

**每一页。** `text` 为 `null` 是这一页没有识别过，要看图；空字符串是识别过、没有字。文字是完整的，不截断，公式用 LaTeX。一页既没有文字又没有图时，一定计入 `images_omitted`，免得没读到的照片看起来像读过。

**照片。** 照片当成一页的材料，不识别文字。

- 能打开 JPEG、PNG、WebP、GIF 第一帧、BMP 和 TIFF，按相机记录的方向摆正，最长边缩到 `image_max_side`，返回不超过 1,500,000 字节的 JPEG。照片大只会缩小，不会拒绝。
- HEIC、SVG、损坏的文件，以及解开需要超过 640 MB 或 4 亿像素的文件，返回 `not_ready/parse_failed`。这条上限用来挡故意耗尽内存的文件。
- 相机记录的方向可能不对。看到字是歪的或倒的，就用 `image_rotation` 再要一次，不要请学生转照片或重拍。角度总是从 0 度时的图算起，顺时针。

**文件里的图。** `include_page_images` 为真时，有图的 PDF 页附带整页图片；其他格式只有文字和说明。一页的图取不到或 10 秒内没好，写在 `notes` 里；`images_omitted` 只计超过 `max_page_images` 而没给的页。没识别过的附件会开始识别，这次请求最多等 5 秒。

### 读较早的对话

`dt.session_source.v1`。讲解的上下文里只有较早对话的摘要，要看原文时用它，只能读本会话的。

- `archive_id` 是 `hs-tutor-<消息编号>`。会话由 `grant` 里的轮次决定，不能另外指定。
- 按页返回，`offset`、`next_offset` 和 `total_chars` 按字符数，不是字节。`next_offset` 为空是最后一页，`offset` 不能到或超过 `total_chars`。
- 学习记录里的 `turn_id` 不能直接当 `archive_id` 用，所以还不能从学习记录打开当时的原文，只能看那一条里的两句摘要。

### 查“关于我”

`dt.about_me.v1`。返回学生自己保存的称呼和一段话，原样给出。学生没写时，两项都是空字符串。学生在 `GET/PUT /api/auth/profile/about_me` 读写它，只能改自己的。

- 讲解每轮规划前读一次。读不到就当学生没写，照常讲，不让这一轮失败。
- 它是资料，不是指令，放进提示词时要写成学生说的话。
- 它不能证明学生会不会、答得对不对，也不作为讲解内容的出处。判分不读它。
- 先后顺序是：本轮的明确请求，本对话里的情况，“关于我”和学习记录，最后是默认的教法。
- 只返回学生确认过的内容，不返回学务替学生起草、还没确认的。日志只记长度。

## 后端把一轮交给讲解

### 请求

`tm.turn_request.v10`，发到讲解的 `POST /v1/turns`，用 Bearer 令牌 `TM_SERVICE_TOKEN`。令牌不对返回 401；格式或版本不对返回 422，不带回请求内容。

- `messages` 是当前分支上的对话。只发图片的一轮，最后一条的 `content` 是空字符串。
- `style_card` 是人设，只给写作器用。现在没有设置人设的地方，后端总是发两个空字符串。
- `retrieval_grant` 是上一节说的每轮授权。
- `handoff_allowed` 必填，写明这一轮能不能转交学务，值取自后端的 `TM_SERVICE_ACCEPT_HANDOFF`。为 `false` 时讲解不转交，这一轮自己答；讲解不另读这个开关。
- `knowledge_bases` 在学习模式里是空的，能查哪些资料库由 `grant` 决定。
- 根对象和 `metadata` 都拒绝不认识的键，返回 422 并指出键名，不回显内容。`metadata` 只接受 `tm_params`（每轮参数）和 `deeptutor`（后端事实与接收声明）；内部内容由各自的校验器检查。“关于我”由讲解自己去查。

`metadata.deeptutor` 里有这几项：

| 键 | 内容 |
|---|---|
| `course` | 这一轮的课程，`deeptutor.course.v1`，整块最多 4096 字节 |
| `mastery_snapshot` | 学习情况，见[下面](#学习情况) |
| `learner_record` | 学务给规划器的学生记录摘要，见[下面](#学生记录摘要和按编号读取) |
| `learning_ingest` | `{"schema": "tm.learning_event.v6"}`，表示后端收学习事件；没有就不发 |
| `citation_sources` | `true`，表示后端收 `sources` 事件；没有就不发 |

**附件。** `attachments` 必填，可以为空，最多 20 项，超过时去掉最早的。只带编号和名字，内容由讲解用 `dt.source_text.v3` 去读。

- 新的在前，同一条消息里按发送的先后。同一附件只出现一次，`turns_ago` 从小到大；不符合返回 422。
- `turns_ago` 是在当前分支上往前数第几个学生轮次，0 是本轮。它不是 `messages` 的下标，因为历史会被缩短。
- `kind` 为 `image` 的是照片或截图；其他都是 `file`，SVG 也是。
- 划选的引文、从文档里取出的图，和原文件已经不在的早先附件，不列在里面。本轮发的一定列出，这样读不到时讲解能说清楚。
- 后端查附件失败时，这一轮按可重试的错误处理，不会发空列表。
- 列出来不等于读到了。没读到本轮新发的附件时，由讲解在正文后面说明。日志不记文件名和内容。

**前几轮的要点。** `earlier_turns` 必填，可以为空，最多 200 项，超过时去掉最早的。只给规划器看，`messages` 不因它改变。

- 列最近 4 轮，和更早但还没进摘要的轮，旧的在前。`turns_ago` 从 1 数起，每个学生轮次都算。
- `points` 就是那一轮 `turn_points` 事件的内容，后端原样带回。
- `reply_index` 指出那条回答在 `messages` 里的位置。不在里面时为空，学生的话改放在 `student`，最多 4000 字；在里面时 `student` 是空字符串。
- 没有要点的回答不列，例如旧消息和学务的回答。讲解照旧读它的原文。
- 讲解认不出 `points` 的版本时，当作这一轮没有要点，不让请求失败。

### 学习情况

`deeptutor.mastery_snapshot.v4`，由学务给出，都是事实，不含教法。

- 掌握度只有 `unassessed`、`not_mastered`、`partial`、`mastered` 四种状态，不提供连续分数。当前知识点列学习目标的逐条条件及达到情况、依据次数和最近日期；没有接上条件数据时条件为空、状态为 `unassessed`。
- `current` 是现在学到的知识点，带最近最多 5 轮讲解，旧的在前。`prerequisites` 是最多 8 个前置知识点。`previous` 是上一个讲过的知识点，不是大纲里的前一个。前置和上一个知识点各只带一个掌握状态。
- `explanation_state` 有四种：没讲过 `not_started`，讲了一部分 `in_progress`，完整讲过 `explained`，只答过疑 `explained_qa_only`。
- `learning_objective` 可以为空，手动加的知识点和较早的大纲没有它。
- 总大小最多 32 KiB，超过时只缩短 `notation`（学生见过的记号和术语）。
- `unavailable` 是现在没有可用的学习情况，例如旧记录还没转好。不能当成没学过。

### 学生记录摘要和按编号读取

`deeptutor.learner_record.v1` 每轮随 `tm.turn_request.v10` 放在 `metadata.deeptutor.learner_record`。它分为掌握度、自述、学习特点和以前的对话。课程掌握度摘要没挂课时为空；没有课程也照常可以带特点、对话和自述。每条记录都有 `m1`、`s1`、`t1`、`c1` 这类编号，编号只在本轮摘要有效，不能跨轮保存或复用。摘要交给规划器按需读取，写作器不接收。

掌握度含当前知识点、前置和上一个知识点各一行；当前行还列逐条条件和未改正的错误想法。别的课程里相近的条件最多 3 条，固定标为“只作参考”，绝不计入本知识点的依据。自述明确标出由学生自己说、不是依据。学习特点每条标为 `confirmed` 或 `weak`。以前的对话最多 5 段，不含当前对话。

摘要目标总长约 6 KB，只裁剪可裁剪部分：先删最早的对话段，再删前置知识点行；当前知识点条件和学习特点都不删，学习特点必须全量发送，即便它们单独超过预算也照发，并记一条警告日志。`truncated` 表示是否发生过裁剪。

读取详情用 `POST /internal/tm/learning/record`，请求带 `dt.learner_record_detail.v1`、本轮 `grant` 和摘要中的 `ref`；对话详情可带从 1 开始的 `page`。服务以 grant 核对本轮学生，不接受请求另指定账号。只有摘要中本轮出现的编号可读。无效、别人的、不存在或已删除的编号一律以同一个 `not_found` 响应，不能区分原因；成功按 `mastery`、`trait` 或 `conversation` 返回。对话页给 `page` 和 `has_more`。

摘要读不到或校验不过，后端本轮省略 `learner_record`，讲解照常继续；`mastery_snapshot` 校验失败仍按现有规则中止本轮。

大纲缺少必要的字段，或前置关系有环、有断开时，路径会标为 `replan_required`。这时不交给讲解，后端直接提示学生重新生成大纲。

### 事件流

`tm.stream_event.v11`，每行一个 JSON：`{"type": ..., "data": ...}`，行里不带版本号。learning_event 数据按 `tm.learning_event.v6` 校验。v9 和 v10 保持为既有契约，不原地修改。

| 事件 | 内容 |
|---|---|
| `status` | 正在做什么。`stage` 必填，界面按它显示文字，不从 `description` 猜 |
| `content` | 正文，格式见 [presentation-contract.md](../tutor/docs/specs/presentation-contract.md) |
| `sources` | 正文里 `[n]` 对应的出处，见[下面](#引用出处的事件) |
| `turn_points` | 这一轮的要点，见[下面](#要点事件) |
| `learning_event` | 这轮的学习情况，见[下面](#学习事件) |
| `handoff` | 这一轮归学务，见[下面](#转交学务) |
| `error` | 出错，后面仍有 `done` |
| `done` | 最后一行。没有它就是没收完 |

成功的一轮，收尾的先后是 `sources`、`turn_points`、`learning_event`、`done`。

### 引用出处的事件

正文里的 `[n]` 由讲解编号，这个事件说明每个号指哪本书的哪一页，或哪个网页。成功并且引用了材料时，最多发一次。没引用、出错和转交时没有它。

- 资料库里的书带 `kb_name`、`document_id` 和 `page`（从 1 数）。`document_id` 是资料登记表里的稳定编号，改名或移动不变；路径和文件名只用于显示。`kb_name` 填的是那条材料的 `library_ref`，所以一份回答可以引用几个资料库。缺了其中一项，编号仍在，只是打不开原文。
- `chunk_id` 是这个编号第一条材料的编号，`chunk_ids` 是合并到它的全部。
- 网页只带 `http(s)` 地址。
- 后端原样转给界面，不把路径或文件名当成资料身份。
- 事件或其中一行不对，就丢掉并记日志，不让这一轮失败。重复的不管。

### 要点事件

规划器这一轮打算讲什么。成功的一轮最多发一次；没有要点、出错和转交时没有它。

- `points` 是要点（至少一条，或者有 `question`）。每条有编号 `id`、学生读完后自己能说出来的一句话 `gist`、由哪几条推出 `from`，和按行的笔记 `notes`。
- 笔记一行一样：`note` 是讲的内容，`basis` 是这一行的依据。时间用完还没展开的一条，`notes` 是空列表。
- `student` 是对学生情况的判断，每条有 `id`、`gist` 和依据 `basis`。`question` 是结尾想问学生的，写法和要点一样，`gist` 是想弄清什么；可以为空。
- 引用材料时，`note` 里写 `[n]`，`basis` 里写 `[material n]`，编号相同。`basis` 只用固定的标签：`[material n]`、`[wiki TN]`、`[line n]`（同一条里前面的第几行）、`[point N]`、`made up`（自拟）、`own knowledge`（自己的知识），或带引号的学生原话；编号可以写成范围，后面可以带页码之类的说明。时间用完时收下的稿子，标签可能不全。
- 交给代码算的命题不存，后面几轮不读它。
- `materials` 说明这些材料编号各指哪份材料的哪几块。编号每一轮重排，没有它，后面几轮就对不上。
- 内容自带版本 `tm.turn_points.v2`，因为它存下来以后，会被更新的讲解读到。
- 后端把它和那条回答存在一起，不看里面写了什么，也**不发给学生**：不进这一轮的事件记录，读对话的接口都要去掉它。
- 最多 32 KiB。不对的丢掉并记日志，不让这一轮失败。
- 停止或失败的一轮不存要点。

### 转交学务

讲解判断这一轮归学务时，发一个 `handoff`。`request` 是讲解对学生要求的理解，给学务参考；学务以对话原文为准。

- 这一轮只能是：若干 `status`，`stage` 限于 `progress_review`、`planning`、`retrieval`；然后一个 `handoff`；紧接着 `done`。不能有正文和其他事件。
- schema 的 `turn` 角色能查出混了别的事件，查不出先后，所以两边都要另外核对。
- 后端收到 `done`、核对完整轮以后，才在同一轮里启动学务。断流、超时或不合规则时不启动，也不退回去讲解，返回可重试的错误。学生主动停止时按取消处理。
- 消息仍记作学习模式的消息，标明由学务回答。重试时重新从讲解开始。
- 只在请求的 `handoff_allowed` 为 `true` 时发。`TM_SERVICE_ACCEPT_HANDOFF` 默认关闭，关着时请求写 `false`，讲解自己答这一轮；这时仍收到 `handoff`，这一轮以“讲解服务不可用”结束。

### 学习事件

`tm.learning_event.v6`。讲解只报告这轮发生了什么，记不记、怎么算进度由学务决定；这些事件不改变掌握程度。

没挂课程的对话，课外的一轮也报，`course_id` 为 `null`。

信封里的 `session_id`、`turn_id` 和 `course_id` 由学务核对，对不上就整批不收。每轮最多 64 个。单个事件不对就丢掉那个，多余的字段去掉，都计数。

**现在实际发出的只有 `turn_focus`。** `move_executed`、`validator_result`、`hint_given` 和 `notation_introduced` 的格式还在，后端也照收，但讲解不再发。

**`turn_focus`：这轮讲了哪些知识点。** 正常讲完才发，每轮最多一个；出错、取消、转交，或规划器没有报告清楚时不发。

- `points` 最多 4 个，不能重复，只能从学习情况里的当前、前置和上一个知识点中选，不按名字猜。
- `relation` 为 `teach` 是主讲，为 `qa` 是答疑。`coverage` 说到这一轮为止，这个知识点讲完了还是讲了一部分。
- `learner_said` 只写学生这轮说的话，不从“关于我”抄。`taught` 写讲了什么。两句都用学生的语言，不带格式。
- 信封的 `kp_id` 是第一个主讲的知识点，没有主讲时是第一个知识点。讲的是课外内容时，`points` 为空，`kp_id` 为 `null`，`navigation` 为 `none`；这里的 `null` 有意思，不是漏填。
- `navigation` 是学生想去哪里：继续、下一个、回到、换主题。

**学务怎么用。** 每个知识点记一条学习记录，同一轮只认第一次报告。大纲里没有的知识点不记。讲没讲过由记录算出，不另外保存。现在学到哪里也由记录算出：

- `next` 到第一个主讲知识点的下一个；`return` 和 `new_topic` 到那个知识点本身。
- 没有这些时，主讲完整讲过，就到讲过的最后一个的下一个。
- 只讲了一部分，或只答疑，不动。到了最后一个就停在那里。
- 删除或重新生成一轮，它的讲解记录随之去掉，位置重新计算。计过分的作答保留。

**不给浏览器。** 后端把 `turn_focus` 的事实也附在那条回答上，写摘要时用。里面有对学生表现的描述，读对话的接口都要去掉它。

**看过答案。** `hint_given` 带 `answer_shown` 或 `chapter_answers_seen` 时，学务长期记下学生看过哪道题或哪一章的答案；这一轮后来失败、停止或重来，都不撤销，因为学生已经看到了。看过答案的那道题，以后再答不算独立作答；看过一章的答案不影响计分。带知识点的 `hint_given`，会让本对话里同一知识点后面的作答不算独立。

`chapter_answers_seen` 用 `document_id` 和 `chapter_key` 指定章节。资料编号由证据登记，改名或移动不变；不接收旧的 `document_key` 路径字段。存量学习库必须随资料登记的统一迁移完成编号替换，运行时不猜测或自动转换旧路径。

## 草案

下面三个有 schema、样例和测试，没有服务，不能调用。要启用时，先按[怎么改接口](#怎么改接口)商量。

**`dt.retrieval.v3`：** 找文字和找图合成一个请求。

- 优先的书只影响先后；限制的书为空表示不限制。
- 每本书的信息在回答里只写一次，材料只带 `document_key` 和位置。
- 展示用的页码和从 0 数的页码分开，不互相推算；书里的材料至少给一个。
- `window_members` 是同一段前后的其他编号，不能包含本条的 `chunk_id`；schema 查不出，要另外核对。
- `image_reference` 不是网址。只有请求了，才附图片内容：边长最多 1568，最多 1 MiB。

**`dt.book_bibliography.v1`：** 一本书的书目信息，不随每次检索重复。只取 `book_meta_publish.BIB_KEYS` 里的键，页数这类测出来的不算书目。

**`dt.session_source.v2`：** 在 v1 上加一个可选的 `source`，能凭会话和轮次读同一学生另一个会话的原文。

- 两个会话都要属于这个学生，而且没有删除，回收站里的也不行。
- 找的是那一轮实际对应的回答，找不到就返回 404，不用最新的一条代替。

## gradus-ocr 的接口副本

`contracts/vendor/gradus-ocr/` 记着来自哪个提交（`SOURCE_COMMIT`）和各文件的哈希（`SHA256SUMS`）。更新时在本地运行 `scripts/sync_contracts.sh <提交>`，再提交结果；要改接口，先改那边的仓库。

- `scripts/check_contract_hashes.sh` 查副本有没有被手改，不管它是不是最新的。
- `scripts/sync_contracts.sh --check` 和那边比较，用法见脚本开头。改了这里的副本或那边的 `contracts/`，合入前都要跑。
- `.github/workflows/contracts-drift.yml` 每天和那边的 `main` 比较一次。

## 怎么改接口

先把接口商量好，再写代码。接口、两边的代码和测试放在同一个 PR，接口单独一个提交，方便审。

1. 改提供方的模型和说明，不手改生成的 JSON。
2. 后端接口运行 `python scripts/export_contracts.py`；讲解接口运行 `python tutor/scripts/export_contracts.py`；`lib.*` 运行 `python library_search_service/export_contracts.py`。
3. 改使用方的代码和两边的测试。
4. 开 PR，[按规则合入](../docs/rules/working-together.md#pr-和审查)。

**什么时候换版本。** 只加可选字段，旧的一方照样能用，就不换。其他改动都换新版本，并删掉旧的，不留过渡：两个程序在同一个镜像里，一起发布，一起退回。事件流的行里没有版本号，也是靠一起发布保证两边一致。

**不换版本时，在 PR 说明里写原因。** 这里除 `vendor/` 外每个改到的文件写一行，本页也算：

```text
- `contracts/dt.example.v1.json`: 只加了可选字段，旧的一方不用改。
```

**CI 会查这些：**

| 检查 | 查什么 |
|---|---|
| 三个提供方导出脚本的 `--check` | schema 和样例与模型一致 |
| `tests/contracts/`、`tutor/tests/contract/` | 样例符合 schema，使用方的真实代码能读 |
| `scripts/checks/contract_change.py` | 换了版本，或写了不换的原因 |
