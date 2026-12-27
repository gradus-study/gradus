# 死代码治理与模块清理清单

本文件记录对 `gradus` 仓库全量生产代码、转发垫片、脚本与已挂载上游子系统的静态可达性与边界审计结果，供团队在单测治理之后集中开展死代码消除与模块精简。

- 单元测试治理清单：[tests/REMEDIATION.md](../tests/REMEDIATION.md)
- 上下文归属与单 PR 边界：[contexts.yml](../contexts.yml)、[怎么协作、怎么做决定](rules/working-together.md)
- 领域与系统规则：[产品与分工](rules/product.md)、[通用服务](rules/shared-services.md)、[学务](rules/academic.md)、[证据](rules/evidence.md)、[对话、账号与计费](rules/conversation-account.md)、[用户界面](rules/ui.md)、[代码、注释和文档怎么写](rules/code-and-docs.md)

## 使用说明

- **按上下文分块推进**：每个清理 PR 只改一个上下文（遵守 `scripts/checks/context_scope.py`）；清理完一项后在同一 PR 中将对应 `状态` 改为 `已完成`（或删掉已清理条目），并同步删除伴随死测试、文档链接与 `pyproject.toml` 中的失效 `ignore_imports` 条目。
- **区分“静态死代码”与“待退场上游子系统”**：表 1–3 为静态扫描确认不可达或纯转发垫片，可直接按表删除或内联；表 4 为未接入 CI/构建的迁移与离线脚本，须先确认历史迁移或阶段评估已结束；表 5 为仍挂在路由或模块清单中的上游 DeepTutor 子系统，涉及产品边界或存量数据清理（见[怎么协作、怎么做决定](rules/working-together.md)），动手前须经对应上下文维护者或项目负责人确认。
- **动态加载排除保护**：附录 E 列出经核实通过子进程、`importlib`、包 `__init__.py` 懒导出或 `web/probe/` 引用的模块，清理时切勿误删。

## 全仓死代码基线概览

| 范围 | 生产代码规模（不含 `__init__.py` / 生成物） | 静态不可达模块 | 历史转发垫片（Shims） | 待退场或待决策规模 |
|---|---:|---|---|---|
| 后端 `deeptutor/` | 965 文件 / 318,301 LOC | **29 文件 / 4,878 LOC**（含 1 零引用 shim） | **10 文件 / 131 LOC**（仍在使用） | 约 **162 文件 / 42,647 LOC**（8 个上游子系统，见表 5） |
| 讲解服务 `tutor/` | 84 文件 / 26,200 LOC | **1 文件 / 365 LOC**（`typesetter.py`） | 0 | 仅 `typesetter.py` 可直接评估清理，其余核心链路均有单测或契约入口 |
| 前端 `web/` | 1,131 文件 / 230,204 LOC（含 `web/probe/`，不含 `public/` 与配置） | **52 文件 / 3,494 LOC**（28 实体死模块 3,447 LOC + 24 零生产引用垫片 47 LOC） | **59 文件 / 177 LOC**（非路由转发 shim，仍在使用） | 约 **57 文件 / 11,130 LOC**（跨子系统旧页面与组件，见表 5） |
| 工具脚本 `scripts/`、`tutor/scripts/`、`web/scripts/` | 90 文件 / 18,074 LOC | — | — | **11 迁移脚本（3,829L）+ 30+ 离线探针/批处理** 未接入 CI 或构建 |
| 引擎包 `packages/chat-engine/src/` | 23 文件 / 3,281 LOC | **0 文件** | 0 | 全部可由 `index.ts` 与 `transport/stdio.ts` 入口可达 |

---

## 表 1：后端与讲解服务静态不可达模块（可直接清理或确认后移除，共 30 文件 / 5,243 LOC）

