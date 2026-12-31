# 架构

了解 Gradus 从这一页开始。由外到内，依次回答：这是什么、由哪些程序组成、每个程序里有哪些模块、一个问题怎么变成回答、数据存在哪和出错怎么办、为什么这样做。文末有术语表。

每块的详细规则在 [docs/rules/](rules/README.md)，安装和测试见 [本机开发](development.md)，部署见 [deployment.md](deployment.md)。

## 1. 这是什么，给谁用

**Gradus 是帮大学生自学的 AI 导师。最看重“说人话”：按这个学生的水平和背景讲，让他听得懂。** 找材料、管课程、记学习进度，都为讲解服务。学生想直接看答案就给，不设关卡。为什么这样排轻重，见 [产品与分工](rules/product.md)。

| 谁 | 用它做什么 |
|---|---|
| 学生 | 围绕一个问题连续提问，发照片和文件，在线看书、选中一段提问，管自己的课程和资料 |
| 管理员 | 放进课本，管账号、权限和可用的模型 |

图一：Gradus 和外面的人、外面的服务。

```mermaid
flowchart LR
  student["学生<br/>在浏览器里提问、看书、管课程"]
  admin["管理员<br/>放课本，管账号和模型"]
  gradus["Gradus<br/>按学生的水平讲解，讲的内容有出处"]
  llm["模型供应商<br/>想怎么讲、写回答、给材料排序"]
  search["网页搜索<br/>Exa、Tavily、Jina Reader、arXiv 等"]
  ocr["文字识别<br/>MinerU、PaddleOCR，或自有的 gradus-ocr"]
  student -->|提问、发文件| gradus
  admin -->|上传课本、分配权限| gradus
  gradus -->|调用模型| llm
  gradus -->|课本不够时搜网页、读网页| search
  gradus -->|把扫描页转成文字| ocr
```

- 讲解的模型调用，以及资料库检索服务的向量化、重排，经模型网关；后端其他的模型调用按自己的设置连接。判断检索结果是否对口的模型，后端和讲解都直接经 OpenRouter 调用。
- 网页搜索和文字识别都按配置的密钥启用，没配就没有。
- 可视化（画图）在单独的 gradus-viz 仓库，**还没接入**，线上看不到它画的图。

## 2. 由哪些程序组成

**学生只碰得到界面和登录页。界面把请求转给后端；学习模式的每一轮，后端再交给讲解。**

图二：程序和它们之间的调用。

```mermaid
flowchart TB
  browser["浏览器"]
  subgraph app["app 容器"]
    web["界面 web/<br/>Next.js：页面，转发请求"]
    backend["后端 deeptutor/<br/>FastAPI：账号、对话、课程、找材料、普通模式"]
  end
  tutor["讲解 tutor/<br/>FastAPI：学习模式里规划并写出回答"]
  lss["资料库检索服务 library_search_service/<br/>FastAPI（Python 3.14 + FAISS）：索引与检索"]
  casdoor["登录 Casdoor<br/>账号、分组，判定权限"]
  gomodel["模型网关 GoModel<br/>把模型请求转给各家供应商"]
  data[("data/ 目录<br/>SQLite 和文件")]
  lss_data[("library-search 数据目录<br/>全文索引和向量索引")]
  ocr["文字识别<br/>云端引擎或 gradus-ocr"]
  search["网页搜索<br/>外部服务"]
  providers["模型供应商"]
  browser -->|页面、/api、/ws、/files| web
  browser -->|登录页| casdoor
  web -->|转发 /api、/ws、/files| backend
  backend -->|POST /v1/turns，收 NDJSON 事件| tutor
  tutor -->|/internal/tm/ 下要材料、学生情况| backend
  backend -->|/internal/lib/ 检索、读写索引、查状态| lss
  backend -->|登录，问能不能做| casdoor
  backend -->|读写| data
  lss -->|读写| lss_data
  tutor -->|规划、写作| gomodel
  lss -->|向量化、重排| gomodel
  backend -->|普通模式等，按自己的模型设置| providers
  gomodel -->|转发| providers
  backend -->|识别扫描页| ocr
  backend -->|搜索、读网页| search
```

