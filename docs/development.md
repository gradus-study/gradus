# 本机开发

写给要在自己电脑上跑起来、改代码、跑测试的人。提交和开 PR 见 [CONTRIBUTING.md](../CONTRIBUTING.md)，程序怎么分工见 [architecture.md](architecture.md)。命令默认在仓库根目录运行。

## 安装

需要 Python 3.12–3.15（建议 3.12，CI 和镜像用 3.15t）、Node.js 22 和 Docker。Docker 只用来跑本地登录。

```bash
python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
python -m pip install -r requirements/full.txt -r requirements/dev.txt -c deploy/prod/constraints.txt
python -m pip install -e . --no-deps
python -m pip install ruff==0.17.3
(cd web && npm ci --legacy-peer-deps)
```

- 不要漏掉 `-c deploy/prod/constraints.txt`：它固定成 CI 和镜像用的版本。FastAPI 新一点，导出的接口文件就会不同，CI 不通过。
- 可选依赖用 `python scripts/install_extras.py <名字>` 装。它装失败也不会报错退出，输出里有 `pip exited` 就再跑一次。

## 登录和启动

必须登录才能用。`python scripts/dev_setup.py` 用 Docker 起一个本地 Casdoor，建好账号 `dev`，把设置写进 `.env.local`，再打印启动命令。密码是其中的 `GRADUS_DEV_PASSWORD`。换端口、清空重来见 [deploy/local](../deploy/local/README.md)。

本地 Casdoor 的数据库保存在 compose 创建的 `casdoor-data` 卷中。浏览器测试或其他本地验证结束后，使用当前工作树的 `.env.local` 清理账号和数据：

```bash
docker compose --env-file .env.local -f deploy/local/compose.yaml down -v
```

如果本机使用 Podman，把命令中的 `docker` 换成 `podman`。`dev_setup.py` 会按工作树路径设置独立的 `COMPOSE_PROJECT_NAME`，因此只会删除这一套本地 Casdoor 卷。

```bash
# 终端 1：后端，端口 8001；加 DEEPTUTOR_DEV_RELOAD=1 会在改代码后自动重启
set -a; . ./.env.local; set +a; python -m deeptutor.api.run_server
# 终端 2：界面
cd web && DEEPTUTOR_API_BASE_URL=http://127.0.0.1:8001 npm run dev -- -p 3782
```

打开 `http://localhost:3782`，不要用 `127.0.0.1`：登录后会跳回 `localhost`，换了名字就不认登录状态。

- 应用不会自己读 `.env` 或 `.env.local`，每个终端都要先载入。
- 后端默认只有本机能访问。要让同一局域网的设备访问，把 `.env.local` 里的 `BACKEND_HOST` 改成 `0.0.0.0`。
- 数据放在 `DEEPTUTOR_HOME` 下的 `data/`，`dev_setup.py` 已设成 `.local/dev/home`。没载入 `.env.local` 就运行后端或导出脚本，会写到仓库根的 `data/`。不要指向有真实学生数据的目录。
- 界面默认是英文，在“Settings → General”里换。下面的菜单名按中文界面写。
- 普通模式、对话标题和课程名建议用后端自己的模型：用管理员账号在“管理员面板 → 提供方”里加一个自定义端点，再到“模型”里加模型。

## 本机跑讲解要填哪些模型配置

学习模式的问题由后端交给 `tutor/`。它是单独的程序，有自己的模型设置，网页里选的模型对它不起作用。有一个兼容 OpenAI 的端点就够，不需要模型网关。

1. 先运行过 `dev_setup.py`。如果学习模式回答 `Unknown capability: tm_mastery`，说明装的包比代码旧，重新运行 `python -m pip install -e . --no-deps`。
2. 在 `.env.local` 里加下面几行。前三个值自己编，互不相同，每个至少 16 个字符。

   ```bash
   TM_SERVICE_TOKEN=...
   TM_RETRIEVAL_TOKEN=...
   TM_RETRIEVAL_SECRET=...
   TM_SERVICE_URL=http://127.0.0.1:8000     # 讲解的端口，用 TM_PORT 改
   TM_RETRIEVAL_URL=http://127.0.0.1:8001   # 后端的端口
   TM_HOST=127.0.0.1
   TM_MODEL_REGISTRY_PATH=../.local/dev/model_registry.json
   TM_MODEL_BASE_URL=https://your-endpoint.example/v1
   GOMODEL_API_KEY=...                      # 上面那个端点的密钥
   ```

