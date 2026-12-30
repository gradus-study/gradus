# 死代码治理与模块清理清单

本文件记录对 `gradus` 仓库全量生产代码、转发垫片、脚本与已挂载上游子系统的静态可达性与边界审计结果，供团队在单测治理之后集中开展死代码消除与模块精简。

- 单元测试治理清单：已完成，见 git 历史
- 上下文归属与单 PR 边界：[contexts.yml](../contexts.yml)、[怎么协作、怎么做决定](rules/working-together.md)
- 领域与系统规则：[产品与分工](rules/product.md)、[通用服务](rules/shared-services.md)、[学务](rules/academic.md)、[证据](rules/evidence.md)、[对话、账号与计费](rules/conversation-account.md)、[用户界面](rules/ui.md)、[代码、注释和文档怎么写](rules/code-and-docs.md)

## 使用说明

- **按上下文分块推进**：每个清理 PR 只改一个上下文（遵守 `scripts/checks/context_scope.py`）；清理完一项后在同一 PR 中将对应 `状态` 改为 `已完成`（或删掉已清理条目），并同步删除伴随死测试、文档链接与 `pyproject.toml` 中的失效 `ignore_imports` 条目。
- **区分“静态死代码”与“待退场上游子系统”**：表 1–3 为静态扫描确认不可达或纯转发垫片，可直接按表删除或内联；表 4 为未接入 CI/构建的迁移与离线脚本，须先确认历史迁移或阶段评估已结束；表 5 为仍挂在路由或模块清单中的上游 DeepTutor 子系统，涉及产品边界或存量数据清理（见[怎么协作、怎么做决定](rules/working-together.md)），动手前须经对应上下文维护者或项目负责人确认。
- **死代码周报**：每周的死代码报告列出的新问题补进表 6（没人调用的函数、方法和分支）和表 1（不可达模块），逐个符号的明细、排除的假阳性和已归入其他条目的项见附录 F。
- **不认识的名字直接报错**：表 7 是对存量的一次扫描，列出把不认识或已删除的名字悄悄换成默认值、旧名对照表和读取时吞掉未知值的地方，以及已删除功能的名字残留。项目负责人定：这类名字应直接报错；CI 只管每个 PR 新增的，不维护“已删除名字”清单。涉及落盘数据的，先迁移再改读取。
- **动态加载排除保护**：子进程、`importlib`、包 `__init__.py` 懒导出等静态引用查不到的入口登记在[入口清单](../scripts/checks/entrypoints.toml)，清理时切勿误删。

## 全仓死代码基线概览

| 范围 | 生产代码规模（不含 `__init__.py` / 生成物） | 静态不可达模块 | 历史转发垫片（Shims） | 待退场或待决策规模 |
|---|---:|---|---|---|
| 后端 `deeptutor/` | 965 文件 / 318,301 LOC | **29 文件 / 4,878 LOC**（含 1 零引用 shim） | **10 文件 / 131 LOC**（仍在使用） | 约 **162 文件 / 42,647 LOC**（8 个上游子系统，见表 5） |
| 讲解服务 `tutor/` | 84 文件 / 26,200 LOC | **1 文件 / 365 LOC**（`typesetter.py`） | 0 | 仅 `typesetter.py` 可直接评估清理，其余核心链路均有单测或契约入口 |
| 前端 `web/` | 1,131 文件 / 230,204 LOC（含 `web/probe/`，不含 `public/` 与配置） | **52 文件 / 3,494 LOC**（28 实体死模块 3,447 LOC + 24 零生产引用垫片 47 LOC） | **59 文件 / 177 LOC**（非路由转发 shim，仍在使用） | 约 **57 文件 / 11,130 LOC**（跨子系统旧页面与组件，见表 5） |
| 工具脚本 `scripts/`、`tutor/scripts/`、`web/scripts/` | 90 文件 / 18,074 LOC | — | — | **11 迁移脚本（3,829L）+ 30+ 离线探针/批处理** 未接入 CI 或构建 |

---

## 表 1：后端与讲解服务静态不可达模块（可直接清理或确认后移除，共 30 文件 / 5,243 LOC）

此类模块从应用入口、模块清单、契约导出与动态加载点均不可达；清理时应同步删除或更新对应的孤立单测。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 判定依据 | 现状与引用情况 | 清理验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|---|---|
| `PY-01` | 共享服务 / 核心与 LLM | `deeptutor/core/source_context.py`（11L）、`deeptutor/services/llm/provider_registry.py`（3L）、`deeptutor/services/rag/pipelines/base.py`（41L） | 上游 | 静态 0 生产引用且 AST 0 测试引用 | 全仓无任何代码、脚本或测试导入；其中 `provider_registry.py` 为空壳兼容转发，`base.py` 为未继承的旧抽象基类 | 直接删除 3 个文件，运行后端单测与 `import-linter` 通过 | P0 | 已完成 |
| `PY-02` | 共享服务 / LLM | `deeptutor/services/llm/registry.py`（71L）、`deeptutor/services/llm/telemetry.py`（46L） | 上游 | 生产 0 引用，仅各有 1 个孤立单测 | `deeptutor/services/llm/__init__.py` 未导出、全仓生产代码 0 调用，仅被 `tests/services/llm/test_registry.py` 与 `test_telemetry.py` 导入 | 删除 2 个模块及对应 2 个孤立测试，确认 `tests/services/llm/` 通过 | P0 | 已完成 |
| `PY-03` | 共享服务 / LLM | `deeptutor/services/llm/image_caption_batch.py`（135L）、`deeptutor/services/llm/image_caption_cache.py`（198L） | 上游 | 孤立死岛（仅内部互引 + 3 测试） | 两文件仅互相导入，全仓生产代码 0 调用；被 `test_image_caption_batch.py`、`test_image_caption_cache.py` 及 `test_image_description_vision_gate.py` 导入 | 核查 `test_image_description_vision_gate.py` 后删除 2 个模块与对应死测试，相关测试通过 | P0 | 已完成 |
| `PY-04` | 共享服务 / 代理与工具 | `deeptutor/agents/_shared/json_output.py`（76L）、`deeptutor/services/singleflight_cache.py`（85L）、`deeptutor/services/model_selection/task_agent.py`（52L）、`deeptutor/utils/network/circuit_breaker.py`（88L） | 上游 | 生产 0 引用，仅各 1 个孤立单测 | 4 个独立上游辅助模块已不再被任何生产路径调用 | 逐个删除模块及对应单测（`test_shared_json_output.py`、`test_singleflight_cache.py`、`test_task_agent.py`、`test_circuit_breaker.py`），回归测试通过 | P0 | 已完成 |
| `PY-05` | 共享服务 / 工具 | `deeptutor/tools/tex_chunker.py`（341L）、`deeptutor/tools/tex_downloader.py`（256L） | 上游 | 仅挂在 `deeptutor/tools/__init__.py` 懒导出，全仓生产 0 调用 | `TexChunker`、`TexDownloader`、`read_tex_file` 在生产代码与脚本中均 0 引用，仅被 `tests/tools/test_tex_tools.py` 导入 | 删除两文件、移除 `deeptutor/tools/__init__.py` 中的懒导出项并清理 `test_tex_tools.py` | P0 | 已完成 |
| `PY-06` | 账号与会话 | `deeptutor/services/session/attachment_parsing.py`（201L）、`deeptutor/services/session/conversation_cleanup.py`（52L） | 上游 / 新增 | 生产 0 引用（`conversation_cleanup.py` 头部已标注 legacy） | 附件解析与会话清理已改走事件驱动与新链路；`attachments.py` 与 `executor.py` 仅保留字符串标签 `source="attachment_parsing"`，未导入该模块 | 确认 `test_attachment_parsing.py`、`test_chat_attachment_isolation.py` 与 `test_conversation_cleanup.py` 无需保留旧兼容行为后删除两模块及死测试 | P0 | 已完成 |
| `PY-07` | 证据 / 资料目录 | `deeptutor/services/kb_catalog/page_count_backfill.py`（521L） | 新增 | 一次性历史回填模块，生产与脚本均 0 引用 | 头部注释已写明为一次性 `bib.page_count` / `has_text_layer` 回填工具，仅剩 `test_doc_meta_invariants.py`、`test_page_count_backfill.py` 及 `doc_meta_page_count.py` 注释提及 | 确认线上历史库回填已完成，删除模块、更新注释并清理 `test_page_count_backfill.py`（按需迁出通用不变量用例） | P1 | 已完成 |
| `PY-08` | 证据 / `library_search` 检索 | `deeptutor/services/rag/pipelines/library_search/citation.py`（225L）、`gate.py`（158L）、`window_rescore.py`（227L）、`type_index.py`（225L） | 新增 | 实验或旧阶段遗留，运行时 0 导入 | 前 3 文件全仓生产与脚本 0 导入；`type_index.py` 虽在 `config.py` 残留 `DEEPTUTOR_LIBRARY_SEARCH_TYPE_INDEX` 常量，但仅被 `scripts/build_type_index.py` 使用，运行时从未加载 | 确认 `library_search` 不再启用这 4 个实验环节后删除模块、`scripts/build_type_index.py`、`config.py` 残留常量及对应单测 | P1 | 已完成 |
| `PY-09` | 证据 / RAG 评估套件 | `deeptutor/services/rag/eval/` 下 6 个模块（`dataset.py` 244L、`diff.py` 312L、`matching.py` 219L、`metrics.py` 213L、`report.py` 111L、`runner.py` 309L，共 1,408L） | 上游 | 生产 0 引用，孤立评估子包 | 仅包内互相导入及 `eval/__init__.py` 导出，对应 `tests/services/rag/eval/` 下 7 个测试文件；`scripts/measure_dense_retrieval.py` 自建局部 `load_dataset` 也未导入该包 | 若不再使用上游 RAG 评估框架，整体移除 `deeptutor/services/rag/eval/` 及 `tests/services/rag/eval/`；若保留离线基准则迁出 `deeptutor/` 到 `scripts/` | P1 | 已完成 |
| `PY-10` | 学务 / 账号与会话 / 共享服务 | `deeptutor/learning/course_upgrade.py`（117L）、`deeptutor/services/session/legacy_academic_tables.py`（108L）、`deeptutor/utils/math_delimiters.py`（233L） | 新增 | 生产 0 引用，仅被一次性迁移脚本导入 | 三个模块都已随对应迁移脚本删除 | 确认线上对应数据迁移全部完成后，随表 4 中的迁移脚本一并移除并删对应单测 | P2 | 已完成 |
| `PY-11` | 讲解 | `tutor/plugin/tm/services/typesetter.py`（365L） | 新增 | 讲解运行时与脚本均 0 导入 | 仅被 `tutor/tests/unit/test_typesetter.py` 与 `test_presentation.py`（L193）导入，未接入 `dialogue_turn`、`presentation` 或 `PluginModules.load` | 确认讲解写作管线已由 `presentation.py` 替代该排版器后，删除 `typesetter.py`、`test_typesetter.py` 及 `test_presentation.py` 中对应引用，跑通 `tutor/` 全量单测 | P1 | 已完成 |
| `PY-12` | 学务 | `deeptutor/learning/mastery.py`（40L） | 上游 | 生产 0 引用，仅 1 个测试导入 | `compute_mastery` 只被 `deeptutor/learning/tests/test_guided_mastery_updates.py` 导入，学务不调用它（附录 E 已判定按死代码处理） | 删除模块，删掉或改写只测它的用例，学务测试通过 | P1 | 已完成 |
| `PY-13` | 证据 / 教材章节重建 | `deeptutor/textbook_struct/` 整个包（4 文件 / 437L：`chapter_rebuild.py` 276L、`page_headers.py` 100L、`column_blacklist.py` 41L、`__init__.py` 20L） | 上游 | 孤立死岛（包内互引 + 测试） | 生产代码和脚本都不导入，只被 `tests/textbook_struct/` 的两个测试导入；`deeptutor/modules/manifests/parsing.json` 的打包路径、`contexts.yml` 和 `pyproject.toml` 的导入检查合约还登记着它 | 删除整个包和 `tests/textbook_struct/`，同步去掉 `parsing.json`、`contexts.yml`、`pyproject.toml` 里的登记，`lint-imports` 和后端测试通过 | P1 | 已完成 |
| `PY-14` | 共享服务 / 模型选择 | `deeptutor/services/model_selection/reasoning.py`（126L） | 上游 | 生产 0 引用，仅测试导入 | 已删除模块和只测 `supported_reasoning_efforts` 的用例；保留 MiniMax 的发现、上下文窗口、SDK 序列化测试及模型选择返回字段测试 | 删除模块和只测它的用例，`tests/services/` 通过 | P1 | 已完成 |

---

## 表 2：前端静态不可达模块（`web/`，不含垫片与 `web/core/`、`web/probe/`，共 28 文件 / 3,447 LOC）

此类模块从 Next.js `app/` 路由、`proxy.ts`、`web/probe/src/main.ts` 及构建脚本均不可达；零生产引用的纯转发垫片另见表 3 `SHIM-01`。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 判定依据 | 现状与引用情况 | 清理验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|---|---|
| `WEB-01` | 用户界面 / 设置组件 | `web/components/settings/` 下 8 文件（1,275L）：`AddProviderPanel.tsx`（227L）、`DimensionField.tsx`（176L）、`ModelCapabilityFields.tsx`（139L）、`ModelCards.tsx`（474L）、`ProviderServices.tsx`（136L）、`codex-profile.ts`（48L）、`profile-naming.ts`（25L）、`search-providers.ts`（50L） | 上游 | 静态不可达（0 生产引用） | 旧版设置面板遗留组件与工具，其中 4 个文件 0 测试、4 个文件仅被旧测试引用 | 删除 8 文件及仅测它们的旧单测，执行 `npm run check:fast` 通过 | P0 | 已完成 |
| `WEB-02` | 用户界面 / 空间与话题向导 | `web/components/space/learning/CoverageNotice.tsx`（91L）、`TopicCourseStep.tsx`（153L）、`TopicWizardSteps.tsx`（499L）、`web/hooks/useTopicSourceLibrary.ts`（355L） | 上游 3 / 新增 1 | 孤立死岛（`useTopicSourceLibrary` 仅被死的 `TopicWizardSteps` 导入） | 旧版话题创建向导已被新课程流替代，页面入口不再挂载 | 删除 4 文件及对应孤立测试，`npm run check:fast` 通过 | P0 | 已完成 |
| `WEB-03` | 用户界面 / 工作区组件与 Hook | `web/components/workspaces/WorkspacePill.tsx`（295L）、`web/hooks/useWorkspaceBinding.ts`（57L）、`web/hooks/useWorkspaceChatActions.ts`（138L） | 上游 | 静态不可达（0 生产引用，各仅 1 测试） | 选文件夹工作区 UI 残余组件与 Hook，页面已摘除（契合[通用服务](rules/shared-services.md)） | 删除 3 文件及对应单测，`npm run check:fast` 通过 | P0 | 已完成 |
| `WEB-04` | 用户界面 / 聊天、研究与笔记残余 | `web/components/chat/home/ChatViewerBridges.tsx`（34L）、`web/features/chat/components/turn/ProtocolMismatchNotice.tsx`（39L）、`web/hooks/useResearchOutlineContinuation.ts`（51L）、`web/features/notes/model/learning-blocks.ts`（23L）、`web/features/notes/model/page-tree.ts`（15L） | 上游 4 / 新增 1 | 静态不可达（0 生产引用或死岛） | `ProtocolMismatchNotice` 仅被零引用桶 `turn/index.ts` 导出，`learning-blocks.ts` 仅被死的 `concept-graph.ts` 导入 | 删除 5 文件并联动清理 `turn/index.ts` 与 `concept-graph.ts`，`npm run check:fast` 通过 | P0 | 已完成 |
| `WEB-05` | 用户界面 / 死工具库与 API | `web/lib/concept-graph.ts`（69L）、`epub-page-turn.ts`（70L）、`favorite-content.ts`（112L）、`route-params.ts`（8L）、`transcript-follow.ts`（34L）、`video-player-controller.ts`（38L）、`visualizers-api.ts`（78L）、`web/shared/api/runtime.ts`（13L） | 上游 | 静态不可达（0 生产引用；2 文件 0 测试，6 文件仅 1 测试） | 含已砍功能（收藏、视频播放、概念图、旧可视化接口）及未接线的工具模块 | 删除 8 文件及对应死单测，`npm run check:fast` 通过 | P0 | 已完成 |