| 程序 | 代码 | 做什么 | 怎么被调用 |
|---|---|---|---|
| 界面 | `web/`（Next.js、React） | 学生看到和点的页面 | 浏览器访问。`web/proxy.ts` 把 `/api/*`、`/ws/*`、`/files/*` 转给后端，浏览器不直接连后端。上传文件和建资料库走 `web/app/` 里的专门接口（`files/uploads/`、`api/knowledge-bases/`），由它们转给后端 |
| 后端 | `deeptutor/`（FastAPI） | 账号、对话、课程与学习记录、找材料、普通模式的回答 | 界面经 HTTP 和 WebSocket；讲解经 `/internal/tm/` |
| 讲解 | `tutor/`（FastAPI） | 学习模式里规划并写出回答。没有数据库，只写运行日志 | 只有后端调用，`POST /v1/turns`，回答按 NDJSON 逐行返回 |
| 资料库检索服务 | `library_search_service/`（FastAPI、Python 3.14、FAISS） | 维护全文与向量索引，执行检索、精排和文档读写 | 只有后端调用，`/internal/lib/*`，只在内部网络可达，不开端口 |
| 登录 | Casdoor，现成程序 | 登录、账号、分组，判定权限 | 后端经 OIDC 登录、经它的接口问权限；管理员用它自己的管理页 |
| 模型网关 | GoModel，现成程序 | 把模型请求转给各家供应商，用 OpenAI 的接口格式 | 讲解的模型调用、资料库检索服务的向量化和重排。本机开发可以不装，直接连模型 |
| 文字识别 | 云端引擎，或 gradus-ocr 仓库的服务 | 把扫描页转成文字 | 后端调用，见 [ocr](../deeptutor/services/ocr/README.md) |
| 网页搜索 | 外部服务 | 搜网页、读网页 | 后端调用，见 [search](../deeptutor/services/search/README.md) |

- **Gradus 自己有三个程序：`app`（界面和后端同一个容器）、`tm-service`（讲解，与 `app` 共用镜像）和 `library-search`（资料库检索服务，独立镜像）。** 部署时还有 Casdoor、GoModel，和旧版网页搜索的 `searxng`、`bridge`，共七个容器，见 [deployment.md](deployment.md)。
- **后端和讲解的代码不能互相导入，只经 [`contracts/`](../contracts/CONTRACTS.md) 里的接口来往。** `scripts/checks/tutor_boundary.py` 检查。
- **网页和后端之间的协议另有版本**，见 [browser-turn-protocol.md](../contracts/browser-turn-protocol.md)。版本不同的网页会被拒绝，所以界面和后端一起发布。
- **后端检索编排位于 `deeptutor/services/rag/pipelines/library_search/`。** 查询计划、学生资料与课本的检索组织、解析切段（`document_parsing.py`、`chunking.py`、`parse_signatures.py`、`tokenizer.py`）和网页补搜留在这里；全文索引的读写和向量索引只由资料库检索服务负责，后端经 `library_search_readers.py` 或客户端读取，见[编排说明](../library_search_service/integration.md)。
- 后端自己的模型调用（普通模式、起标题等）按 `data/user/settings/` 里的供应商设置去连，**还没有统一走网关**。
- 部署配置里的 `searxng`、`bridge` 是旧版本的网页搜索，现在的后端不用；但 `app` 仍等 `bridge` 健康才启动，暂时要一起跑。

### 代码在哪个仓库

| 仓库 | 放什么 |
|---|---|
| gradus | 界面、后端和讲解，还有规则、词表和开发者网站。界面和后端是在开源项目 DeepTutor 上改的，改过的文件开头有一行声明；讲解是自己写的，在 `tutor/` |
| gradus-ocr | 文字识别服务 |
| gradus-viz | 可视化，还没接入 |

讨论、研究依据和内部材料在单独的私有仓库，没有程序。为什么这样分，见 [repositories.md](rules/repositories.md)。

## 3. 每个程序里有哪些模块

模块是按职责分的一块代码，有自己的数据和对外的入口。**一个模块只走别的模块公开的入口，不读对方的数据库，不调用对方的内部代码。** 哪个文件归哪个模块，以根目录的 [contexts.yml](../contexts.yml) 为准，没登记的看本节的表；目录不等于归属。

### 界面

| 模块 | 负责什么 | 只有它能改的数据 | 别人从哪里用它 | 代码 |
|---|---|---|---|---|
| 用户界面 | 显示和操作，不做教学判断。回答按讲解定的格式显示 | 主题这类纯界面偏好，存在浏览器里。每本书读到哪页现在也还只存在浏览器里，后端已经能按账号保存，归证据 | 只有学生用 | `web/`。和后端通信、流式回答、公式处理在 `web/core/`，先读 [web/AGENTS.md](../web/AGENTS.md) |

### 后端

