# 讲解服务（tutor）

学习模式里决定怎么讲、写出回答的程序。后端经 HTTP 调用它；两边用同一个镜像，各跑一个容器。它在整个系统里的位置见 [架构](../docs/architecture.md)，内部规则见 [AGENTS.md](AGENTS.md)。下面的命令都在 `tutor/` 目录下运行。

## 目录

| 位置 | 内容 |
|---|---|
| `service/tm_service/` | HTTP 入口。启动和环境变量见 [service/README.md](service/README.md) |
| `plugin/teaching_pipe.py` | 一轮的主流程和设置项 |
| `plugin/tm/services/` | 规划、写作、验算、检索和引用，各一个模块 |
| `plugin/tm/infra/` | 模型网关、提示词注册表、日志 |
| `plugin/tm/pipeline/` | 一轮之内传递的数据 |
| `plugin/runtime/` | 模型注册表和提示词 |
| `gates/` | 冻结的验收测试，不为了通过而改 |
| `scripts/` | 导出接口、核对调研引文 |
| `tests/` | 见下面的“测试” |

接口文件和样例在仓库根目录的 `contracts/`，和后端共用一份。正文的格式见 [presentation-contract.md](docs/specs/presentation-contract.md)。

## 一轮怎么走

1. `service/tm_service/app.py` 核对请求，每个请求新建一个 `Pipe`。
2. `teaching_pipe.py` 的 `_flow` 确定课程和学科，记下这一轮的设置。
3. `dialogue_turn.py` 请规划器定计划。规划器可以要材料、查教学 wiki、验算，按本轮学生记录摘要的编号打开记录。
4. 要转交学务就到此为止，不写正文；否则写作器按计划写回答。写作器没有工具。
5. 正文、来源和这轮讲了什么，依次发回后端。

## 不能破的约定

- 课程、学生情况和学习记录都归后端，这里只写自己的日志。
- 检索只经后端的接口，不在这里召回或排序。
- 改 `Valves` 的字段名会让服务器上已有的 `valves.json` 失效。
- 模型注册表或提示词加载失败要直接报错，不能换成默认值继续。

## 测试

离线运行，不调用真实模型：

```bash
pip install -r ../requirements/tutor-dev.txt -c ../deploy/prod/constraints.txt
export PYTHONPATH=tests/stubs:$PWD NO_PROXY=localhost,127.0.0.1,testserver
python -m pytest -q -p no:cacheprovider tests
python scripts/export_contracts.py --check
for gate in gates/*/; do python -m pytest -q -p no:cacheprovider "$gate" || exit 1; done
```

需要独立生成一份契约时，可加 `--contract tm.learning_event.v6`；同样支持
`--check`。这只处理指定契约及其样例，不代表全量契约检查通过。学习事件的嵌套版本
改变时，导出器拒绝覆盖同版本的 stream 契约，必须先升级外层版本。

| 目录 | 内容 |
|---|---|
| `tests/unit/` | 单个模块 |
| `tests/integration/` | 需要启动服务 |
| `tests/contract/` | 接口两边对得上 |
| `tests/acceptance/<功能>/` | 按功能验收 |
| `tests/support/`、`tests/stubs/` | 测试用的工具和替身 |

改提示词时，更新文件里的版本号，并同步 [INVENTORY.md](docs/prompts/INVENTORY.md) 和 `tests/fixtures/prompt_golden/VERSIONS.lock.json`。

## 依赖

直接依赖写在 `../requirements/tutor.txt`，版本由 `../deploy/prod/constraints.txt` 固定，和后端共用。升级其中一个包，两边的测试都要过。

## 许可

[MIT](LICENSE)。注明了其他许可的提示词文件，按文件里写的许可。