此类模块从应用入口、模块清单、契约导出与动态加载点均不可达；清理时应同步删除或更新对应的孤立单测。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 判定依据 | 现状与引用情况 | 清理验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|---|---|
| `PY-01` | 共享服务 / 核心与 LLM | `deeptutor/core/source_context.py`（11L）、`deeptutor/services/llm/provider_registry.py`（3L）、`deeptutor/services/rag/pipelines/base.py`（41L） | 上游 | 静态 0 生产引用且 AST 0 测试引用 | 全仓无任何代码、脚本或测试导入；其中 `provider_registry.py` 为空壳兼容转发，`base.py` 为未继承的旧抽象基类 | 直接删除 3 个文件，运行后端单测与 `import-linter` 通过 | P0 | 待清理 |
| `PY-02` | 共享服务 / LLM | `deeptutor/services/llm/registry.py`（71L）、`deeptutor/services/llm/telemetry.py`（46L） | 上游 | 生产 0 引用，仅各有 1 个孤立单测 | `deeptutor/services/llm/__init__.py` 未导出、全仓生产代码 0 调用，仅被 `tests/services/llm/test_registry.py` 与 `test_telemetry.py` 导入 | 删除 2 个模块及对应 2 个孤立测试，确认 `tests/services/llm/` 通过 | P0 | 待清理 |
| `PY-03` | 共享服务 / LLM | `deeptutor/services/llm/image_caption_batch.py`（135L）、`deeptutor/services/llm/image_caption_cache.py`（198L） | 上游 | 孤立死岛（仅内部互引 + 3 测试） | 两文件仅互相导入，全仓生产代码 0 调用；被 `test_image_caption_batch.py`、`test_image_caption_cache.py` 及 `test_image_description_vision_gate.py` 导入 | 核查 `test_image_description_vision_gate.py` 后删除 2 个模块与对应死测试，相关测试通过 | P0 | 待清理 |
| `PY-04` | 共享服务 / 代理与工具 | `deeptutor/agents/_shared/json_output.py`（76L）、`deeptutor/services/singleflight_cache.py`（85L）、`deeptutor/services/model_selection/task_agent.py`（52L）、`deeptutor/utils/network/circuit_breaker.py`（88L） | 上游 | 生产 0 引用，仅各 1 个孤立单测 | 4 个独立上游辅助模块已不再被任何生产路径调用 | 逐个删除模块及对应单测（`test_shared_json_output.py`、`test_singleflight_cache.py`、`test_task_agent.py`、`test_circuit_breaker.py`），回归测试通过 | P0 | 待清理 |
| `PY-05` | 共享服务 / 工具 | `deeptutor/tools/tex_chunker.py`（341L）、`deeptutor/tools/tex_downloader.py`（256L） | 上游 | 仅挂在 `deeptutor/tools/__init__.py` 懒导出，全仓生产 0 调用 | `TexChunker`、`TexDownloader`、`read_tex_file` 在生产代码与脚本中均 0 引用，仅被 `tests/tools/test_tex_tools.py` 导入 | 删除两文件、移除 `deeptutor/tools/__init__.py` 中的懒导出项并清理 `test_tex_tools.py` | P0 | 待清理 |
| `PY-06` | 账号与会话 | `deeptutor/services/session/attachment_parsing.py`（201L）、`deeptutor/services/session/conversation_cleanup.py`（52L） | 上游 / 新增 | 生产 0 引用（`conversation_cleanup.py` 头部已标注 legacy） | 附件解析与会话清理已改走事件驱动与新链路；`attachments.py` 与 `executor.py` 仅保留字符串标签 `source="attachment_parsing"`，未导入该模块 | 确认 `test_attachment_parsing.py`、`test_chat_attachment_isolation.py` 与 `test_conversation_cleanup.py` 无需保留旧兼容行为后删除两模块及死测试 | P0 | 待清理 |
| `PY-07` | 证据 / 资料目录 | `deeptutor/services/kb_catalog/page_count_backfill.py`（521L） | 新增 | 一次性历史回填模块，生产与脚本均 0 引用 | 头部注释已写明为一次性 `bib.page_count` / `has_text_layer` 回填工具，仅剩 `test_doc_meta_invariants.py`、`test_page_count_backfill.py` 及 `doc_meta_page_count.py` 注释提及 | 确认线上历史库回填已完成，删除模块、更新注释并清理 `test_page_count_backfill.py`（按需迁出通用不变量用例） | P1 | 待清理 |
| `PY-08` | 证据 / `library_search` 检索 | `deeptutor/services/rag/pipelines/library_search/citation.py`（225L）、`gate.py`（158L）、`window_rescore.py`（227L）、`type_index.py`（225L） | 新增 | 实验或旧阶段遗留，运行时 0 导入 | 前 3 文件全仓生产与脚本 0 导入；`type_index.py` 虽在 `config.py` 残留 `DEEPTUTOR_LIBRARY_SEARCH_TYPE_INDEX` 常量，但仅被 `scripts/build_type_index.py` 使用，运行时从未加载 | 确认 `library_search` 不再启用这 4 个实验环节后删除模块、`scripts/build_type_index.py`、`config.py` 残留常量及对应单测 | P1 | 待清理 |
| `PY-09` | 证据 / RAG 评估套件 | `deeptutor/services/rag/eval/` 下 6 个模块（`dataset.py` 244L、`diff.py` 312L、`matching.py` 219L、`metrics.py` 213L、`report.py` 111L、`runner.py` 309L，共 1,408L） | 上游 | 生产 0 引用，孤立评估子包 | 仅包内互相导入及 `eval/__init__.py` 导出，对应 `tests/services/rag/eval/` 下 7 个测试文件；`scripts/measure_dense_retrieval.py` 自建局部 `load_dataset` 也未导入该包 | 若不再使用上游 RAG 评估框架，整体移除 `deeptutor/services/rag/eval/` 及 `tests/services/rag/eval/`；若保留离线基准则迁出 `deeptutor/` 到 `scripts/` | P1 | 待清理 |
| `PY-10` | 学务 / 账号与会话 / 共享服务 | `deeptutor/learning/course_upgrade.py`（117L）、`deeptutor/services/session/legacy_academic_tables.py`（108L）、`deeptutor/utils/math_delimiters.py`（233L） | 新增 | 生产 0 引用，仅被一次性迁移脚本导入 | 分别只被 `scripts/course_upgrade.py`、`scripts/migrate/academic_tables.py`、`scripts/migrate/double_backslash.py` 导入 | 确认线上对应数据迁移全部完成后，随表 4 中的迁移脚本一并移除并删对应单测 | P2 | 待清理 |
| `PY-11` | 讲解 | `tutor/plugin/tm/services/typesetter.py`（365L） | 新增 | 讲解运行时与脚本均 0 导入 | 仅被 `tutor/tests/unit/test_typesetter.py` 与 `test_presentation.py`（L193）导入，未接入 `dialogue_turn`、`presentation` 或 `PluginModules.load` | 确认讲解写作管线已由 `presentation.py` 替代该排版器后，删除 `typesetter.py`、`test_typesetter.py` 及 `test_presentation.py` 中对应引用，跑通 `tutor/` 全量单测 | P1 | 待清理 |

---

## 表 2：前端静态不可达模块（`web/`，不含垫片与 `web/core/`、`web/probe/`，共 28 文件 / 3,447 LOC）