| 模块 | 负责什么 | 只有它能改的数据 | 别人从哪里用它 | 代码 |
|---|---|---|---|---|
| 对话记录 | 保存消息、附件引用、每轮的事件和要点；开始、取消、回放一轮；删对话时通知别的模块 | `chat_history.db` | 一轮的命令只经 `TurnApplicationService`（`deeptutor/app/service.py`）；别的模块只用 `deeptutor/services/session/ports.py` 和 `events.py`；讲解读较早的原文用 `/internal/tm/session/source` | `deeptutor/services/session/`；一轮的执行在 `deeptutor/app/`、`deeptutor/runtime/` |
| 账号与权限 | 你是谁、你能做什么。登录会话、“关于我”、笔记；判定转交 Casdoor | `data/system/` 下的账号资料、登录会话、审计和各人的凭据；笔记（工作区的 `co-writer/documents/`） | 业务代码只用 `deeptutor/access/` 的 `check`、`require`、`list_visible`，不看角色，不直接请求 Casdoor | `deeptutor/access/`、`deeptutor/multi_user/`，先读 [access](../deeptutor/access/README.md) |
| 学务 | 课程、学到哪了、学习记录、掌握度；判断一轮属于哪门课；接手讲解转来的请求（学务 agent） | `mastery.sqlite3` | 后端代码用 `deeptutor/learning/service.py` 的 `LearningService`、`turn_hooks.py`；界面用 `/api/courses` 等；讲解用 `/internal/tm/learning/about_me` | `deeptutor/learning/`、`deeptutor/capabilities/academic/`、`deeptutor/capabilities/mastery/`，先读 [AGENTS.md](../deeptutor/learning/AGENTS.md) |
| 证据 | 资料库、课本、题库；按请求找材料并注明出处；读出附件里的文字 | `knowledge_bases/`、`parse_cache/`、题库，各账号在每本书读到哪页（`system/reading/positions.sqlite3`） | 讲解用 `/internal/tm/retrieval/search`、`/internal/tm/source/text`，`/internal/tm/retrieval/figures` 接口已有，讲解还没调用；后端代码用 `deeptutor/services/rag/__init__.py` 导出的名字和 `deeptutor/evidence/catalog.py` | `deeptutor/services/rag/`、`kb_catalog/`、`parsing/`、`ocr_incremental/` 等，先读 [AGENTS.md](../deeptutor/services/rag/AGENTS.md) |
| 普通模式与工具 | 普通模式的回答：让模型反复调用工具直到做完。工具的登记和调用 | 不读写学生记录 | 能力和工具登记在 `deeptutor/modules/manifests/` | `deeptutor/agents/chat/`、`deeptutor/tools/`、`deeptutor/capabilities/` |
| 网页搜索 | 搜网页、读网页、找论文 | 无学生数据 | 只用 `web_service_impl.py` 的 `WebServiceFacade` | `deeptutor/services/search/` |
| 文字识别客户端 | 给附件排识别任务、选引擎、防重复付费 | `user/ocr/` | `factory.get_ocr_service()` | `deeptutor/services/ocr/`；资料库的扫描件归证据的 `ocr_incremental/` |

讲解每轮要的东西分属不同模块，都在 `deeptutor/adapters/tm_service/`：组请求和读事件流的 `capability.py`、学生情况的 `snapshot.py` 归学务，`retrieval_*.py` 归证据，`session_source.py` 归对话记录。见 [tm_service](../deeptutor/adapters/tm_service/README.md)。

### 讲解

| 模块 | 负责什么 | 只有它能改的数据 | 别人从哪里用它 | 代码 |
|---|---|---|---|---|
| 讲解 | 规划这一轮讲什么，写出回答，检查引用和公式；判断材料够不够、可不可信 | 只有自己的运行日志 | 后端用 `POST /v1/turns`（`tutor/service/tm_service/app.py`）；它向后端要东西只经 `tutor/service/tm_service/bridge.py` | `tutor/plugin/tm/services/`，先读 [tutor/AGENTS.md](../tutor/AGENTS.md) |
| 模型调用 | 调模型、重试、判断正文是否被截断 | 无 | 讲解内部调用 | `tutor/plugin/tm/infra/model_gateway.py`、`judge.py`，不归讲解 |

### 后端里找代码

| 要找什么 | 在哪 |
|---|---|
| HTTP 和 WebSocket 接口 | `deeptutor/api/routers/`，按它服务的模块处理，不因为页面调用它就归界面。请求过滤见 [api](../deeptutor/api/README.md) |
| 一轮的执行、子进程解析文件 | [runtime](../deeptutor/runtime/README.md) |
| 功能包的登记和装卸 | [modules](../deeptutor/modules/README.md) |
| 第三方插件 | [plugins](../deeptutor/plugins/README.md) |
| 工作区 | `deeptutor/services/session/workspace_runtime.py` |

