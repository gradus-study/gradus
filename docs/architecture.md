# 架构

写给要跨块改代码的人：有哪些程序、一轮对话怎么走、数据存在哪、代码在哪找。

各块管什么、为什么这样分，见[产品与分工](rules/product.md)和[领域图](domain/README.md)，这里不重复。

## 有哪些程序

| 程序 | 代码 | 做什么 |
|---|---|---|
| 界面 | `web/`（Next.js） | 学生看到的页面。`web/proxy.ts` 把 `/api/*` 和 `/ws/*` 转给后端，浏览器不直接连后端 |
| 后端 | `deeptutor/`（FastAPI） | 账号、对话、课程与学习记录、找材料、普通模式的回答 |
| 讲解 | `tutor/`（FastAPI） | 学习模式里规划并写出回答。没有数据库，只写运行日志 |
| 登录 | Casdoor，现成程序 | 账号和权限 |
| 模型网关 | GoModel，现成程序 | 把模型请求转给各家供应商。本机开发可以不用 |

- 界面和后端在同一个容器，讲解另一个容器，两个容器用同一个镜像。怎么部署见 [deployment.md](deployment.md)。
- 后端和讲解的代码不能互相导入，只经 [`contracts/`](../contracts/CONTRACTS.md) 里的接口来往。
- 文字识别是单独的服务，由后端调用，见 [ocr](../deeptutor/services/ocr/README.md)。网页搜索用外部服务。可视化还没接入。

## 学习模式的一轮

1. 浏览器经 WebSocket `/ws`（`deeptutor/api/routers/unified_ws.py`）发来问题。
2. `TurnApplicationService`（`deeptutor/app/service.py`）登记这一轮并存下来，交给 `TurnEngine`，再由 `ChatOrchestrator` 选能力。学习模式选中 `tm_mastery`。
3. `tm_mastery`（`deeptutor/adapters/tm_service/capability.py`）组好请求，带上课程、学习记录和一次性的授权，发给讲解的 `POST /v1/turns`。
4. 讲解（`tutor/plugin/tm/services/dialogue_turn.py`）先请模型规划，需要时向后端要材料，再请模型写出回答。
5. 回答以 NDJSON 逐行传回。后端先存下事件，再推给浏览器，所以断线重连可以接着看。
6. 正文之后，讲解用 `learning_event` 报告这轮讲了什么，由学务决定怎么记。

普通模式不经过讲解，由后端的 `chat` 能力直接请模型回答。

| 方向 | 地址 | 凭据 |
|---|---|---|
| 后端到讲解 | `POST /v1/turns` | `TM_SERVICE_TOKEN` |
| 讲解到后端 | `/internal/tm/` 下的 `retrieval/search`、`retrieval/figures`、`session/source`、`source/text`、`learning/record`、`learning/about_me` | `TM_RETRIEVAL_TOKEN`，加上请求里带来的授权 |

授权由后端用 `TM_RETRIEVAL_SECRET` 签名，写明账号、工作区、这一轮和能读的资料库。这个密钥只留在后端。

讲解也可以把一轮交给学务完成（`handoff`），开关是 `TM_SERVICE_ACCEPT_HANDOFF`，默认关。

## 轮次和事件

- 新的入口都走 `TurnApplicationService`，不直接调用 `ChatOrchestrator`。去重、保存、回放、取消和恢复只在那里做。
- 浏览器断开不等于这一轮失败，也不能因此再跑一次。
- 界面按事件的序号判断先后，不按到达顺序。协议类型在 `deeptutor/core/stream.py`，说明见 [browser-turn-protocol.md](../contracts/browser-turn-protocol.md)。
- 改流式输出时要试这几种情况：重复提交、输出到一半重连、结束后回放、取消、进程中途退出。
- 默认一个后端进程。`system.json` 的 `backend_workers` 大于 1 时，必须在 `integrations.json` 的 `turn_coordination` 配 Redis，否则拒绝启动。Redis 只管协调和通知，不存对话。
- 建索引的进度另有记录，见 [rag](../deeptutor/services/rag/README.md)。