此类模块从 Next.js `app/` 路由、`proxy.ts`、`web/probe/src/main.ts` 及构建脚本均不可达；零生产引用的纯转发垫片另见表 3 `SHIM-01`。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 判定依据 | 现状与引用情况 | 清理验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|---|---|
| `WEB-01` | 用户界面 / 设置组件 | `web/components/settings/` 下 8 文件（1,275L）：`AddProviderPanel.tsx`（227L）、`DimensionField.tsx`（176L）、`ModelCapabilityFields.tsx`（139L）、`ModelCards.tsx`（474L）、`ProviderServices.tsx`（136L）、`codex-profile.ts`（48L）、`profile-naming.ts`（25L）、`search-providers.ts`（50L） | 上游 | 静态不可达（0 生产引用） | 旧版设置面板遗留组件与工具，其中 4 个文件 0 测试、4 个文件仅被旧测试引用 | 删除 8 文件及仅测它们的旧单测，执行 `npm run check:fast` 通过 | P0 | 待清理 |
| `WEB-02` | 用户界面 / 空间与话题向导 | `web/components/space/learning/CoverageNotice.tsx`（91L）、`TopicCourseStep.tsx`（153L）、`TopicWizardSteps.tsx`（499L）、`web/hooks/useTopicSourceLibrary.ts`（355L） | 上游 3 / 新增 1 | 孤立死岛（`useTopicSourceLibrary` 仅被死的 `TopicWizardSteps` 导入） | 旧版话题创建向导已被新课程流替代，页面入口不再挂载 | 删除 4 文件及对应孤立测试，`npm run check:fast` 通过 | P0 | 待清理 |
| `WEB-03` | 用户界面 / 工作区组件与 Hook | `web/components/workspaces/WorkspacePill.tsx`（295L）、`web/hooks/useWorkspaceBinding.ts`（57L）、`web/hooks/useWorkspaceChatActions.ts`（138L） | 上游 | 静态不可达（0 生产引用，各仅 1 测试） | 选文件夹工作区 UI 残余组件与 Hook，页面已摘除（契合[通用服务](rules/shared-services.md)） | 删除 3 文件及对应单测，`npm run check:fast` 通过 | P0 | 待清理 |
| `WEB-04` | 用户界面 / 聊天、研究与笔记残余 | `web/components/chat/home/ChatViewerBridges.tsx`（34L）、`web/features/chat/components/turn/ProtocolMismatchNotice.tsx`（39L）、`web/hooks/useResearchOutlineContinuation.ts`（51L）、`web/features/notes/model/learning-blocks.ts`（23L）、`web/features/notes/model/page-tree.ts`（15L） | 上游 4 / 新增 1 | 静态不可达（0 生产引用或死岛） | `ProtocolMismatchNotice` 仅被零引用桶 `turn/index.ts` 导出，`learning-blocks.ts` 仅被死的 `concept-graph.ts` 导入 | 删除 5 文件并联动清理 `turn/index.ts` 与 `concept-graph.ts`，`npm run check:fast` 通过 | P0 | 待清理 |
| `WEB-05` | 用户界面 / 死工具库与 API | `web/lib/concept-graph.ts`（69L）、`epub-page-turn.ts`（70L）、`favorite-content.ts`（112L）、`route-params.ts`（8L）、`transcript-follow.ts`（34L）、`video-player-controller.ts`（38L）、`visualizers-api.ts`（78L）、`web/shared/api/runtime.ts`（13L） | 上游 | 静态不可达（0 生产引用；2 文件 0 测试，6 文件仅 1 测试） | 含已砍功能（收藏、视频播放、概念图、旧可视化接口）及未接线的工具模块 | 删除 8 文件及对应死单测，`npm run check:fast` 通过 | P0 | 待清理 |

---

## 表 3：历史转发垫片清理（Shims）

遵循[代码、注释和文档怎么写](rules/code-and-docs.md)中“不保留只做转发的模块”原则，优先清空零生产引用垫片，再按需收敛仍在使用的中间转发层。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 判定依据 | 现状与引用情况 | 清理验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|---|---|
| `SHIM-01` | 用户界面 | 22 个零生产引用的前端纯转发垫片（45L，完整清单见附录 B.2，覆盖 `web/features/chat/`、`web/features/knowledge/components/engines/`、`web/i18n/index.ts`、`web/lib/`、`web/shared/storage/`） | 上游 / 新增 | 生产 0 引用，仅残留给旧测试或完全无引用 | `web/core/` 抽离后遗留的旧路径转发文件，生产代码已全量切至新路径 | 将仍引用这些 shim 的测试改为直接导入 `web/core/...` 目标路径，随后删除全部 24 个垫片，`npm run check:fast` 通过 | P1 | 待清理 |
| `SHIM-02` | 用户界面 | 59 个仍在使用的非路由前端转发垫片（177L，完整清单见附录 C.1，如 `web/lib/api.ts`、`web/features/chat/model/protocol.ts`、`web/lib/presentation/*.ts`、`web/lib/reader/*.ts` 等） | 上游 / 新增 | 仅做 1–18 行 `export ... from` 转发，增加模块数与跳转噪音 | 生产代码与测试仍经旧路径导入目标模块（与 `web/app/(workspace)/calendar/page.tsx`、`kanban/page.tsx` 两个 Next.js 路由入口区分） | 按子目录分批将调用方与测试改写为直连目标模块并删除垫片（若旧 React 界面计划随 Vue 重写整体下线，可优先清理高频核心路径） | P2 | 待清理 |
| `SHIM-03` | 跨上下文（后端） | 10 个后端纯转发垫片（131L，完整清单见附录 C.2，重点：`deeptutor/tools/mastery_tool.py` 40L、`deeptutor/api/routers/notes.py` 3L、`deeptutor/app/{contracts,engine}.py`、`deeptutor/learning/{course_schema,learning_data_schema}.py`、`deeptutor/response_languages.py`、`deeptutor/services/rag/file_routing.py`、`deeptutor/services/rag/pipelines/library_search/{jev_client,tree_fallback}.py`） | 上游 / 新增 | 仅做转发无业务逻辑 | 重构后保留的薄转发层，多数仅剩 1–4 处生产导入；`mastery_tool.py` 仅剩模块清单与 4 个测试引用 | 逐个评估：非对外稳定公开入口的转发文件改写调用方后删除，同步更新 `deeptutor/modules/manifests/` 与 `router_index.jsonl` | P2 | 待清理 |

---

## 表 4：一次性迁移、离线评估与未纳入 CI / 构建的脚本