**能力和工具：**

- **能力**负责完整的一轮，如 `chat`、`tm_mastery`、`deep_research`。后端自己跑的能力（如 `chat`、`deep_research`）结束时用 `emit_capability_result()`（`deeptutor/agents/_shared/capability_result.py`）给出结果和用量；`tm_mastery` 转发讲解的事件，不用它。
- **工具**是模型选用的一个操作，如 `web_search`。用户能开关的列在 `deeptutor/tools/builtin/__init__.py` 的 `USER_TOGGLEABLE_TOOL_NAMES`；其余按情境挂上，规则在 `deeptutor/agents/_shared/tool_composition.py`。
- 工具出现在列表里，不等于有权访问资源。账号授权、工作区分配和模块开关在列出时和调用时都要检查。
- 新增内置的工具或能力：在所属模块里实现，登记到 `deeptutor/modules/manifests/`。`deeptutor/tools/builtin_specs.py` 从清单读出，不用改。

**谁来检查边界：**

| 检查 | 管什么 |
|---|---|
| `lint-imports`（`pyproject.toml` 里的规则） | 后端模块之间只用公开入口。`ignore_imports` 是还没清理的旧引用，只减不加 |
| `scripts/checks/tutor_boundary.py` | 后端和讲解不互相导入 |
| `scripts/checks/session_storage.py`、`tests/learning/test_db_boundary.py` | 谁能打开哪个数据库、写哪张表 |
| `npm run architecture:check`（在 `web/` 下） | 界面各目录之间的引用方向，不许循环引用；`web/core/` 只引用允许的包 |

**还没做到：**

- 学务和证据还在互相直接引用代码，都登记在 `ignore_imports` 里。
- 人设的代码 `deeptutor/services/persona/` 还登记在学务名下。
- 文字识别、网页搜索和模型各记各的用量，没有统一的账本，也没有按学生的额度。

## 4. 一次请求怎么走

网页命令使用严格的 9.0 协议，已退役的答题、跳过字段即使为空也拒绝。浏览器不确定是否送达的缓存通过独立恢复路由按原编号、后继和编辑前序原子对账，不取消原轮次、不改历史学习记录；删除事务留下最小编号标记防止延迟重放，硬删会话清理完整恢复关联。详见[浏览器协议](../contracts/browser-turn-protocol.md)及[一次升级说明](browser-turn-v9-upgrade.md)。

**学习模式的一轮：后端登记并保存这一轮，带上课程和学习情况交给讲解；讲解先规划、按需要材料，再写出回答，逐行传回；后端给每个事件编号，存下来，推给浏览器；最后学务按讲解的报告记学习记录。**

图三：学习模式的一轮。

```mermaid
sequenceDiagram
  participant B as 浏览器
  participant S as 后端·对话记录
  participant A as 后端·学务
  participant T as 讲解
  participant E as 后端·证据
  participant G as 模型网关
  B->>S: WebSocket /ws 发起一轮，能力为 tm_mastery
  S->>S: 去重，存下学生的话，登记这一轮
  S->>A: 这一轮属于哪门课
  A-->>S: 课程和学习情况
  S->>T: POST /v1/turns，带对话、课程、学习情况和本轮授权
  T->>A: 读“关于我”
  T->>G: 规划这一轮讲什么
  loop 规划时需要材料
    T->>E: 找材料或读原文，带上授权
    E->>G: 向量化、重排
    E-->>T: 材料和出处，或说明没查成
  end
  alt 归讲解
    T->>G: 按计划写回答
    T-->>S: 逐行返回 status、content，最后 sources、turn_points、learning_event、done
    S-->>B: 每个事件编号，存库，推给浏览器
    S->>A: 这一轮讲了哪些知识点
    A->>A: 写学习记录，重算学习进度
  else 归学务，开关默认关
    T-->>S: handoff、done
    S->>A: 学务 agent 在同一轮里回答
  end
```

