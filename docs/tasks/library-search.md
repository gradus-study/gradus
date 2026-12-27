# 检索引擎合并与改名清单

本文件记录把 `cheap_first` 和 `tm_fts` 合成一个引擎、改名为「资料库检索」（`library_search`）及其索引层「全文索引」（`fulltext_index`）的任务，以及已有资料库的迁移。只做这一次，没有配套规则。

- 多步任务的做法：[怎么协作、怎么做决定](../rules/working-together.md#多步任务)
- 证据的规则与词表：[证据](../rules/evidence.md)、[deeptutor/services/rag/AGENTS.md](../../deeptutor/services/rag/AGENTS.md)
- 上下文归属：[contexts.yml](../../contexts.yml)

## 使用说明

- **`LS-01` 到 `LS-07` 在同一个 PR 里做**：改名做一半代码跑不起来。做完一项，在同一个 PR 里把这一行的 `状态` 改为 `已完成`。
- **不留兼容**：代码、配置、落盘数据和日志里不再出现 `cheap_first`、`tm_fts`，也不保留新旧名字的对照。已有数据靠 `LS-04` 的迁移脚本改过去。
- **要改本清单先问项目负责人**，包括加项、删项、改验收标准。
- **全部完成后**，由没参与的人或 agent 在能跑全部测试的完整环境里逐项核对，通过后删除本文件。

## 现状概览

| 项目 | 现状 |
|---|---|
| 两个名字的关系 | `tm_fts` 把识别好的书按页写进 SQLite FTS5 全文索引；`cheap_first` 在它上面做关键词召回、向量补漏、重排和判定。两者共用同一份索引文件，`cheap_first` 自己不建索引 |
| 对外露出 | 引擎列表里有「全文检索（TM FTS）」和「全文检索（Cheap First）」两项，`tm_fts` 可以单独选；生产 8 个资料库全部是 `cheap_first`，没有库用 `tm_fts` |
| 引用规模（main `8a8a4e75`） | `deeptutor/` 88 文件 544 行、`tests/` 192 文件 1,455 行、`web/` 25 文件 49 行、`scripts/` 11、`docs/` 4、`deploy/` 2、`contracts/` 1、`pyproject.toml` 1；`tutor/` 无 |
| 落盘标识 | 资料库配置和 `metadata.json` 的 `rag_provider`、索引版本 `meta.json` 的 `provider` 和 `signature`、索引文件名 `tm_fts.sqlite3`，明细见附录 A |
| 不迁移的后果 | 读配置遇到不认识的引擎名会换成默认引擎并标“需要重建索引”；索引版本按 `provider == tm_fts` 查找，常量改名后一个都找不到。回滚到旧版本同理，所以回滚前要反向迁移 |

没选：

- `page_index`：和开源项目 PageIndex 重名，代码里 `page_index` 也已表示页码。
- 落盘保留旧名、只改代码名：旧名会一直留在数据和日志里，代码读到 `cheap_first` 还要知道它就是 `library_search`，等于留了一层兼容。

---

## 表 1：合并与改名（代码）

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `LS-01` | 证据 / 检索 | `deeptutor/services/rag/factory.py`（`TM_FTS_PROVIDER`、`KNOWN_PROVIDERS`、`tm_fts` 分支、引擎列表项、`version_matches_provider` 的双名特判）；散落的成对判断：`api/routers/knowledge.py`、`ocr_queue.py`、`knowledge/add_documents.py`、`index_probe.py`、`ocr_incremental/steps.py` 等 | `tm_fts` 是一个可选引擎；十几处写着“是 `tm_fts` 或 `cheap_first`” | 引擎列表只剩「资料库检索」和连外部服务的几个；找不到成对判断这两个名字的地方 | P0 | 已完成 |
| `LS-02` | 证据 / 检索 | `pipelines/cheap_first/` → `pipelines/library_search/`；`pipelines/tm_fts/` 并入为 `library_search/fulltext_index/`；类名、常量、测试文件名、`adapters/tm_service` 里的 `CheapFirst*`、`TmFts*` | 两个名字看不出在做什么 | `git grep -i "cheap_first\|tm_fts\|CheapFirst\|TmFts"` 在 `deeptutor/`、`web/`、`tests/`、`scripts/`、`docs/`、`pyproject.toml` 里，除迁移脚本、它的测试和本任务单外无结果 | P0 | 已完成 |
| `LS-03` | 证据 / 检索 | 新建资料库写的引擎名、索引版本 `meta.json` 的 `provider`、`signature`、索引文件名 | 落盘写的是 `cheap_first`、`tm_fts`、`tm_fts.sqlite3` | 新建的资料库和索引只出现 `library_search`、`fulltext_index.sqlite3` | P0 | 已完成 |

## 表 2：已有数据迁移

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `LS-04` | 证据 / 运维脚本 | 新增 `scripts/migrate/` 下一次性迁移脚本；作用于附录 A 列出的落盘标识 | 已有资料库里全是旧名，不迁移就搜不到 | 支持只看不改、反向执行，重复跑不出错，只改字符串和文件名不动索引内容；改名前先把 `-wal` 写回，有残留就报错停下。用临时目录造真实布局的测试覆盖正向、反向、重跑、残留 `-wal`；迁移后向量索引不用重算 | P0 | 已完成 |

## 表 3：配置、日志、契约与文档

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `LS-05` | 证据 / 部署 | 环境变量 `DEEPTUTOR_CHEAP_FIRST_*`（约 40 个）、`DEEPTUTOR_TM_FTS_BM25_B`；判定模型的 `DEEPTUTOR_CHEAP_FIRST_JEV_*`（学务的填空判定也在用）；`deploy/prod/compose.yaml`、`deploy/prod/.env.example` | 判定模型的设置挂在检索引擎名下 | 改为 `DEEPTUTOR_LIBRARY_SEARCH_*`、`DEEPTUTOR_FULLTEXT_INDEX_BM25_B`、`DEEPTUTOR_JEV_*`；仓库里找不到旧变量名 | P1 | 已完成 |
| `LS-06` | 证据 / 用户界面 | 日志事件名 `tm_fts_bm25_score`、`tm_fts_bm25_vocab_lookup`；报错文字；引擎说明；界面文案（中英日） | 日志和界面里的名字看不出在做什么 | 日志改为 `fulltext_index_*`；引擎说明写成人话；三种语言文案检查通过 | P1 | 已完成 |
| `LS-07` | 共享服务 / 文档与契约 | `web/contracts/`、`contracts/dt.retrieval_search.v5.json` 的描述、`docs/architecture.md`、`docs/development.md`、`docs/domain/map/contexts.yml`、`docs/DEAD_CODE_REMEDIATION.md`、各目录 README、`pyproject.toml` 的 import-linter 规则 | 路径和名字随改名失效 | 契约、架构、导入、规则写法等检查全部通过；契约字段不变，不升版本 | P1 | 已完成 |

## 表 4：验收与发布

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `LS-08` | 证据 / 测试环境 | 测试环境的数据 | 迁移和新代码要在真实布局上一起验证 | 先空跑再正式迁移，起新版本，用真实资料库搜一次、问一轮讲解；再反向迁移回旧版本确认能用。记录写在 PR 里 | P0 | 已完成 |
| `LS-09` | 证据 / 生产 | 生产 8 个资料库；生产服务器上的环境变量 | 项目负责人 12-27 已同意发布时迁移；发布本身仍按发布流程确认 | 停 app → 备份配置和 `meta.json` → 空跑 → 正式跑 → 起新镜像 → 搜一次；同时改掉旧变量名。8 个资料库都能搜到材料 | P0 | 待办 |

## 不在本清单里

- 本机运维脚本（不在仓库里）引用了旧模块路径，合入后另外更新。
- 每个资料库单独绑定 embedding 模型的那一套已经没用，归[死代码清单](../DEAD_CODE_REMEDIATION.md)。

---

## 附录 A：落盘与跨进程标识明细

| 位置 | 现值 | 读写它的代码 | 处理 |
|---|---|---|---|
| `<库根>/kb_config.json` 每个库的 `rag_provider` | `cheap_first` | `services/config/knowledge_base_config.py`、`knowledge/manager.py` | 迁移为 `library_search` |
| `<库目录>/metadata.json` 的 `rag_provider` | `cheap_first` | `knowledge/add_documents.py`、`initializer.py`；`manager.py` 读来回填配置 | 迁移为 `library_search` |
| `<库目录>/version-N/meta.json` 的 `provider`、`signature` | `tm_fts` | `tm_fts/storage.py` 写死，`tm_fts/pipeline.py` 按它找版本 | 迁移为 `library_search` |
| `<库根>/kb_config.json` 每个库的 `index_versions[]` 的 `provider`、`signature` | `tm_fts` | `knowledge/manager.py` 写入，内容由 `index_probe.py`、`index_versioning.py` 从各版本的 `meta.json` 读出；启动时不一定刷新 | 迁移为 `library_search` |
| `<库根>/kb_config.json` 的 `defaults.rag_provider`（公共库根和每个学生的库根） | `cheap_first`、空，或已删除引擎的名字（生产公共库根是 `llamaindex`） | `services/config/knowledge_base_config.py` 读作没设引擎的库的默认引擎，不认识的名字按 `library_search` 处理 | `cheap_first` 迁移为 `library_search`；不认识的名字也改为 `library_search`，在输出里单独列出原值和新值，反向不还原；空值不动 |
| `<库根>/kb_config.json` 的 `defaults.provider_modes` 的键 | 引擎名（生产是 `lightrag`） | `knowledge_base_config.py` 写，`pipelines/modes.py` 按引擎名读出默认检索方式 | 键为 `cheap_first` 的改为 `library_search`；不认识的引擎删掉这一项，单独列出，反向不还原 |
| `<库目录>/metadata.json` 的 `update_history[]` 的 `provider` | `cheap_first` | `knowledge/add_documents.py` 读出列表再追加一条，不看其中的 `provider` | 迁移为 `library_search`，落盘不留旧名 |
| `<库目录>/.indexing-run.json` 的 `provider` | `cheap_first` | `knowledge/indexing_run.py` 写，建索引进度接口原样返回 | 迁移为 `library_search` |
| `<库目录>/version-N/tm_fts.sqlite3`（及 `-wal`、`-shm`） | 文件名 | `tm_fts/storage.py`、`cheap_first/pipeline.py`（备份）、`move_guard.py` | 写回后改名为 `fulltext_index.sqlite3` |
| 版本目录名 `version-N` 及其中其他文件 | 不含引擎名 | — | 不动 |
| 向量索引 `bge_m3.manifest.json` 的指纹 | 按 SQLite 内容计算 | `hybrid/index.py` | 不动，改文件名不需要重算 |
| 会话记录、`retrieval_scores.jsonl` 里的 `provider` | `cheap_first` | 只在当前轮使用，历史不读 | 新记录写新名，历史不改 |
| 讲解↔检索接口的错误 `kb_provider_unsupported` 文字 | “not cheap_first” | `adapters/tm_service` | 错误码不变，只改文字 |