此类文件均位于脚本目录且未纳入 CI 门禁或打包流程（完整清单见附录 D），需区分“仍需保留的运维工具”与“已完成的一次性脚本”。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 判定依据 | 现状与引用情况 | 清理验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|---|---|
| `SCR-01` | 跨上下文 / 运维脚本 | 上游遗留与未引用辅助脚本：`scripts/start_backend.bat`（24L）、`scripts/start_frontend.bat`（12L）、`scripts/_cli_kit.py`（31L） | 上游 | 0 CI、0 文档、0 生产脚本引用 | DeepTutor 早期 Windows 批处理与 CLI 辅助壳，现行启动已转用其他方式 | 确认团队无人依赖 `.bat` 后删除 3 文件及 `test_cli_kit` 相关单测 | P1 | 待清理 |
| `SCR-02` | 证据 / 学务 / 账号与会话 | 一次性历史数据迁移脚本（11 文件，3,829L）：`scripts/migrate/` 下 9 文件、`scripts/course_upgrade.py`（90L）、`scripts/migrate_legacy_material_adders.py`（173L） | 新增 | 一次性迁移脚本，0 CI/构建引用 | 线上数据结构升级时编写；部分脚本还拉着生产包内的死模块（见 `PY-10`） | 核对生产环境所有存量数据已完成迁移后，按迁移项逐批归档或删除脚本及 `PY-10` 对应模块（涉及存量数据须由负责人确认） | P2 | 待确认 |
| `SCR-03` | 证据 / 运维工具 | 离线基准、探针与书目批处理脚本：`scripts/catalog_outline_eval.py`（500L）、`scripts/measure_kb_vs_tree.py`（858L）、`scripts/measure_dense_retrieval.py`（904L）、`scripts/measure_figure_index_peak.py`（181L）、`scripts/visual_asset_counts_probe.py`（210L）、`scripts/audit/bib_sources_count.py`（113L）、`scripts/add_book_labels.py`、`scripts/set_book_primary_labels.py`、`scripts/book_meta_*.py`（5 文件）、`scripts/rescan/`（7 文件）等 | 新增 | 非 CI、非构建脚本，多为阶段性实验或数据灌库工具 | 少数在局部 README 中有记录（如 `measure_dense_retrieval.py`、`measure_figure_index_peak.py`、`ocr_incremental_*.py`），其余无文档也无 CI 引用 | 区分“持续运维工具”（保留并补入 [docs/development.md](development.md) 或脚本 README）与“一次性实验探针”（直接删除并清理对应脚本测试） | P2 | 待确认 |
| `SCR-04` | 用户界面 / 讲解 | 离线分析小脚本：`web/scripts/bench-presentation.mjs`（50L）、`web/scripts/contrast_report.mjs`（92L）、`tutor/scripts/survey/quote_check.py`（194L） | 新增 | 未接入 `package.json` 或 CI | 阶段性性能、对比度或引用调研脚本 | 确认不再复用则移除，若保留为开发工具则在对应目录 README 登记 | P2 | 待清理 |

---

## 表 5：已挂载但与规则冲突或待退场的上游 DeepTutor 子系统（须先决策再分批下线）

此类模块仍通过 `deeptutor/modules/manifests/`、API 路由或前端 `web/app/` 页面挂载（因而静态可达），但在现行规则或治理清单中已明确不再保留或近期不做。动手前必须按[怎么协作、怎么做决定](rules/working-together.md)取得维护者与负责人共识，且每次只在一个上下文内推进。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围（估算生产体量） | 来源 | 规则 / 清单依据 | 现状与解耦难点 | 清理验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|---|---|
| `RET-01` | 共享服务 / 用户界面 | 外部与子 Agent 系统（`subagent`）：`deeptutor/services/subagent/`（23 文件）、`deeptutor/capabilities/subagent/`（3 文件）、`deeptutor/api/routers/subagents.py`（共 27 后端文件 / 5,975L）+ `web/components/agents/`、`web/app/(utility)/agents/`（5 前端文件 / 657L） | 上游 / 修改 | [tests/REMEDIATION.md](../tests/REMEDIATION.md) `ADD-07` 已明确“subagent 会随外部 agent 功能一起移除，不补测试” | 后端服务与能力、`/api/subagents` 路由、前端设置页与 @ agent、侧边对话换回答者已删；轮次协议删去 `answer_by` 与 `subagent_consult_budget`，升到 9.0，旧会话里存的这两个字段读时忽略。`/agents` 页现在只放导入的 Claude Code / Codex 对话，保留。剩 subagent 类型的资料库待删 | 从模块清单与路由摘除，删除前后端代码与相关单测，重新生成 `router_index.jsonl` 与前端契约 | P1 | 部分完成 |
| `RET-02` | 共享服务 / 用户界面 | 选文件夹工作区与长期文件库：`deeptutor/services/workspace/`（19 文件）、`deeptutor/api/routers/workspace.py`、`file_library.py`、`deeptutor/tools/workspace.py`（共 22 后端文件 / 5,897L）+ `web/components/workspaces/` 等（8 前端文件 / 973L） | 上游 / 修改 | [通用服务](rules/shared-services.md)与[对话、账号与计费](rules/conversation-account.md)明确不保留 DeepTutor 原有的选文件夹工作区和长期文件库 | 仍挂载 `/api/settings/workspace`、`/api/file-library` 等路由；注意其中“每对话隔离工作区”与“附件存储”属现行功能，须拆分剥离 | 待对话级隔离工作区替代完成后，剥离并删除选文件夹工作区与长期文件库代码 | P1 | 待决策 |
| `RET-03` | 证据 | 非核心 RAG 引擎与外部笔记集成：`deeptutor/services/rag/pipelines/{lightrag,lightrag_server,graphrag,weknora,kiwix,ima}/`、`deeptutor/capabilities/{ima,marginnote4,obsidian}/`、`deeptutor/api/routers/marginnote4.py`（共 57 后端文件 / 13,170L） | 上游 / 修改 | [tests/REMEDIATION.md](../tests/REMEDIATION.md) `CI-03` 提示评估 LightRAG 整体下线；Gradus 默认且核心检索链路为 `library_search` + `fulltext_index` | 6 套外围 RAG 后端与 3 套外部笔记能力体量庞大，其中 LightRAG 在 CI 长期跳过 | 由证据上下文维护者逐项拍板保留列表；确认下线的引擎连同 `pyproject.toml` optional-deps、清单及前端引擎表单一并移除 | P1 | 待决策 |
| `RET-04` | 学务 / 证据 / 用户界面 | 练习与题库：`deeptutor/services/practice/`、`deeptutor/learning/qbank/`、`deeptutor/api/routers/{practice,question_bank,question_notebook,quiz_judge}.py`、`deeptutor/tools/question_bank.py`（15 后端文件 / 6,031L）+ `web/components/learning/practice/`、`/learning/practice`、`/space/questions`、`/admin/question-sources`（10 前端文件 / 2,320L） | 上游 / 新增 | [学务](rules/academic.md)声明“练习近期不做”；[证据](rules/evidence.md)声明“题库近期不做”；[通用服务](rules/shared-services.md)明确不做 AI 自己出题 | 仍保留完整 `questions` 模块与多个页面/路由；`tm_service` 与学务中有部分引用需检查解耦 | 确认是“冻结保留接口”还是“彻底摘除待后续重写”，决定摘除则按模块边界逐步下线 | P2 | 待决策 |
| `RET-05` | 学务 / 用户界面 | 日历、定时任务与任务看板：`deeptutor/services/calendar/`、`deeptutor/services/cron/`、`deeptutor/services/task_board.py`、`deeptutor/api/routers/{calendar,task_board}.py`、`deeptutor/tools/cron_tool.py`（13 后端文件 / 3,715L）+ `web/features/{calendar,tasks}/`、`/calendar`、`/kanban`（25 前端文件 / 5,982L） | 上游 / 修改 | [学务](rules/academic.md)明确“不单独做学习计划和复习安排”；[通用服务](rules/shared-services.md)将定时归入通用工具而非学务日历 | 作为可选模块 `calendar` 与看板挂载，与 Gradus 聚焦讲解的主线偏离 | 确认是否整体下线 `calendar` 与 `kanban` 页面及服务（定时能力若保留则仅留工具层） | P2 | 待决策 |
| `RET-06` | 共享服务 | 旧版内置可视化与创作物：`deeptutor/visualizers/`、`deeptutor/services/creations/`、`deeptutor/capabilities/creator/`、`deeptutor/api/routers/{visualizers,creations}.py`（12 后端文件 / 2,300L） | 上游 / 修改 | [架构](architecture.md)说明可视化已独立到 `gradus-viz` 仓库（尚未接入），[通用服务](rules/shared-services.md)明确不做图片或视频生成 | 旧 DeepTutor 内置 `visualizers` 与 `creations` 仍挂载在 `core.json` / `server.json` | 核对是否有现存页面依赖旧版 `visualizers` 或 `creations`，无依赖则清理旧实现，为 `gradus-viz` 回执接口留出清晰边界 | P2 | 待决策 |
| `RET-07` | 账号与会话 / 用户界面 | 笔记富编辑与子页面遗留（`co-writer`）：`deeptutor/multi_user/notes/`、`deeptutor/api/routers/notes.py`（5 后端文件 / 1,829L）+ `web/features/notes/`、`web/app/(workspace)/co-writer/`（9 前端文件 / 1,198L） | 上游 / 修改 | [对话、账号与计费](rules/conversation-account.md)明确“笔记只留最基本的：列表、Markdown 编辑、导出。块编辑器、闪卡、AI 建议、讨论串、子页面和单独的收藏都不做” | 规则末尾“还没做到”已标注“笔记还留着子页面” | 裁剪子页面、块编辑、闪卡、AI 建议等超出规则的代码，仅保留列表、Markdown 编辑与导出（删改存量数据结构须负责人审批） | P2 | 待决策 |
| `RET-08` | 共享服务 | 第三方 CLI 代理登录认证：`deeptutor/services/codex_auth/`（7 文件）、`codebuddy_auth.py`、`codebuddy_credentials.py`、`github_copilot_auth.py`、`github_copilot_storage.py`（共 11 后端文件 / 3,730L） | 上游 | [通用服务](rules/shared-services.md)规定线上模型调用统一经 GoModel 网关，本机开发直连模型端点 | 四个登录供应商（Codex、CodeBuddy、GitHub Copilot、Claude Code 订阅）连同后端 provider、OAuth 路由与回调页、前端登录卡片已删。剩只为它们设的“账号自带模型”（owner-bound）机制待删 | 确认随 `RET-01`（`subagent`）下线时是否一并移除第三方代理登录与对应前端设置页 | P2 | 部分完成 |