| 步骤 | 代码 |
|---|---|
| 收到浏览器的命令 | `deeptutor/api/routers/unified_ws.py` |
| 去重、保存、回放、取消、恢复 | `TurnApplicationService`（`deeptutor/app/service.py`），再到 `deeptutor/services/session/turns/` |
| 按请求选能力 | `TurnEngine`（`deeptutor/runtime/turn_engine.py`）交给 `ChatOrchestrator`（`deeptutor/runtime/orchestrator.py`），用请求里写明的能力，没写就是 `chat` |
| 组请求、读讲解的事件流、收学习事件 | `deeptutor/adapters/tm_service/capability.py` |
| 讲解的一轮 | `tutor/service/tm_service/app.py` 收请求，`tutor/plugin/teaching_pipe.py` 接线，`tutor/plugin/tm/services/dialogue_turn.py` 先规划再写作 |
| 学习事件变成学习记录 | `deeptutor/learning/turn_focus.py` |

- **用哪种能力由界面在请求里写明，后端不按内容猜。** 学习模式是 `tm_mastery`；在学习模式里设计课程大纲时是 `mastery_path`，也不经讲解（`web/core/turn/mastery-capability.ts`）。
- **新的入口都走 `TurnApplicationService`，不直接调用 `ChatOrchestrator`。** 去重、保存、回放、取消和恢复只在那里做。
- **讲解要的东西都经后端的 `/internal/tm/` 接口拿。** 每个请求带两样凭据：请求头里的 `TM_RETRIEVAL_TOKEN`，证明是讲解；请求里的授权，由后端每轮用 `TM_RETRIEVAL_SECRET` 签名，写明账号、工作区、这一轮、能读哪些资料库和过期时间（`retrieval_grant.py`）。这个密钥只留在后端。后端调讲解用 `TM_SERVICE_TOKEN`。
- **讲解只报告这一轮讲了什么（`learning_event`），怎么记由学务决定。** 讲解不写学生的记录。
- **转交学务的开关是 `TM_SERVICE_ACCEPT_HANDOFF`，默认关。** 后端每轮在请求里写明能不能转交（`handoff_allowed`）；关着时讲解不转交，这一轮自己答。
- 接口每个字段的意思、出错时返回什么，见 [CONTRACTS.md](../contracts/CONTRACTS.md)。

**普通模式不经过讲解。** 后端的 `chat` 能力（`deeptutor/agents/chat/`）按后端自己的模型设置请模型回答，可以调用工具；保存、回放和断线重连和学习模式一样，都经 `TurnApplicationService`。

## 5. 数据存在哪，出错怎么办

### 存储

**后端的数据都在一个 `data/` 目录下，只用 SQLite 和文件。** `DEEPTUTOR_HOME` 指向 `data/` 的上一级，不设就是启动时的目录；容器里是 `/app`，数据在 `/app/data`。应用不读项目里的 `.env`。没有换成 PostgreSQL 或 MySQL 的设置。

| 位置（在 `data/` 下） | 内容 | 归谁 |
|---|---|---|
| `user/settings/` | 设置和供应商密钥，JSON 和 YAML | 后端 |
| `user/chat_history.db` | 对话、消息、轮次和事件 | 对话记录 |
| `user/workspace/` | 默认工作区：学习记录 `learning/mastery/mastery.sqlite3`，收藏、笔记（`co-writer/documents/`）和生成的文件 | 学习记录归学务，笔记归账号与权限 |
| `user/.runtime/` | 运行状态，如删除会话时用来互斥的 `workspaces.sqlite3` | 后端 |
| `user/ocr/` | 附件的识别任务、结果和花费 | 文字识别客户端 |
| `user/usage.sqlite3` | 模型用量 | 后端 |
| `users/<账号 ID>/` | 其他账号的数据，里面有自己的 `user/`、`knowledge_bases/` 等，结构和 `data/` 相同 | |
| `knowledge_bases/` | 管理员账号的资料库：原文件、资料信息和解析产物；`.opening/` 是让 PDF 很快打开的索引，删了会自动重建。全文与向量检索索引由独立的 `library-search` 服务保存，不在这里 | 证据 |
| `parse_cache/` | 文档解析的缓存 | 证据 |
| （独立挂载目录） | `library-search` 服务的全文索引、向量索引和服务登记；由服务单独读写，备份时随服务数据目录一起备份 | 证据 |
| `system/` | 全部账号共用：账号资料、登录会话（`account/sessions.db`）、审计、各人的凭据（`user-secrets/`）、已删除账号的删除时间（`auth/deleted_accounts.json`） | 账号与权限 |
| `system/reading/positions.sqlite3` | 每个账号在每本书读到哪页 | 证据 |
| `system/search_usage.json` | 网页搜索的用量 | 网页搜索 |
| `system/modules.json` | 功能包开关 | 后端 |