---

## 表 3：历史转发垫片清理（Shims）

遵循[代码、注释和文档怎么写](rules/code-and-docs.md)中“不保留只做转发的模块”原则，优先清空零生产引用垫片，再按需收敛仍在使用的中间转发层。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 判定依据 | 现状与引用情况 | 清理验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|---|---|
| `SHIM-01` | 用户界面 | 22 个零生产引用的前端纯转发垫片（45L，完整清单见附录 B.2，覆盖 `web/features/chat/`、`web/features/knowledge/components/engines/`、`web/i18n/index.ts`、`web/lib/`、`web/shared/storage/`） | 上游 / 新增 | 生产 0 引用，仅残留给旧测试或完全无引用 | `web/core/` 抽离后遗留的旧路径转发文件，生产代码已全量切至新路径 | 将仍引用这些 shim 的测试改为直接导入 `web/core/...` 目标路径，随后删除全部 24 个垫片，`npm run check:fast` 通过 | P1 | 已完成 |
| `SHIM-02` | 用户界面 | 59 个仍在使用的非路由前端转发垫片（177L，完整清单见附录 C.1，如 `web/lib/api.ts`、`web/features/chat/model/protocol.ts`、`web/lib/presentation/*.ts`、`web/lib/reader/*.ts` 等） | 上游 / 新增 | 仅做 1–18 行 `export ... from` 转发，增加模块数与跳转噪音 | 生产代码与测试仍经旧路径导入目标模块（与 `web/app/(workspace)/calendar/page.tsx`、`kanban/page.tsx` 两个 Next.js 路由入口区分） | 按子目录分批将调用方与测试改写为直连目标模块并删除垫片（`web/components/common/motion-features.ts` 为 `<LazyMotion>` 异步分包边界，保留） | P2 | 已完成（已清理 58 项；保留 `motion-features.ts`） |
| `SHIM-03` | 跨上下文（后端） | 10 个后端纯转发垫片（131L，完整清单见附录 C.2，重点：`deeptutor/tools/mastery_tool.py` 40L、`deeptutor/api/routers/notes.py` 3L、`deeptutor/app/{contracts,engine}.py`、`deeptutor/learning/{course_schema,learning_data_schema}.py`、`deeptutor/response_languages.py`、`deeptutor/services/rag/file_routing.py`、`deeptutor/services/rag/pipelines/library_search/{jev_client,tree_fallback}.py`） | 上游 / 新增 | 仅做转发无业务逻辑 | 重构后保留的薄转发层，多数仅剩 1–4 处生产导入；`mastery_tool.py` 仅剩模块清单与 4 个测试引用 | 逐个评估：非对外稳定公开入口的转发文件改写调用方后删除，同步更新 `deeptutor/modules/manifests/` 与 `router_index.jsonl`（`deeptutor/api/routers/notes.py` 为路由索引守卫要求保留的入口适配器） | P2 | 已完成（已清理 `app/contracts.py`、`app/engine.py`、`response_languages.py`、`file_routing.py`、`jev_client.py`、`course_schema.py`、`learning_data_schema.py`、`mastery_tool.py`、`tree_fallback.py`；`scripts/catalog_outline_eval.py`、`multi_user/knowledge_access.py` 已改直连 `book_catalog`；保留 `routers/notes.py`） |

---

## 表 4：一次性迁移、离线评估与未纳入 CI / 构建的脚本

此类文件均位于脚本目录且未纳入 CI 门禁或打包流程（完整清单见附录 D），需区分“仍需保留的运维工具”与“已完成的一次性脚本”。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 判定依据 | 现状与引用情况 | 清理验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|---|---|
| `SCR-01` | 跨上下文 / 运维脚本 | 上游遗留与未引用辅助脚本：`scripts/start_backend.bat`（24L）、`scripts/start_frontend.bat`（12L）、`scripts/_cli_kit.py`（31L） | 上游 | 0 CI、0 文档、0 生产脚本引用 | DeepTutor 早期 Windows 批处理与 CLI 辅助壳，现行启动已转用其他方式 | 确认团队无人依赖 `.bat` 后删除 3 文件及 `test_cli_kit` 相关单测 | P1 | 已完成 |
| `SCR-02` | 证据 / 学务 / 账号与会话 | 一次性历史数据迁移脚本（原剩 5 文件）：`scripts/migrate/` 下 `build_import_manifest.py`、`build_kbs.py`、`fit_name.py`、`kb_plan.py`、`library_search_names.py` | 新增 | 一次性迁移脚本，0 CI/构建引用 | `scripts/course_upgrade.py`、`scripts/migrate/academic_tables.py`、`double_backslash.py`、`presentation_history.py`、`migrate_legacy_material_adders.py`、`point_learning_record.py`、`build_kbs.py`（前序 PR 已删）及 `build_import_manifest.py`、`fit_name.py`、`kb_plan.py` 已全部删除；同步移除证据侧 0 调用的 `deeptutor/knowledge/initializer.py` 中 `initialize_knowledge_base`。`casdoor_configure_model.py` 不是一次性迁移，新部署和 `scripts/dev_setup.py` 都靠它写权限模型，保留（`provisioning.py` 的 `configure_model` 随之保留）。`library_search_names.py` 保留给 `FB-02`/`FB-03`。账号与会话侧 `deeptutor/services/session/ports.py` 的 `shared_admin_migration_readers` 留给独立上下文 PR 清理。 | 核对生产环境所有存量数据已完成迁移后，按迁移项逐批归档或删除脚本及 `PY-10` 对应模块（涉及存量数据须由负责人确认） | P2 | 已完成（保留 `library_search_names.py` 给 `FB-02`/`FB-03`） |
| `SCR-03` | 证据 / 运维工具 | 离线基准、探针与书目批处理脚本：`scripts/catalog_outline_eval.py`（500L）、`scripts/measure_kb_vs_tree.py`（858L）、`scripts/measure_dense_retrieval.py`（904L）、`scripts/measure_figure_index_peak.py`（181L）、`scripts/visual_asset_counts_probe.py`（210L）、`scripts/audit/bib_sources_count.py`（113L）、`scripts/add_book_labels.py`、`scripts/set_book_primary_labels.py`、`scripts/book_meta_*.py`（5 文件）、`scripts/rescan/`（7 文件）等 | 新增 | 非 CI、非构建脚本，多为阶段性实验或数据灌库工具 | 少数在局部 README 中有记录（如 `measure_dense_retrieval.py`、`measure_figure_index_peak.py`、`ocr_incremental_*.py`），其余无文档也无 CI 引用；`scripts/book_meta_*.py` 等还拉着只为它们服务的后端函数（见附录 F.3、`FN-22`） | 区分“持续运维工具”（保留并补入 [docs/development.md](development.md) 或脚本 README）与“一次性实验探针”（直接删除并清理对应脚本测试） | P2 | 已完成 |
| `SCR-04` | 用户界面 / 讲解 | 离线分析小脚本：`web/scripts/bench-presentation.mjs`（50L）、`web/scripts/contrast_report.mjs`（92L）、`tutor/scripts/survey/quote_check.py`（194L） | 新增 | 未接入 `package.json` 或 CI | 阶段性性能、对比度或引用调研脚本 | 确认不再复用则移除，若保留为开发工具则在对应目录 README 登记 | P2 | 已完成 |

---

## 表 5：已挂载但与规则冲突或待退场的上游 DeepTutor 子系统（须先决策再分批下线）

此类模块仍通过 `deeptutor/modules/manifests/`、API 路由或前端 `web/app/` 页面挂载（因而静态可达），但在现行规则或治理清单中已明确不再保留或近期不做。动手前必须按[怎么协作、怎么做决定](rules/working-together.md)取得维护者与负责人共识，且每次只在一个上下文内推进。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围（估算生产体量） | 来源 | 规则 / 清单依据 | 现状与解耦难点 | 清理验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|---|---|
| `RET-01` | 共享服务 / 用户界面 | 外部与子 Agent 系统（`subagent`）：`deeptutor/services/subagent/`（23 文件）、`deeptutor/capabilities/subagent/`（3 文件）、`deeptutor/api/routers/subagents.py`（共 27 后端文件 / 5,975L）+ `web/components/agents/`、`web/app/(utility)/agents/`（5 前端文件 / 657L） | 上游 / 修改 | 测试整改（已完成，见 git 历史）时已明确“subagent 会随外部 agent 功能一起移除，不补测试” | 后端服务、前端连接代理界面、`web/lib/subagents-api.ts`、回合请求的 `answer_by` 与 `subagent_consult_budget` 字段及资料库的 `subagent` 类型均已清理 | 从模块清单与路由摘除，删除前后端代码与相关单测，重新生成 `router_index.jsonl` 与前端契约 | P1 | 已完成 |
| `RET-02` | 共享服务 / 用户界面 | 选文件夹工作区与长期文件库：`deeptutor/services/workspace/`（19 文件）、`deeptutor/api/routers/workspace.py`、`file_library.py`、`deeptutor/tools/workspace.py`（共 22 后端文件 / 5,897L）+ `web/components/workspaces/` 等（8 前端文件 / 973L） | 上游 / 修改 | [通用服务](rules/shared-services.md)与[对话、账号与计费](rules/conversation-account.md)明确不保留 DeepTutor 原有的选文件夹工作区和长期文件库 | 仍挂载 `/api/settings/workspace`、`/api/file-library` 等路由；注意其中“每对话隔离工作区”与“附件存储”属现行功能，须拆分剥离 | 待对话级隔离工作区替代完成后，剥离并删除选文件夹工作区与长期文件库代码 | P1 | 进行中：长期文件库（`services/storage/file_library.py`、`/files/library` 路由）已删；对话附件已改存证据的对话附件库，每轮生成的文件也交给证据；剥离“每对话隔离工作区”后删选文件夹工作区 |
| `RET-03` | 证据 | 非核心 RAG 引擎与外部笔记集成：`deeptutor/services/rag/pipelines/{lightrag,lightrag_server,graphrag,weknora,kiwix,ima}/`、`deeptutor/capabilities/{ima,marginnote4,obsidian}/`、`deeptutor/api/routers/marginnote4.py`（共 57 后端文件 / 13,170L） | 上游 / 修改 | 测试整改（已完成，见 git 历史）时因 LightRAG 测试在 CI 长期跳过，提示评估 LightRAG 整体下线；Gradus 默认且核心检索链路为 `library_search` + `fulltext_index` | 6 套外围 RAG 后端与 3 套外部笔记能力体量庞大，其中 LightRAG 在 CI 长期跳过 | 由证据上下文维护者逐项拍板保留列表；确认下线的引擎连同 `pyproject.toml` optional-deps、清单及前端引擎表单一并移除 | P1 | 待清理：负责人定删除；在资料库检索目录下，等检索服务合入后做 |
| `RET-04` | 学务 / 证据 / 用户界面 | 练习与题库：`deeptutor/services/practice/`、`deeptutor/learning/qbank/`、`deeptutor/api/routers/{practice,question_bank,question_notebook,quiz_judge}.py`、`deeptutor/tools/question_bank.py`（15 后端文件 / 6,031L）+ `web/components/learning/practice/`、`/learning/practice`、`/space/questions`、`/admin/question-sources`（10 前端文件 / 2,320L） | 上游 / 新增 | [学务](rules/academic.md)声明“练习近期不做”；[证据](rules/evidence.md)声明“题库近期不做”；[通用服务](rules/shared-services.md)明确不做 AI 自己出题 | 练习、题库、错题本的后端模块和路由，以及练习页、学习空间题库、管理员题源页都已删除。讲解回合里的练习卡、掌握度卡片和课本习题卡是现行功能，保留；课本习题卡仍读 `deeptutor/learning/qbank/store.py`，检索读 `qbank/material_roles.py`。仅剩测试使用的 `qbank/service.py` 及 `contexts.yml` 已删路径现已一并清理 | 整套摘除，需要时按本项目的设计重写：先确认讲解回合里的练习卡片与阅读测验是否现行，现行的留下；其余按模块边界下线，不迁移数据 | P2 | 已完成 |
| `RET-05` | 学务 / 用户界面 | 日历、定时任务与任务看板：`deeptutor/services/calendar/`、`deeptutor/services/cron/`、`deeptutor/services/task_board.py`、`deeptutor/api/routers/{calendar,task_board}.py`、`deeptutor/tools/cron_tool.py`（13 后端文件 / 3,715L）+ `web/features/{calendar,tasks}/`、`/calendar`、`/kanban`（25 前端文件 / 5,982L） | 上游 / 修改 | [学务](rules/academic.md)明确“不单独做学习计划和复习安排”；[通用服务](rules/shared-services.md)将定时归入通用工具而非学务日历 | 作为可选模块 `calendar` 与看板挂载，与 Gradus 聚焦讲解的主线偏离。Web 部分已全部删除；仍被现有功能使用的通用日期、相对时间和用量统计代码予以保留。 | 确认是否整体下线 `calendar` 与 `kanban` 页面及服务（定时能力若保留则仅留工具层）。 | P2 | 已完成 |
| `RET-06` | 共享服务 | 旧版内置可视化与创作物：`deeptutor/visualizers/`、`deeptutor/services/creations/`、`deeptutor/capabilities/creator/`、`deeptutor/api/routers/{visualizers,creations}.py`（12 后端文件 / 2,300L） | 上游 / 修改 | [架构](architecture.md)说明可视化已独立到 `gradus-viz` 仓库（尚未接入），[通用服务](rules/shared-services.md)明确不做图片或视频生成 | 旧 DeepTutor 内置 `visualizers` 与 `creations` 仍挂载在 `core.json` / `server.json`；可视化部分已删；creations 保留：现行功能（负责人 12-28）。Web 端旧 visualize 展示、就绪项和专用文案已删除。 | 核对是否有现存页面依赖旧版 `visualizers` 或 `creations`，无依赖则清理旧实现，为 `gradus-viz` 回执接口留出清晰边界 | P2 | 已完成 |
| `RET-07` | 账号与会话 / 用户界面 | 笔记富编辑与子页面遗留（`co-writer`）：`deeptutor/multi_user/notes/`、`deeptutor/api/routers/notes.py`（5 后端文件 / 1,829L）+ `web/features/notes/`、`web/app/(workspace)/co-writer/`（9 前端文件 / 1,198L） | 上游 / 修改 | [对话、账号与计费](rules/conversation-account.md)明确“笔记只留最基本的：列表、Markdown 编辑、导出。块编辑器、闪卡、AI 建议、讨论串、子页面和单独的收藏都不做” | 规则末尾“还没做到”已标注“笔记还留着子页面”。后端已移除块与子页面字段，存量迁移脚本待在生产运行。 | 裁剪子页面、块编辑、闪卡、AI 建议等超出规则的代码，仅保留列表、Markdown 编辑与导出（删改存量数据结构须负责人审批） | P2 | 待清理：迁移脚本待在生产运行 |
| `RET-08` | 共享服务 | 第三方 CLI 代理登录认证：`deeptutor/services/codex_auth/`（7 文件）、`codebuddy_auth.py`、`codebuddy_credentials.py`、`github_copilot_auth.py`、`github_copilot_storage.py`（共 11 后端文件 / 3,730L） | 上游 | [通用服务](rules/shared-services.md)规定线上模型调用统一经 GoModel 网关，本机开发直连模型端点 | 保留了 DeepTutor 上游多套 CLI OAuth 登录链路（与 `subagent` 强相关）；本仓库当前已无 brief 所列后端模块。模型 provider 后端已收缩为 `custom`，`multi_user/model_access.py` 已移除旧第三方 CLI 绑定名；前端设置页的 `CodeBuddyAuthCard.tsx`、`web/lib/codebuddy-auth.ts`、对应测试与两个已退场供应商图标由伴随 UI PR 清理。 | 确认随 `RET-01`（`subagent`）下线时是否一并移除第三方代理登录与对应前端设置页 | P2 | 已完成 |
| `RET-09` | 共享服务 / 对话循环与运行时 | 上游实验性 TypeScript 对话引擎：Node 子进程里的引擎包（40 文件 / 6,055L，其中源码 23 文件 / 3,281L），Python 侧的接入（`agents/loop/` 的三个原生适配模块、`runtime/` 下的引擎客户端与配置、`TypeScriptProvider`、`services/session/native_history.py`、`capabilities/explore_context/native.py`，共 10 文件 / 1,302L）及专属测试、CI 任务和覆盖率分块 | 上游 | 负责人定删除：对话只用 Python 循环，测试环境和生产从没打开这个引擎 | 由环境变量切换，默认走 Python；打开后模型调用、流式解析、历史压缩和工具调度挪进 Node 子进程，与 Python 路径并行维护两套 | 负责人定删除，已完成：引擎包、Python 接入分支和专属测试已删，CI 不再构建和测试它；旧的切换变量设成 `python` 以外的值时启动报错，提示删掉 | P1 | 已完成 |