---

## 附录：待清理模块完整明细

### 附录 A：后端与讲解服务静态不可达模块清单（共 30 个文件 / 5,243 LOC）

| 归属条目 | 文件路径 | 行数 | 来源 | 生产引用 / AST 测试引用 | 伴随测试或关联文件 |
|---|---|---:|---|---|---|
| `PY-01` | `deeptutor/core/source_context.py` | 11 | 上游 | 0 / 0 | 无 |
| `PY-01` | `deeptutor/services/llm/provider_registry.py` | 3 | 上游 | 0 / 0 | 纯兼容转发空壳 |
| `PY-01` | `deeptutor/services/rag/pipelines/base.py` | 41 | 上游 | 0 / 0 | 无 |
| `PY-02` | `deeptutor/services/llm/registry.py` | 71 | 上游 | 0 / 1 | `tests/services/llm/test_registry.py` |
| `PY-02` | `deeptutor/services/llm/telemetry.py` | 46 | 上游 | 0 / 1 | `tests/services/llm/test_telemetry.py` |
| `PY-03` | `deeptutor/services/llm/image_caption_batch.py` | 135 | 上游 | 0（仅与 cache 互引）/ 2 | `tests/services/llm/test_image_caption_batch.py`、`test_image_description_vision_gate.py` |
| `PY-03` | `deeptutor/services/llm/image_caption_cache.py` | 198 | 上游 | 1（被 batch 导入）/ 2 | `tests/services/llm/test_image_caption_batch.py`、`test_image_caption_cache.py` |
| `PY-04` | `deeptutor/agents/_shared/json_output.py` | 76 | 上游 | 0 / 1 | `tests/agents/test_shared_json_output.py` |
| `PY-04` | `deeptutor/services/singleflight_cache.py` | 85 | 上游 | 0 / 1 | `tests/services/test_singleflight_cache.py` |
| `PY-04` | `deeptutor/services/model_selection/task_agent.py` | 52 | 上游 | 0 / 1 | `tests/services/model_selection/test_task_agent.py` |
| `PY-04` | `deeptutor/utils/network/circuit_breaker.py` | 88 | 上游 | 0 / 1 | `tests/utils/test_circuit_breaker.py` |
| `PY-05` | `deeptutor/tools/tex_chunker.py` | 341 | 上游 | 0（仅 `tools/__init__.py` 懒导出）/ 1 | `tests/tools/test_tex_tools.py` |
| `PY-05` | `deeptutor/tools/tex_downloader.py` | 256 | 上游 | 0（仅 `tools/__init__.py` 懒导出）/ 1 | `tests/tools/test_tex_tools.py` |
| `PY-06` | `deeptutor/services/session/attachment_parsing.py` | 201 | 上游 | 0 / 2 | `tests/services/session/test_attachment_parsing.py`、`tests/utils/test_chat_attachment_isolation.py` |
| `PY-06` | `deeptutor/services/session/conversation_cleanup.py` | 52 | 新增 | 0 / 1 | `tests/services/session/test_conversation_cleanup.py` |
| `PY-07` | `deeptutor/services/kb_catalog/page_count_backfill.py` | 521 | 新增 | 0 / 2 | `tests/services/kb_catalog/test_doc_meta_invariants.py`、`test_page_count_backfill.py` |
| `PY-08` | `deeptutor/services/rag/pipelines/library_search/citation.py` | 225 | 新增 | 0 / 1 | `tests/services/rag/test_fulltext_index_recall.py` |
| `PY-08` | `deeptutor/services/rag/pipelines/library_search/gate.py` | 158 | 新增 | 0 / 3 | `tests/acceptance/cross_chapter_retrieval/test_cross_chapter_retrieval_retrieval.py`、`tests/services/rag/test_library_search_concept_seats.py`、`test_discipline_filter.py` |
| `PY-08` | `deeptutor/services/rag/pipelines/library_search/window_rescore.py` | 227 | 新增 | 0 / 1 | `tests/services/rag/test_fulltext_index_recall.py` |
| `PY-08` | `deeptutor/services/rag/pipelines/library_search/type_index.py` | 225 | 新增 | 0（仅 `scripts/build_type_index.py`）/ 3 | `tests/services/rag/test_library_search_unified_pool.py`、`test_library_search_unified_pool_limits.py`、`test_discipline_filter.py` |
| `PY-09` | `deeptutor/services/rag/eval/dataset.py` | 244 | 上游 | 包内互引 / 见 `tests/services/rag/eval/` | `tests/services/rag/eval/test_eval_dataset.py` 等 7 文件 |
| `PY-09` | `deeptutor/services/rag/eval/diff.py` | 312 | 上游 | 包内互引 / 1+ | `tests/services/rag/eval/test_eval_diff.py` |
| `PY-09` | `deeptutor/services/rag/eval/matching.py` | 219 | 上游 | 包内互引 / 1+ | `tests/services/rag/eval/test_eval_matching.py` |
| `PY-09` | `deeptutor/services/rag/eval/metrics.py` | 213 | 上游 | 包内互引 / 见 `tests/services/rag/eval/` | `tests/services/rag/eval/test_eval_metrics.py` |
| `PY-09` | `deeptutor/services/rag/eval/report.py` | 111 | 上游 | 包内互引 / 见 `tests/services/rag/eval/` | `tests/services/rag/eval/test_eval_report.py` |
| `PY-09` | `deeptutor/services/rag/eval/runner.py` | 309 | 上游 | 包内互引 / 1+ | `tests/services/rag/eval/test_eval_runner.py` |
| `PY-10` | `deeptutor/learning/course_upgrade.py` | 117 | 新增 | 0（仅 `scripts/course_upgrade.py` 等）/ 1 | `deeptutor/learning/tests/test_course_identity.py` |
| `PY-10` | `deeptutor/services/session/legacy_academic_tables.py` | 108 | 新增 | 0（仅 `scripts/migrate/academic_tables.py`）/ 1 | `tests/scripts/test_migrate_academic_tables.py` |
| `PY-10` | `deeptutor/utils/math_delimiters.py` | 233 | 新增 | 0（仅 `scripts/migrate/double_backslash.py`）/ 1 | `tests/utils/test_math_delimiters.py` |
| `PY-11` | `tutor/plugin/tm/services/typesetter.py` | 365 | 新增 | 0 / 2 | `tutor/tests/unit/test_typesetter.py`、`test_presentation.py` |