## 数据存在哪

全部在一个目录下。`DEEPTUTOR_HOME` 指向 `data/` 的上一级，不设就是启动时的目录；容器里是 `/app/data`。应用不读项目里的 `.env`。

| 位置（在 `data/` 下） | 内容 |
|---|---|
| `user/settings/` | 设置和供应商密钥，JSON 和 YAML |
| `user/chat_history.db` | 对话、消息、轮次、题目记录 |
| `user/workspace/` | 默认工作区：学习记录 `learning/mastery/mastery.sqlite3`、收藏、笔记和生成的文件 |
| `user/.runtime/` | 运行状态，如工作区登记 `workspaces.sqlite3` |
| `user/ocr/`、`user/usage.sqlite3` | 对话附件的文字识别任务；模型用量 |
| `users/<账号 ID>/` | 其他账号的数据，里面的结构和 `user/` 相同 |
| `knowledge_bases/` | 资料库的原文件和索引，每个版本一份 `tm_fts.sqlite3` |
| `parse_cache/` | 文档解析的缓存 |
| `system/` | 账号资料、登录会话、权限和审计；每个账号的阅读位置 `reading/positions.sqlite3` |

- 只用 SQLite，没有换成 PostgreSQL 或 MySQL 的设置。
- 学生自建的工作区可以在别的目录，它的学习数据在该目录的 `.deeptutor/data/`，备份时别漏掉。见 [workspace](../deeptutor/services/workspace/README.md)。
- 备份前先停掉程序：SQLite 有没合并的日志文件，只复制 `.db` 会丢最近的数据。
- 有的版本启动时会改数据库结构，旧程序读不了改过的库。升级前备份整个 `data/`。

## 后端里怎么找代码

| 要找什么 | 在哪 |
|---|---|
| HTTP 和 WebSocket 接口 | `deeptutor/api/routers/`，请求过滤见 [api](../deeptutor/api/README.md) |
| 一轮的执行 | `deeptutor/app/`、`deeptutor/runtime/`，独立进程见 [runtime](../deeptutor/runtime/README.md) |
| 对话的保存 | `deeptutor/services/session/`，别的块只用 `ports.py` 和 `events.py` |
| 账号和权限 | [access](../deeptutor/access/README.md)，业务代码只经这里判断权限 |
| 学务 | `deeptutor/learning/`，先读 [AGENTS.md](../deeptutor/learning/AGENTS.md) |
| 证据 | `deeptutor/services/rag/` 等，先读 [AGENTS.md](../deeptutor/services/rag/AGENTS.md) |
| 网页和论文搜索 | [search](../deeptutor/services/search/README.md) |
| 功能包的登记和装卸 | [modules](../deeptutor/modules/README.md) |
| 第三方插件 | [plugins](../deeptutor/plugins/README.md) |

跨块的导入由 `pyproject.toml` 里的 `import-linter` 规则把关，数据库归谁由 `scripts/checks/session_storage.py` 和 `tests/learning/test_db_boundary.py` 检查。

## 工具和能力

- **工具**是模型选用的一个操作，如 `web_search`。用户能开关的列在 `deeptutor/tools/builtin/__init__.py` 的 `USER_TOGGLEABLE_TOOL_NAMES`；其余按情境挂上，规则在 `deeptutor/agents/_shared/tool_composition.py`。
- **能力**负责完整的一轮，如 `chat`、`deep_research`、`mastery_path`。结束时都用 `emit_capability_result()` 给出结果和用量。
- 工具出现在列表里，不等于有权访问资源。账号授权、工作区分配和模块开关在列出时和调用时都要检查。
- 新增内置的工具或能力：在所属模块里实现，登记到 `deeptutor/modules/manifests/`，轻量描述写进 `deeptutor/tools/builtin_specs.py`。读描述时不能导入可选依赖。