3. 写 `.local/dev/model_registry.json`，`model` 填模型名：

   ```json
   {"version": "local",
    "providers": {"gomodel": {"protocol": "chat"}},
    "models": [{"id": "local", "provider": "gomodel", "model": "your-model-name"}],
    "default_planner": "local", "default_writer": "local"}
   ```

   - `protocol`：`chat` 用 `/chat/completions`，`responses` 用 `/responses`。
   - 模型要支持函数工具和 `tool_choice: "required"`。不支持就在它那一项加 `"tools": false`，这时规划不会查书。
   - 端点要接受 `minimal` 这一档思考强度，写回答时都用它。
4. 重启后端，让它也载入这些设置。再开一个终端启动讲解：

   ```bash
   set -a; . ./.env.local; set +a; sh tutor/service/start.sh
   ```

5. 登录，把输入框切到学习模式再提问。地址、密钥或模型名填错时，页面只会说这一轮没能规划出来，原因在 `tutor/plugin/runtime/logs/tm.log` 的 `detail`。

**课本要自己上传。** 在“知识库”里新建一个，选中它再点“上传”。讲解只查 `$DEEPTUTOR_HOME/data/knowledge_bases/kb_config.json` 里标了 `"purpose": "textbook"` 的知识库。现在没有页面能设，要在那个库的条目里手工加，不用重启，而且只能加给一个库。

下面的都可以不设，讲解照样能跑，只是少些东西：

| 没设 | 少了什么 |
|---|---|
| `LIBRARY_SEARCH_EMBED_URL`、`LIBRARY_SEARCH_RERANK_URL`、`LIBRARY_SEARCH_API_KEY_ENV`（默认指向 `LIBRARY_SEARCH_API_KEY`） | 资料库检索服务用于向量召回和精排；连接服务使用 `LIBRARY_SEARCH_SERVICE_URL` 与 `LIBRARY_SEARCH_TOKEN`。缺少模型服务配置时按服务降级策略处理 |
| `DEEPTUTOR_LIBRARY_SEARCH_QUERY_PROVIDER=deeptutor` | 不把问题改写成检索词，除非设了 `DEEPSEEK_API_KEY`。设了它就由后端自己的模型改写 |
| `OPENROUTER_API_KEY`，并把 `TM_JEV_URL` 和 `DEEPTUTOR_JEV_URL` 都设成 `https://openrouter.ai/api/alpha/decisions` | 不判断材料是否相关，不选课本里的图；讲解的日志有 `[judge]`，学科靠关键词猜 |
| `EXA_API_KEY`、`TAVILY_API_KEY` | 没有网页搜索 |

## 测试

前端测试新增行的真实等待、当前时间和随机数检查：`python3 scripts/checks/web_test_determinism.py --base-ref origin/main`（需要 web 已安装的 ESLint）。规则由检查脚本启用，全量 `npm run lint` 不拦存量。必须保留的用法写 `// eslint-disable-next-line no-restricted-syntax -- 原因` 或 `no-restricted-properties`，不能省略原因。规则测试在 `web/` 下跑 `node --test scripts/test-determinism.test.mjs`；过滤器测试跑 `python3 -m unittest discover -s tests/checks -p test_web_test_determinism.py`。

测试稳定性修复清单由 `python scripts/checks/test_determinism.py --report`（后端）和 `python3 scripts/checks/web_test_determinism.py --report`（前端）共同生成，按 `contexts.yml` 和文件数统计，逐处判断后按上下文分 PR 修复。容器内只装 Node 时，先用 `GRADUS_TEST_DETERMINISM=1 npx eslint . --format json` 导出结果（退出码 1 表示有诊断，2 表示运行失败），再在宿主机给前端检查传 `--eslint-json <结果文件>`。

改动时先跑相关的测试，全量交给 CI。测试不调用真实模型。