### 附录 B：前端静态不可达模块清单（共 52 个文件 / 3,494 LOC）

#### B.1 实体死组件、Hook 与工具库（28 文件 / 3,447 LOC）

- **`WEB-01` 设置组件（8 文件 / 1,275L）**：
  - `web/components/settings/AddProviderPanel.tsx`（227L，上游，prod=0，test=2）
  - `web/components/settings/DimensionField.tsx`（176L，上游，prod=0，test=0）
  - `web/components/settings/ModelCapabilityFields.tsx`（139L，上游，prod=0，test=0）
  - `web/components/settings/ModelCards.tsx`（474L，上游，prod=0，test=0）
  - `web/components/settings/ProviderServices.tsx`（136L，上游，prod=0，test=0）
  - `web/components/settings/codex-profile.ts`（48L，上游，prod=0，test=1）
  - `web/components/settings/profile-naming.ts`（25L，上游，prod=0，test=1）
  - `web/components/settings/search-providers.ts`（50L，上游，prod=0，test=1）
- **`WEB-02` 空间与话题向导（4 文件 / 1,098L）**：
  - `web/components/space/learning/CoverageNotice.tsx`（91L，上游，prod=0，test=0）
  - `web/components/space/learning/TopicCourseStep.tsx`（153L，新增，prod=0，test=2）
  - `web/components/space/learning/TopicWizardSteps.tsx`（499L，上游，prod=0，test=1）
  - `web/hooks/useTopicSourceLibrary.ts`（355L，上游，prod=1 仅被 `TopicWizardSteps` 导入，test=3）
- **`WEB-03` 工作区组件与 Hook（3 文件 / 490L）**：
  - `web/components/workspaces/WorkspacePill.tsx`（295L，上游，prod=0，test=1）
  - `web/hooks/useWorkspaceBinding.ts`（57L，上游，prod=0，test=1）
  - `web/hooks/useWorkspaceChatActions.ts`（138L，上游，prod=0，test=1）
