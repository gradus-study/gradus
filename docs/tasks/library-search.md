# 任务单：把两个检索名字合成「资料库检索」

只做这一次，所以只有这份任务单，没有配套规则。做法见[多步任务](../rules/working-together.md#多步任务)。

## 要做成什么样

现在找材料的引擎有两个名字：`tm_fts` 把识别好的书按页写进 SQLite 全文索引，`cheap_first` 在它上面查（关键词召回、向量补漏、重排、判定）。两者其实是一个引擎，但 `tm_fts` 还被当成一个可以单独选的引擎露在界面上，两个名字也看不出在做什么。

做完以后：

- 只有一个引擎，代码里叫 `library_search`，界面上叫「资料库检索」。
- 它下面建索引的那一层叫 `fulltext_index`，中文叫「全文索引」，不再是一个可选的引擎。
- 代码、配置、落盘数据、日志里不再出现 `cheap_first` 和 `tm_fts`，也不留新旧名字的对照。

没选：

- `page_index`：和开源项目 PageIndex 重名，代码里 `page_index` 也已经用来表示页码。
- 落盘数据保留旧名，只改代码名：旧名会一直留在数据和日志里，代码读到 `cheap_first` 还要知道它就是 `library_search`，等于留了一层兼容。

## 为什么要迁移数据

不迁移就换名，生产上的资料库会全部搜不到东西：

- 程序读资料库配置时，遇到不认识的引擎名，会换成默认引擎并标成“需要重建索引”。
- 每个索引版本的 `meta.json` 里写着 `provider: tm_fts`，程序按这个找索引，常量改名后一个都找不到。

回滚也一样：旧版本不认识新名字，所以回滚前要先把迁移反着跑。

## 任务

| 编号 | 做什么 | 做完的标准 | 状态 |
|---|---|---|---|
| `LS-01` | 去掉 `tm_fts` 这个可选引擎：可选引擎列表、引擎清单里的「全文检索（TM FTS）」、界面选项和文案。散在各处的“是 `tm_fts` 或 `cheap_first`”的判断合成一处 | 引擎列表只剩「资料库检索」和连外部服务的几个；`git grep` 找不到成对判断这两个名字的地方 | 待做 |
| `LS-02` | 目录、模块、类、常量、测试文件改名：`pipelines/cheap_first` → `pipelines/library_search`，`pipelines/tm_fts` 并进去成为 `library_search/fulltext_index` | `git grep -i "cheap_first\|tm_fts\|CheapFirst\|TmFts"` 在 `deeptutor/`、`web/`、`tests/`、`scripts/`、`docs/`、`pyproject.toml` 里没有结果 | 待做 |
| `LS-03` | 落盘名改成新名：资料库配置的引擎名写 `library_search`，索引版本 `meta.json` 的 `provider`、`signature` 写 `library_search`，索引文件叫 `fulltext_index.sqlite3` | 新建的资料库和新建的索引只出现新名 | 待做 |
| `LS-04` | 一次性迁移脚本 `scripts/migrate/`：改每个资料库配置和 `metadata.json` 里的引擎名、每个索引版本 `meta.json` 里的名字，把 `tm_fts.sqlite3` 先写回再改名。支持只看不改、反向执行，重复跑不出错，只改名字不动索引内容 | 用临时目录造出真实布局的测试：正向、反向、重跑、残留 `-wal` 时停下报错；迁移后向量索引不用重算 | 待做 |
| `LS-05` | 环境变量改名：`DEEPTUTOR_CHEAP_FIRST_*` → `DEEPTUTOR_LIBRARY_SEARCH_*`，`DEEPTUTOR_TM_FTS_BM25_B` → `DEEPTUTOR_FULLTEXT_INDEX_BM25_B`；判定模型的几个（学习侧的填空判定也在用）改成 `DEEPTUTOR_JEV_*`。同步 `deploy/prod/compose.yaml`、`.env.example` | 仓库里找不到旧变量名 | 待做 |
| `LS-06` | 日志事件名、报错文字、界面文案（中英日）、引擎说明改用新名，说明写成人话 | 日志里是 `fulltext_index_bm25_score` 这类新名；三种语言的文案检查通过 | 待做 |
| `LS-07` | 重新生成前后端接口定义；改 `docs/`、各目录 README、`contexts.yml`、import-linter 规则里的路径 | 契约、架构、导入、规则写法等检查全部通过 | 待做 |
| `LS-08` | 测试环境验收：在测试环境的数据上先空跑再正式跑迁移，起新版本，用真实资料库搜一次、问一轮讲解，再反向迁移回旧版本确认能用 | 新旧两个方向都能搜到材料，记录在 PR 里 | 待做 |
| `LS-09` | 生产发布时迁移（负责人 12-27 已同意，发布本身仍按发布流程确认）：停 app → 备份配置和 `meta.json` → 空跑 → 正式跑 → 起新镜像 → 搜一次；同时改生产服务器上 `.env` 里的旧变量名 | 8 个资料库都能搜到材料 | 待做 |

`LS-01` 到 `LS-07` 在一个 PR 里做，因为改名只做一半时代码跑不起来。`LS-08` 在合入前做，`LS-09` 随下一次发布做。

## 不在这份任务单里

- 本机运维脚本（不在仓库里）引用了旧模块路径，合入后由 Lead 另外更新。
- 每个资料库单独绑定 embedding 模型的那一套已经没用，归死代码清理。

## 做完以后

全部“已完成”后，请一个没参与改名的人或 agent，在能跑全部测试的完整环境里逐项核对：旧名是否还有残留、迁移脚本能否正反跑、测试环境验收记录是否成立。核对通过后删掉这份任务单。