- 学生自建的工作区可以在别的目录，它的数据在该目录的 `.deeptutor/data/`，备份时别漏掉。
- 讲解没有数据库。它的运行日志在部署时挂到 `data/tm-logs/`，可能含学生说的话，要定期删旧的。
- Casdoor 和 GoModel 的数据在各自的目录，不在 `data/` 里。
- 建索引的进度另有记录，见 [rag](../deeptutor/services/rag/README.md)。

**还没做到：**

- 附件归证据：账号根目录下的 `evidence/account-<账号>/attachments.sqlite` 登记库、主人、对话、工作区和资料编号，原文件在同目录的 `originals/<资料编号>/<文件名>`。未发送的原文件和 `<编号>.json` 仍按账号放在 `uploads/` 暂存，24 小时清理，不在服务建库。发送只改后端归属，保存到“我的资料”时 rename 到目标 `raw/`，编号不变；有服务段落时移动服务标签。小型 `move_intents` 表只恢复中断的跨服务移动，启动和访问登记前重放；删除失败交对话通知重试。见 [证据](rules/evidence.md#学生的文件)。
- 长附件解析完成后，经加书接口把段落写入登记的对话附件库标签，关闭向量。后端的解析记录只存段落数量，关键词召回和精排在服务里完成；异语言候选也从服务读。对话满 30 天未活动时，按资料编号删除服务段落并清理后端解析文字，保留标签与原文件；再次解析时写回同一标签。

### 备份和升级

- **备份前先停掉后端、讲解和资料库检索服务。** SQLite 有还没合并的日志文件，索引也可能正在写入，只复制文件会丢最近的数据。
- **有的版本启动时会改数据库结构，旧程序读不了改过的库。** 升级前备份整个 `data/`；回退到旧版本时，要恢复升级前的备份。
- Casdoor 有自己的在线备份脚本。命令见 [deployment.md](deployment.md)。

### 断线和重连

- **浏览器断开不等于这一轮失败，也不能因此再跑一次。** 这一轮在后端接着跑。
- **每个事件有序号。** 浏览器重连时说明收到了第几个，后端从库里和内存里补上后面的。界面按序号判断先后，不按到达顺序。事件类型在 `deeptutor/core/stream.py`。
- **同一个 `client_submission_id` 再发一次，得到的是已有的那一轮。** 不会重复提问。
- 事件编号后先推给在线的浏览器，再成批写库：最多等约 0.25 秒或攒满 25 个。`done` 一定先写库再推出。进程正常停止时，写完的回答照样保存；意外退出时，最后一小段还没写库的事件会丢。
- 改流式输出时要试这几种情况：重复提交、输出到一半重连、结束后回放、取消、进程中途退出。

### 多个后端进程

默认一个后端进程。`system.json` 的 `backend_workers` 大于 1 时，必须在 `integrations.json` 的 `turn_coordination` 配 Redis，否则拒绝启动。Redis 只管协调和通知，不存对话。

### 出错

| 哪里出错 | 怎么处理 |
|---|---|
| 讲解出错 | 先发 `error`，最后仍有 `done`。学生只看到固定的几句话：讲解写的提示在 `tutor/plugin/tm/services/turn_outcome.py`，后端只原样显示 `LESSON_NOTICE_CODES` 里的几种，其余换成自己的句子（`deeptutor/services/public_errors.py`） |
| 证据没查成 | 返回“没查成”（`unavailable`），和“没找到好的”（`weak`）分开。讲解不能把没查成说成书里没有，没查成时也不联网 |
| 解析学生的文件 | 在用完就退出的子进程里做，崩溃或内存不够不影响后端，也不在后端进程里重试 |
| 删对话时某个模块没清理成功 | 先记下“已删除”的通知，再送给学务、证据、附件原文件和任务板（`deeptutor/services/session/deletion_lifecycle.py`），失败就重发，还定期核对 |
| 删除、重新生成或编辑一轮 | 先改对话记录，再等学务作废这一轮，然后才开始讲新的 |

### 权限

- **认不出是谁、Casdoor 出错或超时，一律拒绝。** 不缓存判断结果，不退回成管理员。
- **暂时没有结论时说“暂时查不到”，不当成没有。** 列表接口回 503 和 `Retry-After`；WebSocket 先接受再以 1013 关闭，浏览器自己重连。
- 登录凭证里只有账号 ID，没有角色。角色和权限只在 Casdoor 里。
- 自己的对话、笔记和资料库靠存储隔离：每个账号一个目录，不往 Casdoor 写规则。
- 详细规则见 [access](../deeptutor/access/README.md) 和 [对话、账号、权限和计费](rules/conversation-account.md)。

## 6. 为什么这样做

只列对改代码影响最大的几条。每条的完整理由在对应的规则文件里。

### 讲解是单独的程序

- **问题：** 讲解是最用心的部分，要有一道硬边界，不让后端的代码和数据结构流进来。
- **选了：** 讲解单独一个程序、一个容器，只经 `contracts/` 的接口和后端来往，两边代码不能互相导入。见 [repositories.md](rules/repositories.md)。
- **放弃：** 并进后端的程序。讲解会失去唯一的硬边界。
- **代价：** 讲解要的每样东西都要有接口；改接口要导出 schema、换版本、两边一起改测试，见 [怎么改接口](../contracts/CONTRACTS.md#怎么改接口)。

### 三个程序、两个镜像，后端核对检索服务接口版本

- **问题：** 讲解要和后端保持完全同一版接口，同时资料库检索服务依赖 CPython 3.14 和 FAISS，把 FAISS 塞进主镜像会让后端镜像臃肿，而且每次发布后端都会重建检索容器、重新载入内存里的索引。
- **选了：** `app`（界面和后端）与 `tm-service`（讲解）共用一个镜像，同时发布、同时回退；接口换版本时删掉旧的，不留过渡。`library-search`（资料库检索服务）使用单独的镜像和生命周期，发布后端而服务镜像未变时不重建该容器；后端启动时调用 `/internal/lib/status` 核对全部接口版本，每次调用也校验该操作请求和响应里的精确版本，对不上就报错。
- **放弃：** 三个程序都塞进一个镜像（每次发后端都要重新载入 FAISS 索引，运行时也被绑在同一个 Python 版本上）；或者后端和讲解拆成两个镜像（接口一变本来就要一起换）。
- **代价：** 部署多维护一个镜像、一个数据目录和一套版本核对逻辑。升级 `app`/`tm-service` 时先停后端，免得旧的后端调用新的讲解；备份时要连同 `library-search` 一起停。

### 学生的记录只由学务写，学务只给讲解事实

- **问题：** 各模块都能改学生的记录，就说不清记录从哪来；学务要是替讲解决定讲法，讲解就得迁就它。
- **选了：** 讲解只报告这一轮讲了什么，学务决定怎么记；学务交给讲解的只有事实，不说该怎么讲。见 [academic.md](rules/academic.md)、[explanation.md](rules/explanation.md)。
- **放弃：** 由学务先概括成一份“学生画像”给讲解。那会把学生压成几个固定栏目，也没有多出信息。
- **代价：** 讲解每多要一样学生情况，学务都要加接口。讲解判断“学生讲通了一个要点”的那一句，还没有交到学务。

### 数据谁的放谁那里，删除靠通知

- **问题：** 两个模块直接读写对方的库，改一张表就牵连另一边。
- **选了：** 消息归对话记录，学习记录归学务，资料归证据，包括对话里发的文件，各存各的。删对话、作废一轮，由对话记录发通知，各模块自己清理。见 [conversation-account.md](rules/conversation-account.md)。
- **放弃：** 全部存进对话的库；两个库在一个事务里同时提交，试过，太复杂。
- **代价：** 要看一次对话的全部数据，得分别去查；通知要能重发和核对；新的一轮要等学务作废完旧的才能开始。

### 权限交给 Casdoor，查不到就拒绝

- **问题：** DeepTutor 原有的权限检查散在很多处，长期难维护。
- **选了：** 登录、分组、权限都放在 Casdoor，Gradus 不另存权限规则；业务代码只问 `deeptutor/access/` 一个入口。
- **放弃：** 继续用 DeepTutor 原有的权限代码；自己搭目录服务（LDAP）管分组。
- **代价：** Casdoor 不可用时，要查权限的操作一律拒绝；部署多一个服务、两套应用凭据；它的几个坑要在代码里绕开，见 [access](../deeptutor/access/README.md)。

### 用哪种模式由学生选，后端不猜

- **问题：** 按内容自动判断该用哪种模式，会猜错，而且这套判断不知道归谁管。
- **选了：** 学生在输入框选学习模式或普通模式，后端照着转交。学习模式里不归讲解的请求，由讲解判断后转给学务。见 [shared-services.md](rules/shared-services.md)。
- **放弃：** 自动判断用哪种模式。
- **代价：** 学习模式里的每一轮都要先经讲解。转交学务的开关默认关，关着时规划器转出的那一轮以“讲解服务不可用”结束。

### 讲解的步骤由代码定，判断交给模型

- **问题：** 让一个模型自己决定调什么，它会少用工具，也不知道材料够不够。
- **选了：** 每一轮都先规划、再写作、检查、发出，模型跳不过去。规划时可以多次找材料；写作器只照计划写。见 [explanation.md](rules/explanation.md)。
- **放弃：** 先把问题归成几类再按类讲，归错一次后面全错；一个模型自己决定调用什么。
- **代价：** 写出回答的一轮至少调用两次模型：规划一次，写作一次。

### 界面的通信代码和页面分开

- **问题：** 界面要重新设计，现在的 React 界面大多留不下来。
- **选了：** 和后端通信、流式回答、公式处理写成普通的 TypeScript，放在 `web/core/`，新旧界面共用。新界面用 Vue，只出静态页面。旧界面只修错误。见 [ui.md](rules/ui.md)。
- **放弃：** 继续用 React；用 Nuxt 这类在服务器上运行的框架；先把旧界面搬成静态页面。
- **代价：** 新界面还没开始写，过渡期间两套并存，Next 还要继续跑。

## 术语表

只收不解释就容易误会的词。各模块的完整词表见 [规则目录](rules/README.md#词的意思在哪查)。

| 词 | 意思 | 别和它混 |
|---|---|---|
| 模块 | 本页按职责分的一块代码，规则里写作“一块” | 学务里不用“模块”指课程的一部分 |
| 资料 | 学生的文件和课本的总称 | 下面两行按它存在哪来分，不看它从哪里来 |
| 附件 | 随一句话发出的资料，只在这个对话里用。原文件归证据的对话附件库，消息只存引用 | **书**：存进书架的资料。超过 150 页的 PDF 或超过 80 MB 的文件，发出时会自动从对话附件库移进“我的资料”，所以算书，删对话时不跟着删 |
| 我的资料、共享库 | 都是资料库。前者归学生本人；后者给别人开了读权限，课本放在这里 | **课本**：用途是教材、手册的书 |
| 出处 | 回答里标的来源：哪本书的哪一页，或哪个网页。学生能点开看原文 | **摘引**：学生从对话或书里选中、引用到问题里的一段，是学生给的内容。**引用编号**：正文里的 `[n]`，由讲解编号，说明对应哪个出处 |
| 课程 | 学生课程列表里的一门，有大纲，归学务。不删除，只归档 | **科目**：笔记的分类，笔记功能还没做。**学科**：课本的属性，归证据，用来找材料 |
| 学习记录 | 学务按知识点记的条目：讲过一轮，或答过一道题 | **对话记录**：消息原文，归对话记录。对话摘要里关于学生的话不算学习记录 |
| 要点 | 讲解的规划器这一轮打算讲什么，跟着回答存下，只给后面几轮的规划器看，不给学生 | **摘要**：较早对话的压缩，讲解读来当背景 |
| 讲完、学会 | 讲完没有由讲解判断；会不会由掌握度表示 | 讲过不等于会了。讲解读 v4 快照的条件和档位；总开关关闭或条件不可用时为未测评。旧答题判分及分数更新入口已删除；历史分数投影、导航和课程页仍用的复习读取与恢复保留，不交给讲解 |
| 学习进度 | 学生在一门课程里学到哪了，从学习记录推出，不单独存 | **讲解进度**：这次对话讲到哪一步，归讲解 |
| 工作区 | 账号的数据目录。每个账号有一个默认的，也可以自建 | 规则里还有每个对话一份、给模型读写文件的工作区，**还没做到** |
| 能力 | 负责完整一轮的代码，如 `chat`、`tm_mastery` | **工具**：模型在一轮里选用的一个操作 |
| 学习模式、普通模式 | 学生选的模式。学习模式每一轮先到讲解；普通模式交给 `chat` 能力 | 讨论模式还没开工 |
| 转交 | 讲解判断这一轮不归自己，交给学务在同一轮里回答。下一轮仍先到讲解 | 开关默认关 |
| 授权 | 后端每轮签发、讲解原样带回的凭据，限定这一轮能看谁的数据 | **权限**：Casdoor 判定的谁能对什么做什么 |
| 关于我 | 学生自己写的称呼和一段话，归账号。讲解当参考资料读，不当命令，也不能证明学生会了 | **人设**：AI 说话的语气，是对话的设置 |
| 配图 | 原书里的图，由证据找来 | **可视化**：另外画的图，还没接入 |