- **`WEB-04` 聊天、研究与笔记残余（5 文件 / 162L）**：
  - `web/components/chat/home/ChatViewerBridges.tsx`（34L，上游，prod=0，test=0）
  - `web/features/chat/components/turn/ProtocolMismatchNotice.tsx`（39L，上游，prod=1 仅被死桶 `turn/index.ts` 导出，test=0）
  - `web/hooks/useResearchOutlineContinuation.ts`（51L，上游，prod=0，test=0）
  - `web/features/notes/model/learning-blocks.ts`（23L，新增，prod=1 仅被死文件 `concept-graph.ts` 导入，test=0）
  - `web/features/notes/model/page-tree.ts`（15L，上游，prod=0，test=0）
- **`WEB-05` 死工具库与 API（8 文件 / 422L）**：
  - `web/lib/concept-graph.ts`（69L，上游，prod=0，test=1）
  - `web/lib/epub-page-turn.ts`（70L，上游，prod=0，test=1）
  - `web/lib/favorite-content.ts`（112L，上游，prod=0，test=1）
  - `web/lib/route-params.ts`（8L，上游，prod=0，test=1）
  - `web/lib/transcript-follow.ts`（34L，上游，prod=0，test=1）
  - `web/lib/video-player-controller.ts`（38L，上游，prod=0，test=1）
  - `web/lib/visualizers-api.ts`（78L，上游，prod=0，test=0）
  - `web/shared/api/runtime.ts`（13L，上游，prod=0，test=0）

#### B.2 零生产引用的前端纯转发垫片（`SHIM-01`，22 文件 / 45 LOC）

- `web/features/chat/components/turn/index.ts`（2L，上游，test=1）
- `web/features/chat/controllers/buildStartTurnInput.ts`（2L，上游，test=3）
- `web/features/chat/model/start-turn.ts`（2L，上游，test=1）
- `web/features/chat/transport/TurnRuntimeClient.ts`（2L，上游，test=2）
- `web/features/chat/transport/reconnect-policy.ts`（2L，上游，test=1）
- `web/features/chat/transport/socket.ts`（2L，上游，test=2）
- `web/features/knowledge/components/engines/ImaForm.tsx`（1L，上游，test=0）
- `web/i18n/index.ts`（4L，上游，test=0）
- `web/lib/book-references.ts`（2L，上游，test=0）
- `web/lib/chat-idle-recovery.ts`（2L，上游，test=1）
- `web/lib/chat-resend.ts`（2L，上游，test=1）
- `web/lib/latex-commands.ts`（2L，上游，test=0）
- `web/lib/math-spans.ts`（2L，新增，test=2）
- `web/lib/optimistic-id.ts`（2L，上游，test=1）
- `web/lib/presentation/normalize.ts`（2L，新增，test=3）
- `web/lib/presentation/protected-spans.ts`（2L，新增，test=1）
- `web/lib/reader/id-parts.ts`（2L，新增，test=0）
- `web/lib/reader/original-status.ts`（2L，新增，test=0）
- `web/lib/turn-reconcile.ts`（2L，上游，test=2）
- `web/shared/storage/keys.ts`（2L，上游，test=1）
- `web/shared/storage/schema.ts`（2L，上游，test=1）
- `web/shared/storage/store.ts`（2L，上游，test=1）

### 附录 C：仍在使用的历史转发垫片清单

#### C.1 前端仍在使用的非路由转发垫片（`SHIM-02`，59 文件 / 177 LOC）

- **`web/components/` 与 `web/shared/`（6 文件）**：`web/components/activity/types.ts`（12L）、`web/components/common/motion-features.ts`（3L）、`web/components/ui/Button.tsx`（6L）、`web/shared/api/client.ts`（2L）、`web/shared/api/errors.ts`（2L）、`web/shared/auth/return-url.ts`（2L）
- **`web/features/chat/`（9 文件）**：`api/file-uploads.ts`（2L）、`controllers/uploads.ts`（2L）、`messages/usage-summary.ts`（2L）、`model/answered-by.ts`（2L）、`model/attachments.ts`（2L）、`model/protocol.ts`（2L）、`trace/answerer.ts`（2L）、`trace/memory.ts`（2L）、`transport/UnifiedTurnClient.ts`（2L）
- **`web/features/knowledge/api/`（3 文件）**：`files.ts`（11L）、`folders.ts`（8L）、`sources.ts`（18L）
- **`web/lib/`（26 文件）**：`api.ts`（6L）、`attachment-limits.ts`（2L）、`client-cache.ts`（2L）、`code-languages.ts`（2L）、`creation-draft.ts`（6L）、`deep-research-report.ts`（2L）、`failed-submissions.ts`（2L）、`inline-files.ts`（2L）、`latex-normalize.ts`（2L）、`latex.ts`（2L）、`markdown-display.ts`（2L）、`markdown-heading-anchor.ts`（2L）、`mastery-capability.ts`（2L）、`mastery-source-pages.ts`（2L）、`message-branches.ts`（2L）、`message-content.ts`（2L）、`photo-upload.ts`（2L）、`quote-attachments.ts`（2L）、`random-uuid.ts`（2L）、`recovery-principal.ts`（2L）、`rehype-dir-auto.ts`（2L）、`send-retry.ts`（2L）、`stream.ts`（2L）、`tool-event.ts`（2L）、`visualize-types.ts`（7L）、`workspace-mode.ts`（2L）
- **`web/lib/presentation/`（6 文件）**：`label.ts`（2L）、`math.ts`（2L）、`parse.ts`（2L）、`registry.ts`（2L）、`to-markdown.ts`（2L）、`types.ts`（2L）
- **`web/lib/reader/`（9 文件）**：`attachment-file.ts`（2L）、`book-id.ts`（2L）、`catalog.ts`（2L）、`citation-targets.ts`（2L）、`existing-api.ts`（2L）、`page-cache.ts`（2L）、`preferences.ts`（2L）、`reflow-queue.ts`（2L）、`types.ts`（2L）

#### C.2 后端仍在使用的纯转发垫片（`SHIM-03`，10 文件 / 131 LOC）