| 改了什么 | 跑什么 |
|---|---|
| 后端 | `python -m pytest <相关目录>`、`ruff check deeptutor tutor scripts`、`lint-imports`、`python scripts/check_architecture.py`；全量是 `python -m pytest tests deeptutor/learning/tests` |
| 后端路由 | `python scripts/build_router_index.py`，提交生成的文件 |
| 给界面用的接口 | `python scripts/export_frontend_contracts.py`，再 `npm --prefix web run contracts:generate`，提交生成的文件 |
| `contracts/` 里的接口 | 在主人那边改代码；后端运行 `python scripts/export_contracts.py`，讲解运行 `python tutor/scripts/export_contracts.py`，`lib.*` 运行 `python library_search_service/export_contracts.py`；各自的 `--check` 检查生成文件 |
| 界面 | 在 `web/` 下 `npm run check:fast`；`npm run check` 另外构建并检查页面体积 |
| 学生离不了的流程（登录、提问、停止、断线、读书） | `bash .github/scripts/browser-tests.sh <输出目录>`：在本机起整套程序和假模型，用浏览器跑。先装好 `requirements/tutor-dev.txt`，再在 `web/` 里运行 `npx playwright install chromium webkit`。不在 CI 里跑的浏览器测试和原因写在 `web/tests/not-in-ci.json` |
| 讲解 | 见 [tutor/README.md](../tutor/README.md#测试)；另在仓库根目录跑 `ruff check deeptutor tutor scripts` |
| 模块清单或依赖 | `python scripts/sync_module_requirements.py`，见 [modules](../deeptutor/modules/README.md) |
| 文档 | `python scripts/checks/rules.py`、`python docs/site/build.py --workspace . --allow-missing`。CI 会连另两个仓库一起查，本机要查全，把它们克隆到 `repos/`，再去掉这个参数 |
| CI 怎么分片 | `python scripts/checks/shards.py backend --total 4`、`python scripts/checks/shards.py web --total 2`，只核对每个测试恰好跑一次 |
| PR 改动行覆盖率 | `bash scripts/checks/local_diff_coverage.sh origin/main`，要求工作区干净，按与基准分支的 merge-base 到 HEAD 生成改动文件清单；运行现有测试并分别检查后端（含服务）、讲解和界面的改动行覆盖率；界面的纯注释行按锁定版本的 TypeScript 语法树 token 排除，扫描结果缺失会失败；本机由宿主机生成改动文件清单后传入 Node 容器，CI 同时运行 `scripts/checks/comment_only_lines.test.mjs`；服务测试需要 Python 3.14 和 `requirements/library-search-service-dev.txt`，可用 `LIBRARY_SERVICE_PYTHON` 指定其解释器；还需要 Python 开发依赖、Podman 和 `node:22.23.4-slim` 镜像 |
| 死代码（交回前必跑） | `bash scripts/checks/local_dead_code.sh origin/main`：对比 `origin/main` 依次跑 ruff、后端测试稳定性、knip、入口清单、基线、vulture、转发文件和脚本登记，列出全部问题后再返回失败；需要 Python 开发依赖，以及装好 `web/node_modules` 的 Node.js 22（没有 npm 时用 Podman 的 `node:22.23.4-slim` 镜像） |
| 后端测试稳定性 | `python scripts/checks/test_determinism.py --base-ref origin/main`：只查三个后端测试目录的改动行；`--report` 列出全部存量，按 `contexts.yml` 分组统计文件数并列出具体位置。普通 `ruff check` 不启用 `TID251`，避免存量进入门禁；脚本单独选择该规则。直接导入在内存中展开后交给 Ruff，保留源文件行号；仅放过 `asyncio.sleep(0)`（包括别名和 `delay=0`），有意使用的 API 须在同一行写 `# noqa: TID251 -- 原因` |
| 死代码周报（不是门禁） | `python scripts/checks/dead_code_report.py --output <文件>`：列出重复代码、依赖、业务代码到不了的模块、全量数量，以及入口清单和基线比上周的增减。CI 每周一跑一次，也能在 Actions 里手动运行，结果在运行摘要和构建产物里。本机要 Python 3.13 或更早（deptry 没有无 GIL 版本）、开发依赖和装好的 `web/node_modules`；单列业务代码到不了的模块用 `python scripts/checks/reachable_modules.py` |

后端和讲解的 CI 测试会用 `pytest-randomly==5.1.0` 打乱顺序。每次运行的摘要会打印种子和 worker 数；后端分片、`pytest-xdist` 和讲解测试都使用同一个种子。CI 只关闭 pytest-randomly 每个测试前重置 Python `random` 状态的功能（`--randomly-dont-reset-seed`），因为这项任务只检查测试顺序，测试自己的随机行为应继续按现有方式控制。

界面单元测试的 CI 也会用 Vitest 的 `--sequence.shuffle --sequence.seed=N` 打乱顺序；种子使用 GitHub Actions 的 `github.run_id`，并在测试开始前写入每个 `web-unit` 分片的摘要，失败时也能看到。相同的 Vitest 版本、种子和文件集合会得到相同的打乱顺序。分片会改变文件集合，worker 数会影响并行时序；复现时保留原来的文件参数、`--shard` 和 `--maxWorkers`，不要只复制种子。定位时可以另外用 `--maxWorkers=1` 排除并行影响，但这不能代替原来参数下的复现。

本机默认保留固定顺序，便于日常开发获得稳定反馈；要复现 CI 或主动找顺序依赖，在 `web/` 运行 `npm run test:unit -- --sequence.shuffle --sequence.seed=N`。关闭本机打乱时去掉这两个 `--sequence` 参数；如果项目脚本或 CI 传入了它们，使用 Vitest 的最后一个同名参数覆盖为 `--sequence.shuffle=false`。

要复现 CI 的一次运行，把摘要里的 `N` 和 `W` 代入下面命令；分片也要保持相同：

```bash
python -m pytest -q -p no:cacheprovider -p randomly --randomly-seed=N \
  --randomly-dont-reset-seed -n W -p tests._support.shard --shard 1/1 \
  tests/ deeptutor/learning/tests --ignore tests/integration/test_prompt_cache.py \
  --ignore tests/library_search_service
```

讲解测试在 `tutor/` 目录运行同样的 pytest 参数，并把测试路径改成 `tests`。pytest-randomly 会经入口点自动加载，本机关闭打乱时用 `-p no:randomly` 替换 `-p randomly`，并去掉 `--randomly-seed=N` 和 `--randomly-dont-reset-seed`；worker 数可以保留或去掉 `-n W`。

相同种子会固定收集到的测试顺序，但 `-n W` 下测试分到哪个 worker 还受执行时机影响。定位顺序依赖时，先用 `-n 0`（或去掉 `-n W` 并加 `-p no:xdist`）和同一种子复现，再缩小测试范围；并行运行的原始 worker 数也要保留在报告里。

- 有的测试需要 Redis 或系统程序，没有就跳过。报告结果时写明跳过了什么。
- `tests/integration/test_prompt_cache.py` 要设 `DEEPTUTOR_CACHE_E2E=1`，会真的调用模型并花钱。
- 测试数据用编的，不用真实对话或课本。
- 后端检索编排的测试在 `tests/services/rag/` 和 `tests/adapters/test_tm_*.py`；编排实现位于 `deeptutor/services/rag/pipelines/library_search/`，解析与切段在 `document_parsing.py`、`chunking.py`、`parse_signatures.py`、`tokenizer.py` 等模块，调用资料库检索服务，不在后端构建向量索引，也不直接打开全文索引文件。
- `library_search_service/` 的契约测试随后端测试运行，保持契约模型不导入 FAISS。服务行为测试（`tests/library_search_service/`）不随后端测试运行，用 Python 3.14，先安装 `requirements/library-search-service-dev.txt`，再运行 `python -m pytest -q --confcutdir=tests/library_search_service tests/library_search_service` 和 `python -m pytest -q --noconftest tests/checks/test_library_service_boundaries.py`。CI 与改动行覆盖率把服务代码计入后端的 95% 门槛。

## 持续运维检查

部署时可以用 `scripts/ensure_create_library_default.py` 核对 Casdoor
里是否有允许全体账号建资料库的授权。默认只读；在已经载入部署环境配置的
应用容器里加 `--apply` 才会补上缺少的授权：

```bash
compose exec -T app python scripts/ensure_create_library_default.py
compose exec -T app python scripts/ensure_create_library_default.py --apply
```

`scripts/checks/session_storage.py` 没有独立的命令行入口。下面的离线测试导入
`storage_sites`，静态扫描学务规则指定的模块和仍保留存储实现的
`deeptutor.services.session.workspace_runtime`
中的会话存储访问，并与已审查的例外清单比对：

```bash
python -m pytest -q tests/checks/test_session_storage.py
```

这两项检查都不需要真实学生数据；默认建库授权的 `--apply` 例外，它只应在
已确认目标环境和变更范围后运行。

资料库检索服务上线或迁入后，在已载入部署环境配置的 `app` 容器里运行冒烟检查。
脚本只经后端客户端调用检索服务，不直接读取索引或数据库；课本库加
`--require-vectors`，任一库失败时退出码为 1：

```bash
python scripts/library_search_smoke.py
python scripts/library_search_smoke.py --require-vectors <课本库标签>
```

## 排查

- 后端卡住：主循环停顿超过 `GRADUS_LOOP_LAG_DUMP_SECONDS`（默认 5）秒时，日志里有调用栈。停顿超过 `GRADUS_LEASE_MAX_LOOP_STALL_SECONDS`（默认 120）秒，这个进程就不再续占正在跑的轮次。
- 页面能打开但没有回答：先看浏览器的请求有没有到对的后端，再看后端日志，最后看讲解的日志。