---

## 表 6：死代码周报新增：没人调用的函数、方法和分支

来源：死代码周报（vulture 未用函数、方法、类和属性，不可达模块，deptry），加上业务问题任务单整理时发现、还没进本清单的几处死分支。每项都在 `main` 上用 `git grep` 核对过调用方，逐个符号的明细见[附录 F](#附录-f死代码周报新增条目明细)：F.1 是本表各行的符号清单，F.2 是排除的假阳性和理由，F.3 是已归入已有条目或资料库检索服务任务单的项。

通用验收（各行都要满足，行内只写额外的）：删掉附录 F.1 列出的符号；只测它们的测试一起删，测试里仍要守住的行为改从产品入口测；删掉后后端测试（或 `tutor/` 测试）、`lint-imports`、`python scripts/checks/dead_symbols.py` 和 `python scripts/checks/reachable_modules.py` 通过，不新增入口清单项。删掉一个符号后又有别的符号变成没人调用的，同一个 PR 里一起删。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 判定依据 | 现状与引用情况 | 清理验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|---|---|
| `FN-01` | 共享服务 / 旧 agent 基类与深度研究 | `deeptutor/agents/base_agent.py`；`deeptutor/agents/research/data_structures.py`、`mode_strategy.py`、`utils/citation_manager.py`、`utils/token_tracker.py`（23 个方法） | 上游 | vulture 报未用，`git grep` 核对 | 已删除 23 个目标方法及失去调用方的队列反序列化、引用编号辅助；语言约束和错误追踪改从 `stream_llm` 验证 | 通用验收；深度研究能力（`research.json` 清单）照常可用 | P1 | 已完成 |
| `FN-02` | 共享服务 / 对话循环与运行时 | `deeptutor/agents/loop/pipeline.py`；`deeptutor/runtime/orchestrator.py`、`stream_bus.py`、`worker_tasks.py`、`agentic/client.py`、`agentic/tool_arg_guard.py`；`deeptutor/tools/ask_user.py`（14 项） | 上游 | 同上 | 已清理 14 项，内存任务搬到 `tests/_support/worker_tasks.py` | 通用验收；`test_allocate_bytes` 搬到测试目录里，由测试自己提供给子进程 | P1 | 已完成 |
| `FN-03` | 共享服务 / 回合协调 | `deeptutor/runtime/coordination/protocol.py`、`memory.py`、`redis.py` 的 `renew_turn`、`renew_leader`；`journal.py` 的 `flush_terminal` 和整个模块 | 上游 | 同上 | 回合租约由 `turns/lifecycle.py` 启动 `LeaseHeartbeat` 续期，主节点租约由 `background_leader.py` 启动它续期；`TurnEventJournal` 没有产品调用，事件由回合流程发布和持久化，恢复由 `recovery.py` 负责 | 已移除异步续租接口和未使用的事件日志模块；保留同步续租辅助与其 Lua 脚本，并用协调入口和恢复逻辑覆盖产品行为；通用验收；本机带 `DEEPTUTOR_TEST_REDIS_URL` 跑 Redis 集成测试 | P1 | 已完成 |
| `FN-04` | 共享服务 / 配置与设置 | `deeptutor/services/config/knowledge_base_config.py`、`loader.py`、`readiness.py`、`runtime_settings.py`、`settings_presets.py`、`settings_spec.py`；`deeptutor/config/settings.py`；`deeptutor/utils/config_manager.py`；`deeptutor/services/settings/interface_settings.py`；`deeptutor/api/routers/settings.py` 的 `UISettings`；`deeptutor/services/path_service.py`（28 项） | 上游 | 同上 | 28 项与 `auth.private_login_hosts`（`AUTH_PRIVATE_LOGIN_HOSTS`）已全部清理；`PathService.reset_instance` 已在 #381 移除，`scripts/migrate/build_kbs.py` 已在 #390 移除 | 通用验收；测试夹具改用 `monkeypatch` 重置单例或走设置接口；`auth.private_login_hosts`（`AUTH_PRIVATE_LOGIN_HOSTS`）从未生效，一并删除 | P2 | 已完成 |
| `FN-05` | 共享服务 / 模型调用与提示词 | `deeptutor/services/llm/client.py`、`config.py`、`image_description.py`、`provider_core/base.py`、`provider_core/openai_compat_provider.py`；`deeptutor/services/embedding/client.py`、`config.py`；`deeptutor/services/prompt/manager.py`（15 项） | 上游 | 同上 | 已按决定删除文档图片描述模型、`image_caption` 设置、校验和孤立测试；旧设置文件中的 `image_caption` 会在加载时归一化并丢弃；其余目标已清理，仅 `ToolCallRequest.to_openai_tool_call` 等待 RET-08；`to_openai_tool_call` 现已删除，原生网页搜索测试改用产品的 `assistant_message_with_tool_calls` 构造工具调用消息 | 通用验收；`ToolCallRequest.to_openai_tool_call` 只被第三方 CLI 代理的测试用，若 RET-08 先做，随它删 | P1 | 已完成 |
| `FN-06` | 共享服务 / 工具、MCP、技能和通用工具函数 | `deeptutor/services/mcp/oauth.py`、`catalog/models.py`；`deeptutor/services/skill/runtime.py`、`service.py`；`deeptutor/plugins/registry.py`；`deeptutor/tools/rag_tool.py`；`deeptutor/services/github_source/client.py`；`deeptutor/services/sandbox/spec.py`；`deeptutor/services/search/web_service.py` 的 `WebService`；`deeptutor/core/errors.py`、`tool_protocol.py`；`deeptutor/utils/document_extractor.py`、`document_validator.py`、`file_types.py`（18 项） | 上游 / 新增 | 已删除目标符号及仅测它们的用例；`OwnerTokenStorage` 的四个方法是 `mcp.client.auth.TokenStorage` 回调，由 `OAuthClientProvider` 通过 `storage` 调用，属于 SDK 协议入口，保留 | 通用验收；`WebService` 的契约测试改为测真实的搜索服务实现；OAuth 方法列入附录 F.2 的框架回调假阳性 | P1 | 已完成 |
| `FN-07` | 共享服务 / 接口层工具和应用外壳 | `deeptutor/api/utils/progress_broadcaster.py`、`task_id_manager.py`、`task_log_stream.py`；`deeptutor/app/container.py` 的 `migrate_legacy_chat`；`deeptutor/adapters/tm_service/budget.py` 的 `remaining_seconds`；`deeptutor/services/auth.py` 的 `create_token` | 上游 / 新增 | 同上 | 4 个没有调用；`retained_task_count` 只有测试调用；`create_token` 只有测试在用（18 个测试文件和 `tests/_support/` 里的夹具），产品登录走 Casdoor | 通用验收；`create_token` 的夹具改成测试自己签令牌或走真实登录入口 | P2 | 已完成 |
| `FN-08` | 共享服务 / 事件总线 | `deeptutor/events/event_bus.py`、`deeptutor/events/__init__.py`（共 220L）；`deeptutor/api/main.py` 启停它的两段；`deeptutor/runtime/orchestrator.py` 发布 `CAPABILITY_COMPLETE` 的一段 | 上游 | 业务问题任务单“不在本清单里”转来，和该单 `PI-37` 是同一件事 | 产品里没有订阅这条总线的代码，`orchestrator.py` 的 `bus.subscribe()` 是另一条 `StreamBus`；`EventBus.reset()` 没有调用者；有 8 个测试文件引用 | 按 `PI-37` 的结论处理：确认没有订阅者就在这里整个删掉，连同发布方、启停代码和只测它的测试；通用验收 | P2 | 已完成 |
| `FN-09` | 共享服务 / 应用门面 | `deeptutor/app/facade.py` 的 `get_capability_contracts`、`get_capability_contract`、`stream_turn` | 上游 | 只被 `scripts/check_minimal_install.py` 和测试调用 | 业务问题任务单里分模块打包一项已定为删除：只装核心包跑不起来，Gradus 只发完整镜像 | 随业务问题任务单删除分模块打包（`scripts/check_minimal_install.py` 等）的那一行一起删掉这三个方法和只测它们的测试；通用验收 | P2 | 已完成 |
| `FN-11` | 账号与会话 / 权限与登录 | `deeptutor/access/casdoor_grants.py`、`knowledge.py`、`models.py`、`provisioning.py`；`deeptutor/api/routers/auth.py`；`deeptutor/multi_user/device_credentials.py`、`knowledge_access.py`、`model_access.py`、`models.py`、`paths.py`、`session_handoff.py`（25 项） | 上游 / 新增 | 同上 | 已删除 25 项及随之失去调用方的模型目录加载、私有前端检查和会话交接存储；保留渲染存储接口使用的 `is_loopback_host`。删除只测旧登录模型和交接存储的用例，保留模型授权、路径隔离和未知身份拒绝的行为检查，去掉失效替身 | 通用验收；登录和设备登录的接口测试照常通过 | P1 | 已完成 |
| `FN-12` | 账号与会话 / 会话存储与回合 | `deeptutor/services/session/protocol.py`、`sqlite_store.py`、`ports.py`、`port_adapters.py`、`events.py`、`deletion_outbox.py`；`turns/lifecycle.py` 的 `has_live_execution`、`has_live_executions`、`awaiting_user_reply`、`subscribe_turn`、`subscribe_session`（21 项） | 上游 / 新增 | 同上；两个订阅方法由业务问题任务单转来（与应用服务同名） | 已删除其余目标中的测试专用方法、outbox 的只测接口，以及回合运行时的本地订阅和存活查询。测试改用 `append_events`、`delete_turn_by_message` 和应用服务订阅；回收站状态只在验证旧数据/可见性时通过数据库夹具构造。应用服务的 `subscribe_turn`、`subscribe_session` 保留并继续供页面使用。`list_assessment_attempts` 暂保留，其唯一测试调用属于学务上下文，需由学务批次处理 | 全部目标已删除，含 `list_assessment_attempts` 及同步辅助；学务测试由独立学务提交改用产品读取入口和只读数据库夹具，在临时工作树组合验证；保留产品入口行为测试；`executor.py` 注释同步更新；通用验收 | P1 | 已完成 |
| `FN-13` | 账号与会话 / 发消息与重新回答 | `deeptutor/services/session/_turn_runtime_shared.py` 的 `_extract_persist_user_message`、`_extract_regenerate_flag`、`extract_selection_tutor_context` 的 `scope == "conversation"` 分支；`turns/request_preparer.py` 的 `_regenerate_last_turn`；`turns/executor.py`；`deeptutor/app/service.py` | 上游 | vulture 和业务问题任务单 | 两个 `_extract_*` 没有产品调用（`_extract_regenerate_flag` 只有 `test_regenerate.py`）；旁支对话的 `conversation` 范围在调用前已分走，选段函数里的那一支走不到；重新回答时收集并存进快照的书籍引用，执行时总被 `executor.py` 设为空列表；重新回答时算出的语言，进入发消息流程后又被重算一遍 | 删掉两个函数、那一支和重新回答里多算的语言；书籍引用从请求、快照到执行整条删掉，涉及的接口字段按[接口换版本不留旧版](architecture.md#三个程序两个镜像后端核对检索服务接口版本)升版本；重新生成和旁支对话的接口测试照常通过；通用验收；课程迁移、旧学术表、身份兼容参数，以及后端来源清单和网页对旧快照书籍引用的读取与显示，保留给 PY-10 | P1 | 已完成 |
| `FN-14` | 账号与会话 / 对话详情接口 | `deeptutor/api/routers/sessions.py` 的 `MAX_EVENT_PAYLOAD` 和 `_truncate_oversized_events`；`tests/api/test_sessions_truncation.py` | 上游 | 业务问题任务单转来 | 已删除接口层 1 MiB 截断及仅验证它的用例；生产写入的非 assistant 消息没有工具事件，导入也不保留事件，assistant 事件由存储层按 16 KB 预览。仍有效的预览边界、元数据脱敏和损坏事件读取用例移到 `tests/api/test_sessions_event_preview.py` | 删掉这一层截断和只测它的用例；16 KB 预览的测试保留；通用验收 | P2 | 已完成 |
| `FN-15` | 学务 / 仓储层没人调的查询 | `deeptutor/learning/course_repository.py`、`path_repository.py`、`teaching_repository.py`、`application.py` 的 `path_transaction`、`db.py`、`storage.py`（18 项） | 新增 | 同上 | 17 个查询或辅助方法没有调用（仓储方法都是直接按名字调用，没有按名字分派）；`LearningDatabase.row_counts` 只有测试调用 | 通用验收；学务数据库迁移的测试照常通过 | P1 | 已完成 |
| `FN-16` | 学务 / 掌握度、判分与练习入口 | `deeptutor/learning/service.py`、`semantic_assessment.py`、`grader.py`、`scheduler.py`、`assessment.py`；`deeptutor/capabilities/mastery/tools.py`；`deeptutor/api/routers/mastery_path.py` 的 `_next_step_payload`（21 项）；外加 `service.py` 的模块函数 `abandon_turn_cards` | 上游 / 新增 | 同上 | 3 个没有调用；18 个只有测试调用，其中 `LearningService.grade_and_record`、`set_pending_question`、`repair_question_semantic` 等是 `deeptutor/learning/tests/` 大量用例的入口，`capabilities/mastery/tools.py` 的四个私有函数只被测试辅助 `quiz_registration.py` 调；`abandon_turn_cards` 只被 `PY-06` 要删的 `ConversationCleanup` 调用。第一批已删 `_next_step_payload`、`assessment_id`、`_scoring_points`、`schedule_next`、`get_due_tasks`、`fallback_reason`、`abandon_turn_cards`，调度和判分拆点的用例改走 `schedule_review`、`Grader.grade`；第二批已删 `exact_verdict`、`init_modules`（`replace_modules` 的别名）、`advance_stage`、`switch_module`。剩下的 `LearningService` 方法（`grade_and_record`、`repair_question_semantic`、`set_pending_question`、`clear_pending_question`、`regrade_attempt`、`read_point_learning_states`、`read_point_learning_record`）和 `capabilities/mastery/tools.py` 的四个私有函数，仍是十几个测试文件和测试辅助 `quiz_registration.py`、`tests/_support/lessons.py` 的入口，要逐个改从讲解回合、练习卡片测 | 先把这些用例改从学务实际的入口（讲解回合、练习卡片）测，改不过去的说明它测的行为已不存在，连用例删；和 `RET-04` 冲突时以 `RET-04` 的决定为准；通用验收 | P2 | 已完成（保留 `read_point_learning_record`，还有产品调用） |
| `FN-17` | 学务 / 讲解衔接与学习记录 | `deeptutor/adapters/tm_service/snapshot.py` 的 `needs_replan`；`deeptutor/learning/outline_graph.py`、`turn_focus.py`、`move_vocab.py`、`topic_generation.py`；`turn_hooks.py` 的 `TurnRuntimeControl`、`AcademicTurnHooks` 和 `awaiting_user_reply`（8 项） | 新增 | 同上 | 4 个没有调用（两个 Protocol 没有任何代码按它标注类型，只在注释里提到）；4 个只有测试调用 | 通用验收；`turn_operations.py` 里提到 `AcademicTurnHooks` 的说明改写 | P1 | 已完成 |
| `FN-18` | 证据 / 资料库管理与入库 | `deeptutor/knowledge/add_documents.py`、`indexing_run.py`、`manager.py`、`progress_tracker.py`；`deeptutor/services/parsing/service.py`、`types.py`；`deeptutor/services/rag/service.py`、`doc_meta_page_count.py`；`deeptutor/services/kb_catalog/books.py`（22 项） | 上游 / 新增 | 同上 | 11 个没有调用；11 个只有测试调用，其中 `KnowledgeBaseManager.register_knowledge_base`、`register_connected_entry` 是 20 多个测试和 `tests/_support/libraries.py` 造库用的，产品建库走 `api/routers/knowledge.py`；`kb_catalog/books.py` 三个 `reset_for_tests` 是测试夹具 | 已删除全部目标方法；相关测试改走真实建库和 connected-entry 入口或保留实际产品行为断言；通用验收 | P2 | 已完成 |
| `FN-19` | 证据 / 按嵌入签名分版本的旧机制 | `deeptutor/services/rag/factory.py` 的 `provider_uses_embedding_versions`；`deeptutor/knowledge/manager.py` 约 209、1658 行的两支；`deeptutor/api/routers/knowledge.py` 约 5095 行重建入口的“已有索引就跳过”一支；`deeptutor/services/rag/index_versioning.py` 的 5 个函数 | 上游 | vulture 和业务问题任务单 | `provider_uses_embedding_versions` 永远返回否，三处依它的分支都走不到；`index_versioning.py` 里 3 个函数没有调用、2 个只有测试调用 | 删掉这个判断和走不到的分支，只留现在实际走的路径；`knowledge.py` 那一支若 `LSS-06` 先改了重建入口，就随它删；通用验收 | P1 | 已完成 |
| `FN-20` | 证据 / `library_search` 检索辅助 | `deeptutor/services/rag/pipelines/library_search/chunk_types.py`、`concept_rounds.py`、`discipline_scope.py`、`figures.py`、`intent.py`、`judge.py`、`language.py`、`query_expander.py`（30 项） | 新增 | 同上 | 14 个没有调用（其中 `concept_rounds.py` 里 10 个）；16 个只有测试调用，如块类型缓存的 8 个批量读写方法、`SubQuestion.targeted`、`ConceptCoverage.assign` | 通用验收；检索的验收测试（`tests/acceptance/cross_chapter_*`）照常通过。这些文件不在资料库检索服务任务单搬走的范围里 | P1 | 已完成 |
| `FN-21` | 证据 / 识别增量与版面 | `deeptutor/services/ocr_incremental/clock.py`、`dedupe.py`、`plan_update.py`、`runner.py`、`service.py`、`translations.py`；`deeptutor/services/rag/tm_blocks/ocr_adapters.py`、`page_alignment.py`；`deeptutor/services/rag/source_pages.py`、`visual_assets.py`、`visual_coverage.py`（14 项） | 上游 / 新增 | 同上 | 5 个没有调用；9 个只有测试调用，其中 `SimClock` 是只给测试用的假时钟，`collect_visual_assets` 是测试造图片索引用的 | `collect_visual_assets` 及仅供它使用的解析和 bbox 辅助已删，相关用例改为直接构造 `TmVisualBlock` 或调用候选工厂；测试通过 monkeypatch fixture 管理 OCR 服务状态并已删除 `reset_for_tests`；`record_coverage` 按 Lead 决定保留：产品页面 `KbVisualCoverage` 读取其报告，是否接入产品流程另行判断；通用验收 | P2 | 已完成 |
| `FN-22` | 证据 / 书目元数据 | `deeptutor/services/rag/book_meta.py`、`book_meta_lookup.py`、`book_meta_merge.py`（7 项） | 新增 | 同上 | 3 个没有调用；4 个只有测试调用。这几个模块另有一批函数只被 `scripts/book_meta_*.py` 调用，随 `SCR-03` 处理（附录 F.3） | `SCR-03` 定了脚本去留后一起做：脚本删掉，就连同只为它们服务的函数一起删；脚本保留，只删本行这 7 项；通用验收 | P2 | 已完成 |
| `FN-23` | 证据 / 识别服务的立即识别 | `deeptutor/services/ocr/interface.py`、`provider.py` 的 `recognize` | 新增 | 只有测试调用 | 识别服务的公开接口写了“`recognize` 等到做完，最多 8 页”（`deeptutor/services/ocr/README.md`），产品只用 `submit`；`LSS-25` 改成按页读原文时可能用到它，等那时再定。已删除：接口、实现、只为它计页的辅助和说明；选页测试改走 `submit`、`get`。独立的 gradus-ocr 仓库没有这个接口 | 负责人定：不打算用就删掉接口、实现、README 里那一行和只测它的测试；要用就随用它的功能一起接上 | P2 | 已完成 |
| `FN-24` | 讲解 / 旧入口和辅助 | `tutor/plugin/teaching_pipe.py`、`tutor/plugin/tm/infra/journal.py`、`tm/services/blueprint.py`、`conversation_context.py`、`course_source.py`、`learning_moves.py`、`notation.py`、`notation_first_use.py`、`turn_boundary.py`、`turn_model.py`（25 项） | 新增 | 同上 | 14 个没有调用，含 `teaching_pipe.py` 里搬到 `tm/infra/registry.py` 后留下的 `_key_for`、`_gen_for_model` 等和 `UserValves`；11 个只有测试调用，含 `turn_boundary.py` 的 `prepare_turn`、`retrieval_request`、`academic_outputs`（对话回合已不走这个入口） | 通用验收；在 `tutor/` 目录下跑讲解测试；`tests/contracts/` 里用 `retrieval_request` 造样例的改为用现行入口造；`turn_boundary.py` 开头说明“调用方只调用 `prepare_turn`”的注释改写 | P1 | 已完成 |
| `FN-25` | 讲解 / 学习记录读取 | `tutor/plugin/tm/host/ports.py`、`tutor/service/tm_service/bridge.py` 的 `learning_record` | 新增 | 只有测试调用 | 讲解有读 `dt.learning_record.v1` 的端口和实现，但规划器没有调用，`<learning_records>` 现在不提供；学生记录的设计里规划器要读学习记录，所以先不删。已删除讲解侧端口、实现和规划器提示词里那一条；将来做学习特点功能时再统一接回；后端端点和契约也已删除。 | 负责人定：近期要接，就随接上它的功能一起合入，本行改为不清理；不接，就删端口、实现和只测它的测试，后端接口另行判断 | P2 | 已完成 |
| `FN-26` | 模型网关 | `tutor/plugin/tm/infra/model_gateway.py` 的 `stream_timeout_log_fields`、`take_snapshot_mismatches`、`last_usage` | 新增 | 同上 | 3 个只有 `tutor/tests/unit/` 调用 | 测试改断言网关实际写出的日志和用量；通用验收 | P2 | 已完成 |
| `FN-27` | 用户界面 / 文案 | `web/locales/{en,ja,zh}/app.json` 的 `Question Generated`、`Research Report` | 上游 | 业务问题任务单转来 | 三种语言都有这两个词，`web/` 里没有任何代码用到 | 删掉三份文案里的这两项；`npm run check:fast` 和文案检查通过 | P2 | 已完成 |
| `DEP-01` | 跨上下文 / 依赖 | `pyproject.toml` 和模块清单声明的依赖：`aiosqlite`、`nest_asyncio`、`bm25s`、`oauth-cli-kit`、`sentence-transformers`（`rag-rerank` 可选项）；`requirements/` 由它们生成 | 上游 | deptry 报声明了没导入，`git grep` 核对 | 产品代码都没有导入；`aiosqlite` 只有学务数据库边界测试导入，`oauth-cli-kit` 只有第三方 CLI 代理的测试导入（随 `RET-08`）；`oauth-cli-kit` 现已从供应商模块清单和生产版本约束删除，并重新生成 `requirements/` | 从声明处删掉，再按[本机开发](development.md#测试)重新生成 `requirements/`；镜像构建和后端测试通过。deptry 报的其余几项是假阳性，见附录 F.2。`aiosqlite`、`nest_asyncio`、`bm25s`、`rag-rerank` 已删；`oauth-cli-kit` 随 `RET-08` 再删 | P2 | 已完成 |

## 表 7：静默兜底与已删除名字残留

不认识的名字（引擎、供应商、工具、设置键、来源类型等）应当直接报错，不悄悄换成默认值，也不维护“已删除名字”清单（见[怎么防止死代码](rules/dead-code.md)中“不加转发层和兼容层”）。CI 只拦新增的；本表是对存量的一次扫描。例如生产共享库 `kb_config.json` 的 `defaults.rag_provider` 仍是早已删除的 `llamaindex`，就是靠 `FB-01`、`FB-02` 的兜底一直没暴露。

- **只从代码推断**，没有读任何部署环境的数据。表里说“落盘里可能还有”的，动手前先在测试环境数据上清点一遍。
- **用户输入的可选项缺省**（没传就用默认）不算兜底；**落盘数据、配置或接口里出现不认识的值**才算。
- **落盘数据里的旧值**：先写一次性迁移脚本（放 `scripts/migrate/`，文件头写删除条件）改写存量，再把读取改成遇到未知值报错；不在读取时兜底。这类条目标“待决策”，由项目负责人定迁移方式和在生产上运行的时间。
- **验收都要做一次弄坏确认**：放进一个不存在的名字（如 `no_such_engine`），确认报错且错误信息写明是哪个值、在哪；不是静默落到默认值。原来把兜底当正确行为固定下来的测试，改成断言报错。
- 不算残留：迁移脚本和它的测试（`cheap_first`、`tm_fts` 只出现在那里和[任务单](tasks/library-search.md)里）；`scripts/licence_notices.toml` 里指向上游文件名的来源对照（如 `test_graphrag_lightrag_settings.py`）。

| 编号 | 所属上下文 | 目标文件 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `FB-01` | 证据 | `deeptutor/services/rag/factory.py`（`normalize_provider_name`、`get_pipeline`）、`deeptutor/api/routers/knowledge.py`（`_validate_registered_provider` 及创建、上传、`PUT /knowledge-bases/{name}/config`）、`deeptutor/services/rag/service.py`（`get_current_provider` 读环境变量 `RAG_PROVIDER`）、`deeptutor/knowledge/{initializer,add_documents}.py` | **输入路径**：不认识或已删除的引擎名一律变成 `library_search`。接口传 `raganything` 返回 200 并存成 `library_search`；`RAG_PROVIDER` 写错照常启动。`tests/api/knowledge_router/test_configuration.py`、`test_creation.py`、`tests/tools/test_rag_tool.py`、`tests/services/rag/test_rag_pipelines.py` 把这种行为当成正确的固定了下来。读取落盘数据的路径共用同一个函数，见 `FB-02` | 新增一个严格的解析函数用于所有输入：只做大小写和空白规整，未知名字抛错并列出可用引擎；接口返回 400；`RAG_PROVIDER` 未知时启动失败（或删掉这个变量，新库默认值已由 `NEW_KB_DEFAULT_PROVIDER` 决定）。弄坏确认：分别从接口、`RAGService(provider=...)`、环境变量放入未知名字，都报错。上列测试改为断言报错 | P1 | 待清理 |
 | `FB-01` | 证据 | `deeptutor/services/rag/factory.py`（`normalize_provider_name`、`get_pipeline`）、`deeptutor/api/routers/knowledge.py`（`_validate_registered_provider` 及创建、上传、`PUT /knowledge-bases/{name}/config`）、`deeptutor/services/rag/service.py`（`get_current_provider` 读环境变量 `RAG_PROVIDER`）、`deeptutor/knowledge/{initializer,add_documents}.py` | **输入路径**：不认识或已删除的引擎名一律变成 `library_search`。接口传 `raganything` 返回 200 并存成 `library_search`；`RAG_PROVIDER` 写错照常启动。`tests/api/knowledge_router/test_configuration.py`、`test_creation.py`、`tests/tools/test_rag_tool.py`、`tests/services/rag/test_rag_pipelines.py` 把这种行为当成正确的固定了下来。读取落盘数据的路径共用同一个函数，见 `FB-02` | 新增一个严格的解析函数用于所有输入：只做大小写和空白规整，未知名字抛错并列出可用引擎；接口返回 400；`RAG_PROVIDER` 未知时启动失败（或删掉这个变量，新库默认值已由 `NEW_KB_DEFAULT_PROVIDER` 决定）。弄坏确认：分别从接口、`RAGService(provider=...)`、环境变量放入未知名字，都报错。上列测试改为断言报错 | P1 | 已完成 |
| `FB-02` | 证据 | `deeptutor/services/config/knowledge_base_config.py`（`_load_config`、`_normalize_payload`、`_save`、`get_kb_config`、`sync_from_metadata`）、`deeptutor/knowledge/manager.py`（启动时规整与 `metadata.json` 导入，约 L478、L781，以及其余 `normalize_provider_name` 调用）、`deeptutor/services/rag/provider_binding.py`、`deeptutor/adapters/tm_service/retrieval_search_v6_runtime.py`（`resolve_search_provider`）、`deeptutor/services/rag/{index_probe,linked_kb,preflight}.py` | **读取落盘数据**：`kb_config.json` 的 `defaults.rag_provider` 和各库的 `rag_provider`、各库 `metadata.json` 里的 `rag_provider`，读出来都过一遍规整，未知值变成 `library_search`，各库还会被标上 `needs_reindex`（上传时报“legacy index format”，原因说错了）。`_save` 写回时也规整，所以只要有一次写入，未知值就被悄悄改掉：这是没有脚本、没有记录的读时迁移。`defaults.rag_provider` 只在库条目缺 `rag_provider` 时被用作默认，`library_search` 不用它。去掉兜底而不迁移：落盘里还有未知名字时，知识库列表和检索都会报错。已定：存量迁移并入 `scripts/migrate/library_search_names.py`，检索服务合入后再做 | 写一次性迁移脚本，先出清单（dry-run）：列出 `kb_config.json` 与各库 `metadata.json` 中所有不认识的 `rag_provider`，按负责人定的方式改写；同时给缺 `rag_provider` 的库补上实际值，删掉 `defaults.rag_provider`。生产跑完后，读取遇到未知名字报错（写明库名和值），删掉 `_save` 里的规整和“未知引擎 → `needs_reindex`”分支。弄坏确认：测试目录里放 `"rag_provider": "no_such_engine"`，读取报错 | P1 | 待清理：并进 `library_search_names.py`，检索服务合入后 |
| `FB-01` | 证据 | `deeptutor/services/rag/factory.py`（`normalize_provider_name`、`get_pipeline`）、`deeptutor/api/routers/knowledge.py`（`_validate_registered_provider` 及创建、上传、`PUT /knowledge-bases/{name}/config`）、`deeptutor/services/rag/service.py`（`get_current_provider` 读环境变量 `RAG_PROVIDER`）、`deeptutor/knowledge/{initializer,add_documents}.py` | **输入路径**：不认识或已删除的引擎名一律变成 `library_search`。接口传 `raganything` 返回 200 并存成 `library_search`；`RAG_PROVIDER` 写错照常启动。`tests/api/knowledge_router/test_configuration.py`、`test_creation.py`、`tests/tools/test_rag_tool.py`、`tests/services/rag/test_rag_pipelines.py` 把这种行为当成正确的固定了下来。读取落盘数据的路径共用同一个函数，见 `FB-02` | 新增一个严格的解析函数用于所有输入：只做大小写和空白规整，未知名字抛错并列出可用引擎；接口返回 400；`RAG_PROVIDER` 未知时启动失败（或删掉这个变量，新库默认值已由 `NEW_KB_DEFAULT_PROVIDER` 决定）。弄坏确认：分别从接口、`RAGService(provider=...)`、环境变量放入未知名字，都报错。上列测试改为断言报错 | P1 | 已完成 |
| `FB-02` | 证据 | `deeptutor/services/config/knowledge_base_config.py`（`_load_config`、`_normalize_payload`、`_save`、`get_kb_config`、`sync_from_metadata`）、`deeptutor/knowledge/manager.py`（启动时规整与 `metadata.json` 导入，约 L478、L781，以及其余 `normalize_provider_name` 调用）、`deeptutor/services/rag/provider_binding.py`、`deeptutor/adapters/tm_service/retrieval_search_v5_runtime.py`（`resolve_search_provider`）、`deeptutor/services/rag/{index_probe,linked_kb,preflight}.py` | **读取落盘数据**：`kb_config.json` 的 `defaults.rag_provider` 和各库的 `rag_provider`、各库 `metadata.json` 里的 `rag_provider`，读出来都过一遍规整，未知值变成 `library_search`，各库还会被标上 `needs_reindex`（上传时报“legacy index format”，原因说错了）。`_save` 写回时也规整，所以只要有一次写入，未知值就被悄悄改掉：这是没有脚本、没有记录的读时迁移。`defaults.rag_provider` 只在库条目缺 `rag_provider` 时被用作默认，`library_search` 不用它。去掉兜底而不迁移：落盘里还有未知名字时，知识库列表和检索都会报错。已定：存量迁移并入 `scripts/migrate/library_search_names.py`，检索服务合入后再做 | 写一次性迁移脚本，先出清单（dry-run）：列出 `kb_config.json` 与各库 `metadata.json` 中所有不认识的 `rag_provider`，按负责人定的方式改写；同时给缺 `rag_provider` 的库补上实际值，删掉 `defaults.rag_provider`。生产跑完后，读取遇到未知名字报错（写明库名和值），删掉 `_save` 里的规整和“未知引擎 → `needs_reindex`”分支。弄坏确认：测试目录里放 `"rag_provider": "no_such_engine"`，读取报错 | P1 | 待清理：并进 `library_search_names.py`，检索服务合入后 |
| `FB-03` | 证据 | `deeptutor/services/rag/pipelines/modes.py`（`resolve_kb_mode`）、`deeptutor/services/config/knowledge_base_config.py`（默认 `search_mode: "hybrid"`） | 库的 `search_mode` 或 `defaults.provider_modes` 里不认识的检索方式被跳过，落到引擎默认值，没有任何提示。`search_mode` 只对 `lightrag-server` 有意义，却给所有库都写了 `"hybrid"`。已定：和 `FB-02` 一起并入 `scripts/migrate/library_search_names.py`，检索服务合入后再做 | 只给支持检索方式的引擎存 `search_mode`；存值不在该引擎支持的方式里时报错。存量清理并入 `FB-02` 的迁移脚本。弄坏确认：放入未知检索方式报错 | P3 | 待清理：并进 `library_search_names.py`，检索服务合入后 |
| `FB-04` | 证据 | `deeptutor/services/rag/hybrid/index.py`（`load_index`） | 环境变量 `HYBRID_DENSE_BACKEND=faiss`（已删除的后端）被悄悄换成 numpy，只警告一次；其他不认识的值抛 `HybridUnavailable("dense_index_invalid")`，按“向量索引不可用”处理，检索降级而不是启动失败 | 只剩一种后端，删除这个环境变量；部署配置里若还设了它，先去掉。若保留，未知值在启动时报错，不在检索时降级。弄坏确认：设为 `faiss` 或未知值，启动失败 | P2 | 已完成 |
| `FB-05` | 证据 | `deeptutor/services/rag/upload_refs.py`（`LEGACY_KEY = "owui_refs"`）、`deeptutor/services/ocr_incremental/queue.py`（v1 行）、`contracts/vendor/gradus-ocr/rescan_manifest.v1.json` | 书目记录中改名前的 `owui_refs` 仍可读（新键缺失时回退到旧键）。注释写明“永远不能删”：`scripts/migrate/build_kbs.py` 的知识库指纹按旧键名哈希，改名会让已建库的指纹全部变化。gradus-ocr 的契约里也还有 `owui_refs` | 迁移脚本把记录里的 `owui_refs` 改成 `upload_refs`；指纹改为不依赖键名，或在迁移中一并重算；之后读到 `owui_refs` 报错，删除 `LEGACY_KEY`。gradus-ocr 契约升版本去掉旧键（跨仓库）。弄坏确认：记录里只有 `owui_refs` 时报错 | P3 | 待清理：随 v0.2.5 之后 gradus-ocr 去掉 PyMuPDF 的那一单一起做 |
| `FB-06` | 共享服务 | `deeptutor/services/config/runtime_settings.py`（`_normalize_document_parsing`、`_WARNED_RETIRED_ENGINES`） | 文档解析设置里已删除的引擎（`docling`、`markitdown`、`pymupdf4llm`、`liteparse` 等）和任何不认识的 `engine` 都被换成 `text_only`，每个名字只警告一次；规整后的值写回落盘；删除整个设置项需改证据上下文的 `deeptutor/services/parsing/service.py` 生产调用，按本批次边界暂留，待协调证据及界面后完成迁移。现已删除设置项及其读取入口，ParseService 固定使用 text_only。 | 迁移脚本把设置文件中的 `engine` 改成 `text_only`；之后读到未知值报错。只剩一种引擎，同时评估 `engine` 字段和设置项本身是否还需要。弄坏确认：设置文件写入未知引擎，读取报错 | P2 | 已完成 |
| `FB-07` | 共享服务 | `deeptutor/services/config/model_catalog.py`（`RETIRED_SERVICE_NAMES`、`_normalize`） | 模型目录读取时丢掉 `imagegen`、`videogen`（一张已删除名字清单），而其他不认识的服务键原样放行（注释写“Other unknown keys are left alone”）；已删除退役清单并拒绝未知服务，下次发布须在新代码上线前于 staging 和 production 从仓库根目录运行 `python -m scripts.migrate.settings_catalog_and_tools --data-root <部署数据目录> --apply` | 迁移脚本删掉目录里的 `imagegen`、`videogen`；删除 `RETIRED_SERVICE_NAMES`；`services` 下出现 `SERVICE_NAMES` 以外的键时报错。弄坏确认：目录里放一个未知服务，读取报错 | P2 | 已完成 |
| `FB-08` | 共享服务 / 用户界面 | `deeptutor/services/config/provider_runtime.py`（`DEPRECATED_SEARCH_PROVIDERS`、`search_provider_state`）、`deeptutor/api/routers/settings.py`（下发 `deprecated` 选项）、`web/components/settings/search-providers.ts`、`web/components/settings/ProviderServices.tsx` | 为已删除的搜索供应商（`exa`、`baidu`、`openrouter`、`duckduckgo`）留了一张名字表，只为让界面区分“已退役”和“写错”。不认识的供应商本身已标为 `unsupported`、不会被调用，这部分是对的。后端已删名字表和 `deprecated` 状态，保存未知搜索供应商返回 400；前端过滤 `deprecated` 的分支也已删除 | 删除 `DEPRECATED_SEARCH_PROVIDERS` 和 `deprecated` 状态，未知名字一律 `unsupported`；前端去掉 `deprecated` 分支。落盘目录里若还有这几个名字，按 `FB-07` 的方式迁移。弄坏确认：保存未知搜索供应商被拒绝 | P3 | 已完成 |
| `FB-09` | 共享服务 | `deeptutor/services/config/provider_runtime.py`（`VOICE_PROVIDER_ALIASES`、`_canonical_voice_provider`） | 语音供应商：旧写法经别名表换成新名；别名表里也没有的名字一律当作 `custom`（OpenAI 兼容），会带着原来的地址和密钥按另一种协议去请求。别名表已删，未知名字报错；仓库里的测试数据已改成规范名。部署的模型目录里如果还存着旧别名（`aliyun`、`bailian`、`volcengine`、`doubao`、`azure`、`aoai`、`openai_compatible`、`lmstudio`、`voxtral`、`x_ai`、`grok`），读取会报错，合入前要核对 | 不认识的名字报错，不落到 `custom`；落盘目录里的旧名由迁移改写，别名表删除。弄坏确认：目录里放未知语音供应商，读取报错 | P3 | 已完成 |
| `FB-10` | 共享服务 | `deeptutor/services/provider_registry.py`（`PROVIDER_ALIASES` 30 余条、`canonical_provider_name`、两个 `legacy_of` 供应商）、`deeptutor/services/config/embedding_endpoint.py`（`EMBEDDING_PROVIDER_ALIASES`）、`deeptutor/services/config/provider_runtime.py`（`_canonical_embedding_provider_name`） | 上游 DeepTutor 的供应商别名表（如 `grok` → `xai`、`workbuddy` → `codebuddy`）和 legacy 供应商：目录里存的旧名被读成新名。线上模型调用统一经网关，这些表主要服务于上游的多供应商设置页。本次删除模型 provider 别名与 preset，只保留 `custom` 和四种接口格式。 | 先定设置页的供应商列表是否随 `RET-08` 收缩。保留的部分：落盘目录中的旧名由迁移改写，读取未知名字报错，删除别名表和 legacy 供应商。弄坏确认：目录里放未知供应商，读取报错 | P3 | 已完成 |
| `FB-11` | 共享服务 | `deeptutor/tools/builtin_specs.py`（`TOOL_ALIASES`）、`deeptutor/runtime/registry/tool_registry.py`（`_resolve_request`）、`deeptutor/api/routers/tools.py`（`aliases` 字段） | 工具旧名 `pdf`、`rag_hybrid`、`rag_naive`、`rag_search` 转到 `read_source`、`rag`，是一张新旧名字对照。旧名可能存在会话偏好的 `tools` 列表里 | 清点会话和设置里是否还存着旧名，有则迁移；删除 `TOOL_ALIASES` 和接口里的 `aliases` 字段（契约升版本）；未知工具名报错。弄坏确认：请求未知工具名报错 | P2 | 待清理：生产清点会话偏好里的工具旧名为 0；空的旧键并进 `LSS-23` 对话消息迁移，迁移后删 |
| `FB-12` | 共享服务 | `deeptutor/services/settings/interface_settings.py`（`sanitize_enabled_tools`）、`deeptutor/api/routers/settings.py`（读取界面设置） | 界面设置里 `enabled_optional_tools` 中已删除或不认识的工具名被悄悄过滤；值不是列表时变成“全部开启”。`interface_settings.py` 与 `routers/settings.py` 已改为遇到未知工具名或非列表报错，剩余未被引用的 `tool_composition.admin_enabled_optional_tools` 静默过滤副本已删除 | 迁移脚本清掉设置文件里的退役工具名；读取遇到未知名字或错误类型报错（管理员授权的过滤是另一回事，保留）。弄坏确认：设置文件写入未知工具名，读取报错 | P3 | 已完成 |
| `FB-13` | 对话 | `deeptutor/core/turn_request.py`（`_LEGACY_RUNTIME_CONFIG_KEYS`、`_translate_legacy_runtime_config`） | 把 `config` 里的 9 个旧运行时键（`_regenerate`、`auto_route`、`answer_by` 等）转成 `TurnRequest` 字段，只发 `DeprecationWarning`，是一层兼容转发。前端已在入口拒绝这些键（`web/core/turn/start-turn-command.ts`）。已删除翻译层，`config` 中出现顶层 `TurnRequest` 字段或 `_` 开头键时直接报错 | 找出仍往 `config` 里放这些键的调用方（包括 `request_preparer.py` 回放会话快照）改为直接用字段；删除翻译层，`config` 里出现这些键时报错。若快照回放会带出这些键，存量处理并入 `FB-14`。弄坏确认：`config` 带 `_regenerate` 的请求被拒绝 | P2 | 已完成 |
| `FB-14` | 对话 / 用户界面 | `deeptutor/services/session/turns/request_preparer.py`（约 L1185–L1210、L1280–L1290）、`deeptutor/runtime/unsupported_options.py`、`web/core/turn/saved-conversation.ts`、`web/core/turn/start-turn-command.ts` | 已删除的“伙伴”功能：回放旧消息时悄悄剥掉 `consult_partner_id` 等 3 个键、`partner:` 开头的 `answer_by` 和 `history_references`；后端 `unsupported_options.py` 和前端各有一份退役键清单用来报错。同一件事三份清单。已定：存量清点和迁移并入 `LSS-23` 的对话消息迁移，迁移跑完后删这段代码 | 迁移脚本从存量消息的 `request_snapshot` 和会话偏好里删掉这些键；之后删除三处清单。`config` 改为按当前能力声明的键做白名单校验（前端已有 `allowedCapabilityConfigKeys`），不认识的键报错。弄坏确认：快照里放未知键，回放报错 | P2 | 待清理：并进 `LSS-23` 对话消息迁移 |
| `FB-15` | 学务 | `deeptutor/learning/models.py`（`TopicSourceKind.BOOK`、`PARTNER_GROUP`、`COWRITER` 与 `mark_removed_material`）、`deeptutor/learning/topic_materials.py`、`deeptutor/core/assessment.py`（`AssessmentSource` 中的 `book`、`partner_chat`）、`web/lib/learning-api.ts` | 已删除的来源类型仍是合法枚举值，读出后一律标为不可用、摘录清空；评估来源仍含 `book`、`partner_chat`。已定：等掌握度判定的实现一起做；这些来源旧值在生产上为 0 条 | 清点存量里这些值的数量；迁移脚本删除这些来源，或改成负责人定的替代表示；删除枚举值和前端类型，读到未知类型报错。弄坏确认：放入未知来源类型，读取报错 | P2 | 已完成 |
| `FB-16` | 学务 / 证据 / 对话 | `deeptutor/learning/models.py`（22 处 `extra="ignore"`）、`deeptutor/learning/assessment.py`（2 处）、`deeptutor/adapters/tm_service/retrieval_service.py`（1 处）、`deeptutor/multi_user/notes/storage.py`（1 处） | 落盘记录读入时悄悄丢掉不认识的字段：字段改名或删除后，旧数据不报错，也不会被迁移。已定：等掌握度判定的实现一起做 | 逐个模型判断：只读落盘数据的模型改为 `extra="forbid"`，先用迁移脚本清掉存量里的旧字段；对外契约确实要容忍多余字段的，保留并在旁边写明原因。弄坏确认：记录里多一个未知字段，读取报错 | P3 | 学务部分已完成；证据的 `retrieval_service.py`、对话记录的 `notes/storage.py` 两处待清理 |
| `FB-17` | 讲解 | `tutor/service/tm_service/config.py`（`RETIRED_VALVES`）、`tutor/plugin/teaching_pipe.py`（`Pipe.Valves`，沿用 pydantic 默认的忽略多余键）、`tutor/plugin/tm/services/dialogue_arms.py`（`parse_experiment`） | 讲解服务的设置文件里，28 个退役键只记一条 `retired_valve_ignored`；其他不认识的键连警告都没有（`tutor/tests/unit/test_models_registered_at_start.py` 把 `some_forgotten_key` 被接受当成正确）。`dialogue_experiment` 写错时按“关闭”处理，只记警告。Valves 现已拒绝未知键，无效实验配置现已拒绝启动。 | 先从部署用的设置文件中删掉退役键；`Valves` 改为 `extra="forbid"`，未知键拒绝启动；`dialogue_experiment` 无效时拒绝启动；删除 `RETIRED_VALVES`。弄坏确认：设置文件放入未知键或无效实验配置，服务启动失败 | P2 | 已完成 |
| `FB-18` | 讲解 | `tutor/service/tm_service/app.py`（`_RequestMetadata.of`）、`tutor/plugin/tm/services/dialogue_arms.py`（`_RETIRED_KEYS`） | 回合元数据里悄悄丢掉 `explanation_prefs`、`mastery_tier`、`about_me`（后端已不再发送）；实验配置的 arm 里悄悄丢掉 `claim_check`、`mode`。arm 的预过滤已删；元数据过滤由 `tm.turn_request.v7` 契约规定，要升契约版本，待决定。已升为 v8，元数据过滤已删除，未知字段现已拒绝。 | 删除元数据过滤；arm 去掉预过滤，靠已有的 `extra="forbid"` 报错（先确认部署的实验配置里没有这两个键）。弄坏确认：arm 里带 `mode` 时实验配置被拒绝 | P3 | 已完成 |
| `FB-19` | 证据 | `deeptutor/services/rag/tm_blocks/ocr_adapters.py`（`engine_order`） | 识别设置 `cache_preference` 里不认识的引擎名被跳过，警告一次 | 加载设置时未知引擎名报错。弄坏确认：放入未知引擎名，加载设置报错 | P3 | 已完成 |
| `FB-20` | 用户界面 / 共享服务 | `web/features/settings/navigation/settings-nav.ts`（`SETTINGS_ALIASES`）、`deeptutor/api/static_pages.py`（`_MOVED_PAGES`、`_RETIRED_PAGES`） | 旧地址转发：7 个旧设置页地址（含已删除的 `agents`、`document-parsing`）转到新页；`/books`、`/mastery` 永久重定向到 `/learning`；`/partners/groups` 单独列成 404。旧地址现在统一走未知地址处理并返回 404。 | 不再支持旧书签则删除对照表和重定向，未知地址统一 404。弄坏确认：访问旧地址得到 404 | P3 | 已完成 |
| `FB-21` | 用户界面 | `web/lib/knowledge-helpers.ts`（`kbProvider`）、`web/components/knowledge/{KbDocumentsSection,KbIndexVersionsSection,KbSettingsSection,KnowledgeBaseDetail,KnowledgeEngineIcon}.tsx` | 前端在缺 `rag_provider` 时一律当作 `library_search`，同一个兜底写了 6 处。后端按 `FB-01`、`FB-02` 改完后接口总会给出这个值，这些兜底只会掩盖接口缺字段 | 契约里 `rag_provider` 设为必填；前端去掉 `\|\| "library_search"`，统一用 `kbProvider`。弄坏确认：前端测试给缺字段的数据，显示错误而不是当作默认引擎 | P3 | 进行中：前端 6 处兜底已删，已打开的库缺引擎时显示错误；契约里 `rag_provider` 设为必填等 `FB-02` 之后做 |
| `FB-22` | 对话 | `deeptutor/agents/loop/agent_loop.py`（约 L695，`_lesson_packet`） | 已删除的课前准备留下的 `_lesson_packet` 消息，在历史里被悄悄跳过。已定：存量清点和迁移并入 `LSS-23` 的对话消息迁移，迁移跑完后删这段过滤 | 清点存量；有则用迁移脚本删除，再删掉这段过滤。弄坏确认：历史里出现未知内部消息类型时报错 | P3 | 待清理：并进 `LSS-23` 对话消息迁移 |
| `FB-23` | 用户界面 | `web/locales/{en,ja,zh}/app.json`（已删除的解析引擎的说明与安装文案，每种语言约 14 条，代码已无引用，其中一条写着 “Developed by LlamaIndex”）、`web/features/chat/trace/TracePresentation.tsx`（`PROVIDER_LABELS` 里的 `raganything`）、`web/public/knowledge-engine-icons/pageindex.png` 及同目录 README 的一行 | **名字残留：仍在起作用的代码和配置。** 这些名字对应的功能已删除，留着只会让人以为还支持 | 删除这些文案、映射和图标。另加一个检查：语言文件里代码不再引用的键报错（`web/scripts/i18n_audit.mjs` 已经检查的就不另加）。弄坏确认：加一个无人引用的文案键，检查失败 | P3 | 已完成 |
| `FB-24` | 讲解 | `tutor/plugin/tm/infra/model_gateway.py`（请求头 `X-OpenWebUI-User-Email` 及模块说明）、`tutor/tests/unit/test_model_gateway_golden.py` | **名字残留：仍在起作用的代码。** 讲解服务调模型网关时仍用旧 Open WebUI 时期的请求头名传用户邮箱。已改为以 `X-Gradus-User` 传账号编号，不再传邮箱；网关配置里读这个头的设置随发布改 | 先确认网关是否读取这个头、用来做什么：不用则删除；要用则改成中性名字，网关配置同步改。弄坏确认：金样测试里的请求头随之更新 | P3 | 已完成 |
| `FB-25` | 跨上下文（测试） | 把兜底当正确行为固定的：`tests/api/knowledge_router/test_configuration.py`、`test_creation.py`、`tests/services/config/test_knowledge_base_config.py`、`tests/services/rag/test_rag_pipelines.py`、`tests/tools/test_rag_tool.py`（`raganything`、`pageindex` → 默认）、`tests/services/config/test_runtime_settings.py`（退役解析引擎清单）、`tests/capabilities/test_setup_capability.py`（`docling`、`markitdown`）；只借用名字当例子的：`tests/runtime/test_api_import_memory_boundary.py`（`llama_index`）、`tests/services/config/test_readiness.py`、`tests/services/parsing/test_signature.py`、`tests/services/rag/test_mastery_source_pages.py`、`tests/access/test_search_log_isolation.py`、`tests/logging/test_task_log_stream.py`（`docling` 当日志名）、`tests/core/agentic/test_tool_failure_reaches_the_model.py`（旧 `pageindex` 错误处理说明）、`web/tests/knowledge-helpers.test.ts`（Docling 后缀） | **名字残留：测试。** 第一组随 `FB-01`、`FB-02`、`FB-06` 改成断言报错；第二组用已删除功能的名字当测试数据，读者会以为还支持 | 第一组随对应条目一起改；第二组换成中性的编造名字，或在依赖已不存在时删掉那条断言（如 `llama_index` 已不在依赖里）。`git grep` 这些名字在 `tests/`、`web/tests/` 中只剩迁移脚本的测试 | P3 | 待清理；第二组与 FB-01 输入路径测试已改，剩余第一组随 FB-02/FB-06 |
| `FB-26` | 跨上下文（注释和文档） | `deeptutor/services/llm/image_description.py`（“retired llamaindex.json”）、`deeptutor/services/rag/factory.py` 与 `deeptutor/api/routers/knowledge.py`（“Unknown / legacy strings fall back”一类说明）、`deeptutor/services/config/knowledge_base_config.py`、`deeptutor/services/rag/provider_binding.py`（“legacy fallback”）、`tests/api/knowledge_router/test_general.py`（“dropped with PyMuPDF4LLM”） | **名字残留：注释和文档。** 写的是删掉了什么或兜底怎么兜，属于改动记录；兜底删掉后还会变成错的说明 | 随对应条目一起改成说明现在的行为和原因；纯改动记录直接删。`docs/` 下其他文档未发现已删除功能的名字 | P3 | 待清理；已改现存测试说明与 FB-01 注释（`factory.py`、`routers/knowledge.py`），image_description.py 不存在，其余随 FB-02 |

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
| `PY-11` | `tutor/plugin/tm/services/typesetter.py` | 365 | 新增 | 0 / 2 | `tutor/tests/unit/test_typesetter.py`、`test_presentation.py` |
| `PY-12` | `deeptutor/learning/mastery.py` | 40 | 上游 | 0 / 1 | `deeptutor/learning/tests/test_guided_mastery_updates.py` |
| `PY-13` | `deeptutor/textbook_struct/chapter_rebuild.py` | 276 | 上游 | 0（仅包内）/ 2 | `tests/textbook_struct/test_chapter_rebuild.py`、`test_page_headers.py` |
| `PY-13` | `deeptutor/textbook_struct/page_headers.py` | 100 | 上游 | 0（仅包内）/ 1 | `tests/textbook_struct/test_page_headers.py` |
| `PY-13` | `deeptutor/textbook_struct/column_blacklist.py` | 41 | 上游 | 0（仅包内）/ 0 | 无 |
| `PY-14` | `deeptutor/services/model_selection/reasoning.py` | 126 | 上游 | 0 / 1 | `tests/services/llm/test_minimax_current_models.py` |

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

#### C.2 清点时仍在使用的后端纯转发垫片（`SHIM-03`，10 文件 / 131 LOC；状态见表中 `SHIM-03`）

- `deeptutor/api/routers/notes.py`（3L，仅由 `co-writer.json` 清单挂载）
- `deeptutor/app/contracts.py`（24L，prod=4，test=1）
- `deeptutor/app/engine.py`（5L，prod=1，test=0）
- `deeptutor/learning/course_schema.py`（5L，prod=1，test=1）
- `deeptutor/learning/learning_data_schema.py`（6L，prod=1，test=5）
- `deeptutor/response_languages.py`（6L，prod=1，test=0）
- `deeptutor/services/rag/file_routing.py`（5L，prod=1，test=2）
- `deeptutor/services/rag/pipelines/library_search/jev_client.py`（17L，prod=2，test=2）
- `deeptutor/tools/mastery_tool.py`（40L，prod=0，仅模块清单与 4 测试引用）
- `deeptutor/services/rag/pipelines/library_search/tree_fallback.py`（20L，已删除：调用方已改直连 `book_catalog`）

### 附录 D：未纳入 CI / 构建的一次性与离线脚本清单

- **上游遗留批处理与辅助（`SCR-01`，3 文件）**：`scripts/start_backend.bat`（24L）、`scripts/start_frontend.bat`（12L）、`scripts/_cli_kit.py`（31L）
- **历史数据迁移脚本（`SCR-02`，已完成；仅保留 `library_search_names.py` 给 `FB-02`/`FB-03`）**：
  - 已删除：`build_import_manifest.py`（140L）、`build_kbs.py`（728L）、`fit_name.py`（34L）、`kb_plan.py`（650L）；保留：`library_search_names.py`
- **离线评估、实验探针与书目批处理（`SCR-03`，28 文件）**：
  - 检索评估与指标探针：`scripts/catalog_outline_eval.py`（500L）、`scripts/measure_dense_retrieval.py`（904L）、`scripts/measure_figure_index_peak.py`（181L）、`scripts/measure_kb_vs_tree.py`（858L）、`scripts/visual_asset_counts_probe.py`（210L）、`scripts/audit/bib_sources_count.py`（113L）、`scripts/build_kb_dense_index.py`（76L）、`scripts/build_type_index.py`（354L）
  - 书目元数据批处理：`scripts/add_book_labels.py`（140L）、`scripts/set_book_primary_labels.py`（112L）、`scripts/book_meta_extract.py`（307L）、`scripts/book_meta_lookup.py`（116L）、`scripts/book_meta_merge.py`（143L）、`scripts/book_meta_publish.py`（92L）、`scripts/book_meta_review_page.py`（263L）
  - OCR 增量运维与重扫：`scripts/ocr_incremental_adopt.py`（50L）、`scripts/ocr_incremental_dryrun.py`（290L）、`scripts/preview_ocr_cleanup.py`（145L）、`scripts/rescan/geometry.py`（54L）、`scripts/rescan/vendors/__main__.py`（195L）、`archive.py`（159L）、`backfill.py`（484L）、`base.py`（133L）、`mineru.py`（196L）、`paddle.py`（104L）
  - 一次性默认配置与本地辅助：`scripts/ensure_create_library_default.py`（69L）、`scripts/checks/local_diff_coverage.sh`（71L）、`scripts/checks/session_storage.py`（263L）
- **前端与讲解离线脚本（`SCR-04`，3 文件）**：`web/scripts/bench-presentation.mjs`（50L）、`web/scripts/contrast_report.mjs`（92L）、`tutor/scripts/survey/quote_check.py`（194L）

### 附录 E：静态引用查不到、但业务在用的入口

已搬到机器能读的[入口清单](../scripts/checks/entrypoints.toml)，每条写明类别和真实调用方，清理前先查它。原来列在这里的 `deeptutor/learning/mastery.py` 没有搬：业务代码不调它，只有测试在调，已按死代码随 `PY-12` 删除。

### 附录 F：死代码周报新增条目明细

按 `main` 上的代码逐个用 `git grep` 核对调用方。“没有任何调用”指仓库里除定义外找不到这个名字；“只有测试调用”的符号后面标 †。测试文件是按名字查出来的，常见的名字可能多列了几个不相干的文件，动手时以实际导入为准。

#### F.1 表 6 和 `PY-13`、`PY-14` 的符号清单（共 321 项）

只列 vulture 报出的符号。业务问题任务单转来的分支和方法（`FN-08`、`FN-12` 的两个订阅方法、`FN-13`、`FN-14`、`FN-16` 的 `abandon_turn_cards`、`FN-19`、`FN-27`）写在表 6 各行里。

- **`FN-01`**（23 项：21 项没有任何调用，2 项只有测试调用）
  - `deeptutor/agents/base_agent.py`：`reset_stats`、`print_stats`、`call_llm`†、`get_prompt`†、`has_prompts`、`is_enabled`；测试：`tests/agents/test_language_directive_enforcement.py`、`tests/core/test_prompt_manager.py`、`tests/services/test_public_errors.py`
  - `deeptutor/agents/research/data_structures.py`：`get_latest_trace`、`get_all_summaries`、`set_state_file`、`has_topic`、`get_pending_block`、`is_all_completed`、`load_from_json`
  - `deeptutor/agents/research/mode_strategy.py`：`subtopic_count`、`validate_output`
  - `deeptutor/agents/research/utils/citation_manager.py`：`validate_citation_references`、`fix_invalid_citations`、`get_citations_file_path`、`get_ref_number`、`get_ref_number_map`、`generate_plan_citation_id_async`、`get_next_citation_id_async`
  - `deeptutor/agents/research/utils/token_tracker.py`：`format_summary`
- **`FN-02`**（15 项：5 项没有任何调用，10 项只有测试调用）
  - `deeptutor/agents/loop/pipeline.py`：`exploring_max_tokens`、`_has_capability_finish_guard`、`_estimate_messages_tokens`†；测试：`tests/agents/chat/test_agent_loop_images.py`、`tests/agents/chat/test_context_window_guard.py`、`tests/services/rag/test_visual_assets.py`
  - `deeptutor/runtime/agentic/client.py`：`agentic_client_pool_size`†；测试：`tests/core/test_agentic_client_provider_kwargs.py`
  - `deeptutor/runtime/agentic/tool_arg_guard.py`：`missing_required_args`†；测试：`tests/core/agentic/test_tool_arg_guard.py`
  - `deeptutor/runtime/orchestrator.py`：`get_capability_manifests`、`get_tool_schemas`†；测试：`tests/runtime/test_orchestrator.py`
  - `deeptutor/runtime/stream_bus.py`：`latest_seq`、`wait_for_input`†、`submit_input`†、`event_to_json`†、`get_bus`†；测试：`tests/core/test_stream_bus.py`、`tests/core/test_stream_bus_cross_loop_input.py`、`tests/runtime/test_orchestrator.py`
  - `deeptutor/runtime/worker_tasks.py`：`test_allocate_bytes`†；测试：`tests/runtime/test_isolated_worker.py`
  - `deeptutor/tools/ask_user.py`：`question_ids`†；测试：`tests/tools/test_ask_user.py`
- **`FN-03`**（7 项：3 项没有任何调用，4 项只有测试调用）
  - `deeptutor/runtime/coordination/journal.py`：`flush_terminal`†；仅测未使用 journal 的测试已删，恢复行为测试由 `tests/runtime/coordination/test_recovery.py` 保留（原文件名为 `test_journal_recovery.py`）
  - `deeptutor/runtime/coordination/memory.py`：`renew_turn`†、`renew_leader`；测试：`tests/runtime/coordination/test_memory_coordinator.py`、`tests/runtime/coordination/test_redis_integration.py`
  - `deeptutor/runtime/coordination/protocol.py`：`renew_turn`†、`renew_leader`；测试：`tests/runtime/coordination/test_memory_coordinator.py`、`tests/runtime/coordination/test_redis_integration.py`
  - `deeptutor/runtime/coordination/redis.py`：`renew_turn`†、`renew_leader`；测试：`tests/runtime/coordination/test_memory_coordinator.py`、`tests/runtime/coordination/test_redis_integration.py`
- **`FN-04`**（28 项：17 项没有任何调用，11 项只有测试调用）
  - `deeptutor/api/routers/settings.py`：`UISettings`
  - `deeptutor/config/settings.py`：`llm_retry`
  - `deeptutor/services/config/knowledge_base_config.py`：`get_rag_provider`†、`get_search_mode`†、`set_search_mode`†、`delete_kb_config`、`set_global_defaults`；测试：`tests/services/config/test_knowledge_base_config.py`
  - `deeptutor/services/config/loader.py`：`load_config_with_main_async`
  - `deeptutor/services/config/readiness.py`：`_module_available`
  - `deeptutor/services/config/runtime_settings.py`：`save_auth`†、`save_integrations`†、`save_query_rewrite`、`settings_derived_keys`†、`_normalize_text_only_engine`；测试：`tests/api/settings_router/test_tools_network_and_attachments.py`、`tests/services/config/test_runtime_settings.py`、`tests/services/config/test_settings_profile.py`
  - `deeptutor/services/config/settings_presets.py`：`draft_extensions`†；测试：`tests/services/config/test_settings_presets.py`
  - `deeptutor/services/config/settings_spec.py`：`current_choice`
  - `deeptutor/services/path_service.py`：`reset_instance`†、`get_agent_base_dir`、`get_notebook_file`、`get_notebook_index_file`、`get_chat_dir`、`get_chat_session_file`、`ensure_agent_dir`、`ensure_task_dir`；测试：`tests/api/test_marginnote4_router.py`、`tests/capabilities/marginnote4/test_store.py`、`tests/knowledge/test_marginnote4_kb.py`、`tests/services/test_path_service_runtime_home.py`
  - `deeptutor/services/settings/interface_settings.py`：`replace_ui_settings`†；测试：`tests/agents/test_notebook_analysis_agent.py`、`tests/api/routers/test_quiz_judge_unit.py`、`tests/api/test_ws_new_answer.py`、`tests/api/test_ws_resend.py` 等 7 个
  - `deeptutor/utils/config_manager.py`：`get_env_info`†、`validate_required_env`、`reset_for_tests`†；测试：`tests/access/test_deleted_account_data.py`、`tests/api/test_kb_catalog_search.py`、`tests/core/test_config_manager.py`、`tests/multi_user/test_kb_catalog_api.py` 等 11 个
- **`FN-05`**（15 项：5 项没有任何调用，10 项只有测试调用）
  - `deeptutor/services/embedding/client.py`：`embed_contents`†、`embed_sync`†；测试：`tests/services/embedding/test_client_runtime.py`、`tests/services/test_account_threads.py`
  - `deeptutor/services/embedding/config.py`：`scoped_embedding_config`
  - `deeptutor/services/llm/client.py`：`get_model_func`†、`get_vision_model_func`†、`supports_multimodal_images`†；测试：`tests/services/llm/test_client.py`、`tests/services/llm/test_image_description_vision_gate.py`
  - `deeptutor/services/llm/config.py`：`initialize_environment`†；测试：`tests/services/llm/test_config_module.py`
  - `deeptutor/services/llm/image_description.py`：`supports_multimodal_images`†、`get_image_description_client`†、`image_description_limits`；测试：`tests/services/llm/test_client.py`、`tests/services/llm/test_image_description_selection.py`、`tests/services/llm/test_image_description_vision_gate.py`
  - `deeptutor/services/llm/provider_core/base.py`：`to_openai_tool_call`†、`has_tool_calls`；测试：`tests/services/llm/test_claude_code_provider.py`、`tests/services/llm/test_codebuddy_provider.py`、`tests/services/llm/test_native_web_search.py`
  - `deeptutor/services/llm/provider_core/openai_compat_provider.py`：`_coerce_dict`、`_extract_text_content`
  - `deeptutor/services/prompt/manager.py`：`reload_prompts`†；测试：`tests/core/test_prompt_manager.py`
- **`FN-06`**（18 项：8 项没有任何调用，10 项只有测试调用）
  - `deeptutor/core/errors.py`：`LLMContextError`†、`EnvironmentConfigError`†；测试：`tests/core/test_context.py`
  - `deeptutor/core/tool_protocol.py`：`ToolEventSink`
  - `deeptutor/plugins/registry.py`：`is_enabled`
  - `deeptutor/services/github_source/client.py`：`get_default_branch`
  - `deeptutor/services/mcp/catalog/models.py`：`secret_field_keys`
  - `deeptutor/services/sandbox/spec.py`：`of_argv`†；测试：`tests/services/sandbox/test_argv_exec.py`、`tests/services/sandbox/test_process_cancellation.py`、`tests/services/sandbox/test_sandbox.py`
  - `deeptutor/services/search/web_service.py`：`WebService`†；测试：`tests/services/search/test_web_service_contract.py`
  - `deeptutor/services/skill/runtime.py`：`resolve_runtime_skill`
  - `deeptutor/services/skill/service.py`：`load_always_for_context`†；测试：`tests/services/skill/test_skill_service_v2.py`
  - `deeptutor/tools/rag_tool.py`：`initialize_rag`、`delete_rag`
  - `deeptutor/utils/document_extractor.py`：`normalize_epub_archive`†；测试：`tests/utils/test_document_extractor.py`
  - `deeptutor/utils/document_validator.py`：`validate_file`
  - `deeptutor/utils/file_types.py`：`read_text_file`†、`needs_parser`†、`is_text_readable`†、`get_glob_patterns`†；测试：`tests/services/rag/test_file_routing.py`
- **`FN-07`**（6 项：4 项没有任何调用，2 项只有测试调用）
  - `deeptutor/adapters/tm_service/budget.py`：`remaining_seconds`
  - `deeptutor/api/utils/progress_broadcaster.py`：`get_connection_count`
  - `deeptutor/api/utils/task_id_manager.py`：`get_task_id`
  - `deeptutor/api/utils/task_log_stream.py`：`retained_task_count`†；测试：`tests/logging/test_task_log_stream.py`
  - `deeptutor/app/container.py`：`migrate_legacy_chat`
  - `deeptutor/services/auth.py`：`create_token`†；测试：`tests/_support/conversation_files.py`、`tests/_support/lessons.py`、`tests/_support/recognized_books.py`、`tests/access/test_library_publication.py` 等 18 个
- **`FN-09`**（3 项：2 项没有任何调用，1 项只有测试调用）
  - `deeptutor/app/facade.py`：`get_capability_contracts`、`get_capability_contract`†、`stream_turn`；测试：`tests/app/test_capability_contracts.py`
- **`FN-11`**（25 项：20 项没有任何调用，5 项只有测试调用）
  - `deeptutor/access/casdoor_grants.py`：`_same_grant`
  - `deeptutor/access/knowledge.py`：`aaccount_kb_manager`
  - `deeptutor/access/models.py`：`owner_bound_bindings`
  - `deeptutor/access/provisioning.py`：`activation_account`
  - `deeptutor/api/routers/auth.py`：`_issue_application_session`、`_require_private_frontend`、`LoginRequest`†、`DeviceLoginRequest`、`DeviceCredentialCreateRequest`、`SessionHandoffCreateRequest`、`SessionHandoffExchangeRequest`、`SessionHandoffCompleteRequest`；测试：`tests/multi_user/test_login_username_contract.py`
  - `deeptutor/multi_user/device_credentials.py`：`_hash_pairing_code`、`_charge_previous_lease`
  - `deeptutor/multi_user/knowledge_access.py`：`_resolve_default_or_name`
  - `deeptutor/multi_user/model_access.py`：`admin_catalog`†、`_profile_by_id`、`_model_by_id`；测试：`tests/multi_user/test_owner_bound_models.py`、`tests/multi_user/test_personal_codex_models.py`、`tests/multi_user/test_turn_language_scoping.py`
  - `deeptutor/multi_user/models.py`：`physical_name`
  - `deeptutor/multi_user/paths.py`：`local_admin_user`†、`ensure_user_workspace`†；测试：`tests/access/test_account.py`、`tests/multi_user/test_identity_and_paths.py`、`tests/services/workspace/test_account_and_scope_boundaries.py`
  - `deeptutor/multi_user/session_handoff.py`：`public_origin`、`consume_ticket`†、`get_session_handoff_store`、`reset_session_handoff_store_for_tests`；测试：`tests/multi_user/test_handoff_connection_lifetime.py`
- **`FN-12`**（19 项：2 项没有任何调用，17 项只有测试调用）
  - `deeptutor/services/session/deletion_outbox.py`：`deletion`†、`deleted_sessions`†；测试：`tests/api/test_chat_attachment_session.py`、`tests/services/session/test_deletion_lifecycle.py`、`tests/services/session/test_deletion_outbox.py`
  - `deeptutor/services/session/events.py`：`SessionDeletionOutbox`、`deletion`†、`deleted_sessions`†；测试：`tests/api/test_chat_attachment_session.py`、`tests/services/session/test_deletion_lifecycle.py`、`tests/services/session/test_deletion_outbox.py`
  - `deeptutor/services/session/port_adapters.py`：`get_preferences`†；测试：`tests/services/session/test_ports.py`
  - `deeptutor/services/session/ports.py`：`get_preferences`†；测试：`tests/services/session/test_ports.py`
  - `deeptutor/services/session/protocol.py`：`soft_delete_session`×2†、`delete_message`†；测试：`tests/api/test_sessions_permanent_delete.py`、`tests/api/test_ws_new_answer.py`、`tests/capabilities/test_academic_sent_files.py`、`tests/services/conversation_files/test_files_sent_in_a_message.py` 等 12 个
  - `deeptutor/services/session/sqlite_store.py`：`append_turn_events`†、`soft_delete_session`†、`delete_message`†、`get_message_path`†、`append_assessment_attempt`†、`list_assessment_attempts`†（已删除）；测试：`deeptutor/learning/tests/test_assessment.py`、`tests/agents/chat/test_user_inputs_between_steps.py`、`tests/api/test_sessions_permanent_delete.py`、`tests/api/test_sessions_trace.py` 等 22 个
  - `deeptutor/services/session/turns/lifecycle.py`：`has_live_execution`†、`has_live_executions`†、`awaiting_user_reply`；测试：`tests/app/test_turn_pages.py`、`tests/services/session/test_turn_runtime_subscribe.py`
- **`FN-13`**（2 项：1 项没有任何调用，1 项只有测试调用）
  - `deeptutor/services/session/_turn_runtime_shared.py`：`_extract_persist_user_message`（已删）、`_extract_regenerate_flag`†（已删）；测试：`tests/services/session/test_regenerate.py`
- **`FN-15`**（18 项：17 项没有任何调用，1 项只有测试调用）
  - `deeptutor/learning/application.py`：`path_transaction`
  - `deeptutor/learning/course_repository.py`：`course_for_native_path`、`course_commit_turn_update_session_courses`、`course_commit_turn_update_course_proposals`、`course_commit_turn_select_course_proposals`、`course_commit_turn_select_course_proposals_2`
  - `deeptutor/learning/db.py`：`record_migration`、`row_counts`†；测试：`tests/learning/test_learning_database.py`
  - `deeptutor/learning/path_repository.py`：`focus_apply_select_paths`、`focus_reproject_select_paths`、`focus_cursor_before_select_events`、`point_cursor_audits`、`reset_cursor_audits`
  - `deeptutor/learning/storage.py`：`_ensure_initialized`
  - `deeptutor/learning/teaching_repository.py`：`course_commit_turn_update_turn_records`、`teaching_apply_supersession_select_turn_records`、`focus_revoke_select_events`、`focus_reproject_select_events_effective`
- **`FN-16`**（21 项：3 项没有任何调用，18 项只有测试调用）
  - `deeptutor/api/routers/mastery_path.py`：`_next_step_payload`
  - `deeptutor/capabilities/mastery/tools.py`：`_normalize_difficulty`†、`_normalize_quiz_contract`†、`_shuffle_choice_options`†、`_review_scope_refusal`†；测试：`deeptutor/learning/tests/quiz_registration.py`、`tests/capabilities/test_mastery_choice_shuffle.py`
  - `deeptutor/learning/assessment.py`：`assessment_id`†；测试：`deeptutor/learning/tests/test_assessment.py`
  - `deeptutor/learning/grader.py`：`_scoring_points`†；测试：`tests/learning/test_grader.py`
  - `deeptutor/learning/scheduler.py`：`schedule_next`†、`get_due_tasks`†；测试：`deeptutor/learning/tests/test_scheduler.py`
  - `deeptutor/learning/semantic_assessment.py`：`exact_verdict`†、`fallback_reason`†；测试：`deeptutor/learning/tests/test_fill_blank.py`、`deeptutor/learning/tests/test_fill_blank_jev.py`、`tests/adapters/test_tm_practice_cards.py`、`tests/fixtures/prompt_golden/learning_semantic_judge_reason.txt` 等 6 个
  - `deeptutor/learning/service.py`：`read_point_learning_states`†、`read_point_learning_record`†、`init_modules`†、`advance_stage`、`switch_module`、`regrade_attempt`†、`grade_and_record`†、`set_pending_question`†、`clear_pending_question`†、`repair_question_semantic`†；测试：`deeptutor/learning/tests/test_fill_blank_jev.py`、`deeptutor/learning/tests/test_grading.py`、`deeptutor/learning/tests/test_guided_mastery_updates.py`、`deeptutor/learning/tests/test_mastery_state_integrity.py` 等 16 个
- **`FN-17`**（8 项：4 项没有任何调用，4 项只有测试调用）
  - `deeptutor/adapters/tm_service/snapshot.py`：`needs_replan`†；测试：`tests/adapters/test_tm_outline_snapshot.py`
  - `deeptutor/learning/move_vocab.py`：`reset_cache`†；测试：`tests/acceptance/learning_data/test_move_validation_ingest.py`、`tests/learning/test_point_learning_record.py`
  - `deeptutor/learning/outline_graph.py`：`next_needs`†；测试：`tests/adapters/test_tm_outline_snapshot.py`
  - `deeptutor/learning/topic_generation.py`：`_generated_points`
  - `deeptutor/learning/turn_focus.py`：`cursor_id`†；测试：`tests/learning/test_cursor_from_facts.py`
  - `deeptutor/learning/turn_hooks.py`：`TurnRuntimeControl`、`awaiting_user_reply`、`AcademicTurnHooks`
- **`FN-18`**（22 项：11 项没有任何调用，11 项只有测试调用）
  - `deeptutor/knowledge/add_documents.py`：`_record_page_facts`（已删）
  - `deeptutor/knowledge/indexing_run.py`：`set_candidate_storage`（已删）、`source_receipts`（已删）、`verify_sources`†（已删）；测试：`tests/knowledge/test_indexing_run.py`
  - `deeptutor/knowledge/manager.py`：`file_lock_shared`（已删）、`register_knowledge_base`†（已删）、`register_connected_entry`†（已删）、`get_images_path`（已删）、`get_content_list_path`（已删）、`get_raw_path`（已删）、`scan_linked_folder`（已删）；测试：`tests/_support/libraries.py`、`tests/acceptance/kb_record_visibility/test_kb_record_visibility.py`、`tests/acceptance/ocr_queue_visibility/test_ocr_queue_visibility.py`、`tests/access/test_library_publication.py` 等 21 个
  - `deeptutor/knowledge/progress_tracker.py`：`set_callback`†（已删）、`remove_callback`†（已删）；测试改为检查持久化进度
  - `deeptutor/services/kb_catalog/books.py`：`reset_for_tests`×3†（已删）、`document_locations`†（已删）；测试：`tests/access/test_deleted_account_data.py`、`tests/api/test_kb_catalog_search.py`、`tests/api/test_library_path_access.py`、`tests/core/test_config_manager.py` 等 13 个
  - `deeptutor/services/parsing/service.py`：`supports`†（已删）；测试：`tests/services/parsing/test_parse_service.py`
  - `deeptutor/services/parsing/types.py`：`has_structure`（已删）
  - `deeptutor/services/rag/doc_meta_page_count.py`：`pdf_count`（已删）
  - `deeptutor/services/rag/service.py`：`smart_retrieve`†（已删，连同只被它用的 `smart_retriever.py`）、`has_provider`†（已删）；测试：`tests/services/rag/test_rag_pipelines.py`、`tests/tools/test_rag_tool.py`
- **`FN-21`**（14 项：5 项没有任何调用，9 项只有测试调用）
  - `deeptutor/services/ocr_incremental/clock.py`：`SimClock`†（已移入测试支持）、`advance`†（已移入测试支持）；测试：`tests/_support/timing.py`、`tests/acceptance/bib_writeback/test_bib_writeback.py`、`tests/adapters/test_tm_library_scans.py`、`tests/runtime/coordination/test_lease_heartbeat.py` 等 28 个
  - `deeptutor/services/ocr_incremental/dedupe.py`：`register_duplicate`†（已删）；测试：`tests/acceptance/ocr_engine_chain/test_ocr_engine_chain.py`、`tests/services/ocr_incremental/test_upload_refs_compat.py`
  - `deeptutor/services/ocr_incremental/plan_update.py`：`remove_documents`（已删）
  - `deeptutor/services/ocr_incremental/runner.py`：`BatchStopped`（已删）
  - `deeptutor/services/ocr_incremental/service.py`：`reset_for_tests`†（已删）；测试：`tests/access/test_deleted_account_data.py`、`tests/api/test_kb_catalog_search.py`、`tests/core/test_config_manager.py`、`tests/multi_user/test_kb_catalog_api.py` 等 11 个
  - `deeptutor/services/ocr_incremental/translations.py`：`compare_named`†（已删）；测试：`tests/acceptance/incremental_upload/test_incremental_upload.py`
  - `deeptutor/services/rag/source_pages.py`：`_is_page_furniture`（已删）
  - `deeptutor/services/rag/tm_blocks/ocr_adapters.py`：`known_filenames`（已删）、`ordered_filenames`†（已删；测试辅助现用 `engine_order`）；测试：`tests/adapters/retrieval_fallback_support.py`、`tests/services/rag/tm_blocks/test_ocr_adapters.py`
  - `deeptutor/services/rag/tm_blocks/page_alignment.py`：`build_pages`（已删）
  - `deeptutor/services/rag/visual_assets.py`：`collect_visual_assets`†（已删）、`_slim_index`†（已删）；测试：`tests/_support/libraries.py`、`tests/acceptance/ocr_vendor_schema/test_ocr_vendor_schema.py`、`tests/services/rag/test_reader_webp_crops.py`、`tests/services/rag/test_source_visual_grounding.py` 等 9 个
  - `deeptutor/services/rag/visual_coverage.py`：`record_coverage`†（暂留：仅测试调用，但写入的 coverage 报告由读取功能依赖，待确认产品接线）；测试：`tests/services/rag/test_source_visual_grounding.py`
- **`FN-22`**（7 项：3 项没有任何调用，4 项只有测试调用）
  - `deeptutor/services/rag/book_meta.py`：`find_isbns`†、`find_dois`†、`clean_filename_extra`†、`classify_document`†；测试：`tests/acceptance/book_meta_candidates/test_book_meta_candidates.py`、`tests/services/rag/test_book_meta.py`
  - `deeptutor/services/rag/book_meta_lookup.py`：`_isbn10_form`
  - `deeptutor/services/rag/book_meta_merge.py`：`_clean_ol_authors`、`apply_overrides`†；测试：`tests/acceptance/book_meta_merge/test_book_meta_merge.py`、`tests/services/rag/test_book_meta_merge.py`
- **`FN-23`**（2 项：0 项没有任何调用，2 项只有测试调用）
  - `deeptutor/services/ocr/interface.py`：`recognize`†；测试：`tests/adapters/test_tm_library_damaged_records.py`、`tests/adapters/test_tm_library_scans.py`、`tests/services/test_ocr_attachment_provider.py`
  - `deeptutor/services/ocr/provider.py`：`recognize`†；测试：`tests/adapters/test_tm_library_damaged_records.py`、`tests/adapters/test_tm_library_scans.py`、`tests/services/test_ocr_attachment_provider.py`
- **`FN-24`**（25 项：14 项没有任何调用，11 项只有测试调用）
  - `tutor/plugin/teaching_pipe.py`：`UserValves`、`_key_for`、`_gen`†、`_gen_for_model`、`_apply_gen_responses`、`_apply_gen_chatc`、`_uid_of`、`_course_from_label`、`_sysone_cfg`；测试：`tutor/tests/unit/test_default_writer_registry.py`
  - `tutor/plugin/tm/infra/journal.py`：`seed_file`
  - `tutor/plugin/tm/services/blueprint.py`：`is_object`、`object_goal`
  - `tutor/plugin/tm/services/conversation_context.py`：`attach_session_context`†、`recent_pairs`†；测试：`tutor/tests/unit/test_math_delimiter_repair.py`、`tutor/tests/unit/test_session_context.py`
  - `tutor/plugin/tm/services/course_source.py`：`course_key`†；测试：`tutor/tests/unit/test_service_course_block.py`
  - `tutor/plugin/tm/services/learning_moves.py`：`emit_planned`
  - `tutor/plugin/tm/services/notation.py`：`scope_of`†、`ids_for`†、`areas_for`†；测试：`tutor/tests/unit/test_global_notation.py`
  - `tutor/plugin/tm/services/notation_first_use.py`：`drop_known`
  - `tutor/plugin/tm/services/turn_boundary.py`：`prepare_turn`†、`retrieval_request`†、`academic_outputs`†；测试：`tests/contracts/retrieval_v3_examples.py`、`tests/contracts/test_retrieval_v3_contract.py`、`tutor/tests/unit/test_turn_boundary.py`
  - `tutor/plugin/tm/services/turn_model.py`：`RequestForm`、`reserved_requests`†；测试：`tutor/tests/unit/test_turn_boundary.py`
- **`FN-25`**（2 项：0 项没有任何调用，2 项只有测试调用）
  - `tutor/plugin/tm/host/ports.py`：`learning_record`†；测试：`tests/adapters/test_tm_learning_record.py`、`tests/contracts/learning_draft_examples.py`、`tests/contracts/test_about_me_v1_contract.py`、`tests/contracts/test_learning_draft_contract.py` 等 6 个
  - `tutor/service/tm_service/bridge.py`：`learning_record`†；测试：`tests/adapters/test_tm_learning_record.py`、`tests/contracts/learning_draft_examples.py`、`tests/contracts/test_about_me_v1_contract.py`、`tests/contracts/test_learning_draft_contract.py` 等 6 个
- **`FN-26`**（3 项：0 项没有任何调用，3 项只有测试调用）
  - `tutor/plugin/tm/infra/model_gateway.py`：`stream_timeout_log_fields`†（已删除）、`take_snapshot_mismatches`†（已删除）、`last_usage`†（已删除）；测试：`tutor/tests/unit/test_gateway_first_token_timeout.py`、`tutor/tests/unit/test_math_log.py`、`tutor/tests/unit/test_truncated_writer_body.py`
- **`PY-14`**（1 项：0 项没有任何调用，1 项只有测试调用）
  - `deeptutor/services/model_selection/reasoning.py`：`supported_reasoning_efforts`†；测试：`tests/services/llm/test_minimax_current_models.py`、`tests/services/model_selection/test_llm_selection.py`

#### F.2 排除的假阳性（vulture 73 项，deptry 9 项）

这些是业务在用、只是静态引用查不到的，不列入清理：

- **框架按方法名或注册回调（25 项）：** `HTMLParser` 的 `handle_*`（`deeptutor/services/rag/reflow_pages.py` 4 个、`rag/tm_blocks/table_markdown.py` 2 个、`deeptutor/utils/document_extractor.py` 1 个、`rag/pipelines/kiwix/client.py` 1 个）；`BaseHTTPRequestHandler` 的 `do_GET`、`do_POST`、`log_message`（`deeptutor/services/sandbox/runner/server.py`，文件已在入口清单）；`urllib` 处理器的 `redirect_request`、`http_open`、`https_open`（`deeptutor/services/ocr_incremental/cloud_http.py`）；枚举的 `_missing_`（`deeptutor/learning/models.py` 3 个）；pytest 自动夹具 `_loopback_only`（`tutor/gates/` 下 3 个 `conftest.py`；`[tool.vulture]` 的 `exclude` 写的是 `tutor/gates/*`，没有排掉更深一层的文件）；`@atexit.register` 注册的 `_atexit_cleanup`（`deeptutor/services/subagent/opencode_server.py`，随 `RET-01` 退场）；MCP SDK `TokenStorage` 回调 `get_tokens`、`set_tokens`、`get_client_info`、`set_client_info`（`deeptutor/services/mcp/oauth.py` 的 `OwnerTokenStorage`，由 `OAuthClientProvider(storage=...)` 调用）。
- **按名字分派（19 项）：** `deeptutor/capabilities/academic/export/latex_omml.py` 的 `_do_*`，由 `getattr(self, f"_do_{plain}")` 调用。
- **插件和模块清单注册（24 项）：** `deeptutor/modules/manifests/*.json` 里 `class_path`、`start`、`stop` 指向的 `ChatCapability`、`DeepResearchCapability`、`PreprintTool`、`ResearchAuditTool`、`ResearchLiteratureTool`、`CronTool`（随 `RET-05`）、`knowledge/module_service.py` 的 `start_github_sync` 和 `stop_github_sync`、`services/cron/module_service.py` 的 `start_cron` 和 `stop_cron`（随 `RET-05`）；用 `@register_provider` 注册的 14 个搜索供应商类（`deeptutor/services/search/providers/`）。
- **按字符串路径交给子进程（1 项）：** `deeptutor/services/ocr/prepare.py` 的 `prepare_document`，`ocr/provider.py` 以 `"deeptutor.services.ocr.prepare:prepare_document"` 交给子进程运行。
- **运维命令和镜像构建调用（4 项）：** `deeptutor/adapters/tm_service/session_source_v2_contract.py` 的 `build_draft_schema_documents`（文件已在入口清单，调用方 `scripts/export_contracts.py`）；`deeptutor/api/router_loader.py` 的 `unindexed_modules`、`render_index`（`scripts/build_router_index.py`，见[本机开发](development.md)，CI 用 `--check` 跑）；`deeptutor/services/setup/data_volume.py` 的 `check_container_data_volume`（`Dockerfile` 里调用）。后两处还没登记进[入口清单](../scripts/checks/entrypoints.toml)，有人改到这几行时死代码检查会报，应补登记。
- **deptry 报的依赖：** `python-multipart`（FastAPI 解析表单时按需导入）；`uvloop`、`httptools`、`websockets`（uvicorn 运行时按需加载）；`tzdata`（`zoneinfo` 的时区数据）；`pywin32`（只在 Windows 上装）；`pdfplumber`、`reportlab`（沙盒镜像 `Dockerfile.runner` 给学生代码用）。`deepseek_harness`（导入了没声明）在 `deeptutor/services/subagent/`，随 `RET-01`。“只靠别的包间接装上”的一类不是死代码，不列。

#### F.3 已归入已有条目或资料库检索服务任务单的项（47 项）

这些不另列行，由括号里的条目或[资料库检索服务清单](tasks/library-search-service.md)的对应行一起处理：

- 转为业务问题任务单的任务（让普通检索返回图）：`deeptutor/tools/builtin/__init__.py` 里 `RAGTool` 普通检索之后的 `visual_sources` 分支和 `_rag_visual_model_message`。普通检索的结果现在不带图的编号，这段走不到；项目负责人定了普通检索也要返回检索到的图，所以不按死代码删。编号 `FN-10` 空着不再用。

- 随 `LSS-04`、`LSS-07`（2 项）：`deeptutor/services/rag/pipelines/library_search/pipeline.py` 的 `_concept_trace`、`deeptutor/services/rag/pipelines/library_search/pipeline.py` 的 `_generation_from_query_sources`
- 随 `LSS-04`、`LSS-19`（1 项）：`deeptutor/services/rag/pipelines/library_search/fulltext_index/bm25_cache.py` 的 `_postings`
- 随 `LSS-06`、`LSS-19`（1 项）：`deeptutor/services/rag/hybrid/index.py` 的 `build_index`
- 随 `LSS-07`（3 项）：`deeptutor/services/rag/pipelines/library_search/book_catalog.py` 的 `_catalog_is_trustworthy`、`deeptutor/services/rag/pipelines/library_search/book_catalog.py` 的 `_resource_doc_weights`、`deeptutor/services/rag/pipelines/library_search/position.py` 的 `is_start`
- 随 `PY-06`（2 项）：`deeptutor/services/session/attachment_parsing.py` 的 `parse_chat_pdf_attachments`、`deeptutor/services/session/conversation_cleanup.py` 的 `ConversationCleanup`
- 随 `RET-02`（1 项）：`deeptutor/services/workspace/service.py` 的 `list_entries`（`file_library.py` 的 `_run_migrations`、`hard_delete_file` 已随模块删除）
- 随 `RET-03`（4 项）：`deeptutor/capabilities/marginnote4/store.py` 的 `get_cursor`、`deeptutor/capabilities/marginnote4/tools.py` 的 `_clear_store_cache`、`deeptutor/services/rag/pipelines/ima/notes.py` 的 `list_notebooks`、`deeptutor/services/rag/pipelines/kiwix/client.py` 的 `read_article`
- 随 `RET-04`（13 项）：`deeptutor/learning/qbank/practice.py` 的 `QuestionBankPicker`、`deeptutor/learning/qbank/practice.py` 的 `done_ids_async`、`deeptutor/learning/qbank/practice.py` 的 `pick_async`、`deeptutor/learning/qbank/store.py` 的 `mark_stale`、`deeptutor/learning/qbank/store.py` 的 `media_root`、`deeptutor/learning/qbank/store.py` 的 `replace_media`、`deeptutor/learning/qbank/store.py` 的 `replace_topics`、`deeptutor/learning/qbank/store.py` 的 `set_chapter_spans`、`deeptutor/learning/qbank/store.py` 的 `source_item_states`、`deeptutor/learning/qbank/store.py` 的 `upsert_batch`、`deeptutor/services/session/sqlite_store.py` 的 `ensure_notebook_session`、`deeptutor/services/session/sqlite_store.py` 的 `find_notebook_entry`、`deeptutor/services/session/sqlite_store.py` 的 `get_entry_categories`
- 随 `RET-05`（3 项）：`deeptutor/services/calendar/recurrence.py` 的 `api_end`、`deeptutor/services/calendar/recurrence.py` 的 `api_start`、`deeptutor/services/cron/service.py` 的 `remove_owner_jobs`
- 随 `RET-06`（2 项）：`deeptutor/visualizers/protocol.py` 的 `serialize_payload`、`deeptutor/visualizers/registry.py` 的 `prompt_catalog`
- 随 `RET-08`（2 项）：`deeptutor/services/codex_auth/storage.py` 的 `save_catalog_cache`、`deeptutor/services/llm/provider_core/github_copilot_provider.py` 的 `validate_github_copilot_model`
- 随 `SCR-02`（4 项）：`deeptutor/access/provisioning.py` 的 `configure_model`（保留，`casdoor_configure_model.py` 仍调用）、`deeptutor/learning/application.py` 的 `migrate_point_learning_records`（已删除）、`deeptutor/learning/application.py` 的 `point_migration_applied`（已删除）、`deeptutor/services/session/ports.py` 的 `shared_admin_migration_readers`（0 调用，待账号与会话上下文 PR 删除）
- 随 `SCR-02`、`LSS-08`（1 项）：`deeptutor/knowledge/initializer.py` 的 `initialize_knowledge_base`（已删除）
- 随 `SCR-03`（6 项）：`deeptutor/services/ocr_incremental/service.py` 的 `preview_deleted_materials`、`deeptutor/services/rag/book_meta_lookup.py` 的 `lookup_all`、`deeptutor/services/rag/book_meta_lookup.py` 的 `plan_lookups`、`deeptutor/services/rag/book_meta_merge.py` 的 `classify_duplicate_groups`、`deeptutor/services/rag/book_meta_merge.py` 的 `esc`、`deeptutor/services/rag/book_meta_publish.py` 的 `match_documents`

#### F.4 周报里没有列进本清单的部分

- **业务代码到不了的模块（37 个）：** 25 个已按表 1 删掉；`page_count_backfill.py`（`PY-07`），`attachment_parsing.py`、`conversation_cleanup.py`（`PY-06`，其中 `ConversationCleanup.abandon_turn_cards` 也在这一项里），`learning/qbank/practice.py`、`service.py`（`RET-04`）已有条目；新增的是 `PY-12`、`PY-13`（3 个文件）、`PY-14`。
- **vulture 的未用变量和属性（594、112）：** 模型和数据类的字段按名字读，工具认不出，检查本身也不收这两类。
- **重复代码（`web/` 113 处，后端 30 处）：** 不是没人调用，要逐对判断哪份是正本、调用方改到哪份，另开一张单处理；落在表 5 要退场的子系统里的，随该子系统删掉。
- **knip 的未用导出和类型（466、710）：** 导出了但别的文件不用，不等于代码没人调用；前端门禁已拦新增，存量另议。
- **ruff 的 `ARG`、`C901`：** 不是死代码。`ERA001` 报的 6 处都是说明格式的注释，不是注释掉的代码。