- `deeptutor/api/routers/notes.py`（3L，仅由 `co-writer.json` 清单挂载）
- `deeptutor/app/contracts.py`（24L，prod=4，test=1）
- `deeptutor/app/engine.py`（5L，prod=1，test=0）
- `deeptutor/learning/course_schema.py`（5L，prod=1，test=1）
- `deeptutor/learning/learning_data_schema.py`（6L，prod=1，test=5）
- `deeptutor/response_languages.py`（6L，prod=1，test=0）
- `deeptutor/services/rag/file_routing.py`（5L，prod=1，test=2）
- `deeptutor/services/rag/pipelines/library_search/jev_client.py`（17L，prod=2，test=2）
- `deeptutor/services/rag/pipelines/library_search/tree_fallback.py`（20L，prod=1，test=0）
- `deeptutor/tools/mastery_tool.py`（40L，prod=0，仅模块清单与 4 测试引用）

### 附录 D：未纳入 CI / 构建的一次性与离线脚本清单

- **上游遗留批处理与辅助（`SCR-01`，3 文件）**：`scripts/start_backend.bat`（24L）、`scripts/start_frontend.bat`（12L）、`scripts/_cli_kit.py`（31L）
- **历史数据迁移脚本（`SCR-02`，11 文件 / 3,829L）**：
  - `scripts/migrate/academic_tables.py`（640L）、`build_import_manifest.py`（140L）、`build_kbs.py`（728L）、`casdoor_configure_model.py`（45L）、`double_backslash.py`（343L）、`fit_name.py`（34L）、`kb_plan.py`（650L）、`point_learning_record.py`（152L）、`presentation_history.py`（807L）
  - `scripts/course_upgrade.py`（90L）、`scripts/migrate_legacy_material_adders.py`（173L）
- **离线评估、实验探针与书目批处理（`SCR-03`，28 文件）**：
  - 检索评估与指标探针：`scripts/catalog_outline_eval.py`（500L）、`scripts/measure_dense_retrieval.py`（904L）、`scripts/measure_figure_index_peak.py`（181L）、`scripts/measure_kb_vs_tree.py`（858L）、`scripts/visual_asset_counts_probe.py`（210L）、`scripts/audit/bib_sources_count.py`（113L）、`scripts/build_kb_dense_index.py`（76L）、`scripts/build_type_index.py`（354L）
  - 书目元数据批处理：`scripts/add_book_labels.py`（140L）、`scripts/set_book_primary_labels.py`（112L）、`scripts/book_meta_extract.py`（307L）、`scripts/book_meta_lookup.py`（116L）、`scripts/book_meta_merge.py`（143L）、`scripts/book_meta_publish.py`（92L）、`scripts/book_meta_review_page.py`（263L）
  - OCR 增量运维与重扫：`scripts/ocr_incremental_adopt.py`（50L）、`scripts/ocr_incremental_dryrun.py`（290L）、`scripts/preview_ocr_cleanup.py`（145L）、`scripts/rescan/geometry.py`（54L）、`scripts/rescan/vendors/__main__.py`（195L）、`archive.py`（159L）、`backfill.py`（484L）、`base.py`（133L）、`mineru.py`（196L）、`paddle.py`（104L）
  - 一次性默认配置与本地辅助：`scripts/ensure_create_library_default.py`（69L）、`scripts/checks/local_diff_coverage.sh`（71L）、`scripts/checks/session_storage.py`（263L）
- **前端与讲解离线脚本（`SCR-04`，3 文件）**：`web/scripts/bench-presentation.mjs`（50L）、`web/scripts/contrast_report.mjs`（92L）、`tutor/scripts/survey/quote_check.py`（194L）

### 附录 E：已核实存在动态加载 / 构建依赖的排除清单（切勿误删）

1. **子进程与沙箱入口**：
   - `deeptutor/learning/fill_blank_worker.py`（90L）：由 `deeptutor/learning/fill_blank.py` 以子进程启动。
   - `tutor/plugin/tm/services/calculation/{worker,sandbox,divergence,evaluate,sampling}.py`（共 1,970L）：由 `tutor/plugin/tm/services/calculation/runner.py` 通过子进程及 Linux 沙箱拉起，不经静态 `import` 链。
2. **自定义动态模块加载与包 `__init__.py` 懒导出**：
   - `tutor/plugin/tm/services/blueprint.py`（393L）：由 `tutor/plugin/tm/services/academic_contracts.py` 通过 `PluginModules.load("blueprint.py", ...)` 动态加载并供 `tutor/service/tm_service/contracts.py` 生成与校验 `tm.blueprint.v2.json`。
   - `deeptutor/capabilities/registry.py`（222L）、`deeptutor/learning/mastery.py`（40L）、`deeptutor/runtime/agentic/{loop,labeled_step,labels}.py`（1,326L）、`deeptutor/services/config/{test_runner,context_window_detection}.py`（771L）：经各自所在包 `__init__.py` 的 `__getattr__` 懒导出并由运行时实际调用。
3. **跨路由鉴权/存储复用与契约导出依赖**：
   - `deeptutor/api/routers/ocr_admin.py`（53L）与 `deeptutor/api/routers/render_storage.py`（150L）：未在 `manifests/*.json` 直接注册路由，但被 `ocr_credentials.py`、`ocr_engines.py` 与 `workspace.py` 导入用作共享鉴权与存储辅助。
   - `deeptutor/api/contracts/export.py`（121L）与 `deeptutor/adapters/tm_service/session_source_v2_contract.py`（71L）：由 `scripts/export_frontend_contracts.py` 与 `scripts/export_contracts.py` 在契约导出与一致性检查中调用。
4. **前端战略共享核心、原型与构建期依赖**：
   - `web/core/*` 与 `web/probe/*`：`web/core/` 为新旧界面共享逻辑核心，其中部分模块（如 `web/core/account/account.ts`、`web/core/conversations/list.ts`、`web/core/turn/chat.ts`、`web/core/turn/conversation.ts` 等）当前主要服务 `web/probe/` Vue 原型或正处于架构迁移期，不可作为死代码清理。
   - `web/lib/brand-slugs.ts`（53L）：在构建期由 `web/scripts/build-brand-icons.mts` 读取以生成 `web/lib/brand-icons.generated.ts`。
   - `web/app/presentation-demo/page.tsx`（8L）：开发态排版演示页面，生产态返回 `notFound()`。
