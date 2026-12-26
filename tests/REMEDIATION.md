# 单元测试治理与修复清单

本文件记录对 `gradus` 仓库现有单元测试的全量静态审计结果与协作修复计划，用于指导团队暂停新功能开发期间集中清理、重写与补齐单元测试。

- 质量基准：[测试怎么写](../docs/rules/testing.md)
- 上下文归属与单 PR 边界：[contexts.yml](../contexts.yml)、[怎么协作、怎么做决定](../docs/rules/working-together.md)

## 协作方式与认领规则

1. **按上下文分块认领**：在对应行的 `认领人` 列填入负责人，并将 `状态` 从 `待认领` 改为 `进行中`。每个修复 PR 只改一个上下文（遵守 `scripts/checks/context_scope.py` 检查；跨上下文的 CI/公共基础设施改动单独建 PR 或按规则打「跨上下文」标签）。
2. **以行为证据为完成标准**：删除纯源码文本匹配、拆分巨型或过度 mock 的测试、替换宽泛异常捕获后，必须用受影响模块的实际测试验证；不以单纯堆高覆盖率数字或保留“假绿”测试为目标。
3. **随手更新本表**：每完成一项，在同一个 PR 中将该行 `状态` 更新为 `已完成`（或移除已彻底清理的明细），并附上实际运行的验证命令。
4. **CI 门禁说明**：当前 `origin/main` 已合入 [测试怎么写](../docs/rules/testing.md)，但截至本表建立时，`.github/workflows/ci.yml`、`pyproject.toml`、`web/package.json` 及 `web/vitest.config.mts` 中尚未落盘动态行/分支覆盖率阈值配置；本表中的问题清单基于全仓 AST/导入图静态可达性扫描与代码规范核查得出，待覆盖率门禁落地后需结合动态覆盖率报告进一步核对 `ADD-*` 项的精确缺口。

## 全仓单元测试基线概览

| 范围 | 生产代码规模（不含 `__init__` / 生成物） | 单元测试规模 | Test:Code LOC | 来源分布（vs 上游 `deeptutor-v1.7.1`） | 静态可达性与结构性现状 |
|---|---:|---|---:|---|---|
| 后端 `deeptutor/` | 963 文件 / 266,360 LOC | 1,076 文件 / 12,847 用例 / 258,145 LOC | 0.97x | 新增 478、修改 330、未动 277 | 直接导入 89.2% 文件（96.3% LOC）；传递可达 98.4% 文件（99.5% LOC）；15 文件（1,451 LOC）静态 0 触达 |
| 工具脚本 `scripts/` | 65 文件 / 12,815 LOC | 归入 `tests/scripts/` 等目录 | — | 见后端统计 | 直接导入 61.5% 文件；传递可达 66.2% 文件；22 文件（2,911 LOC，22.7%）静态 0 触达 |
| 讲解服务 `tutor/` | 85 文件 / 20,334 LOC | 128 文件 + 6 冻结 gate / 1,663 用例 / 21,975 LOC | 1.08x | 全量新增（128 + 6） | `service/` 与 `plugin/` 核心均有单测/集成覆盖，仅少数外围脚本与配置辅助未触达 |
| 前端 `web/` | 999 文件 / 163,673 LOC（另 62 转发 shim） | Vitest 351 文件 (2,436 用例)<br>Node 183 文件 (1,215 用例)<br>Playwright 12 文件 (49 用例，CI 未跑) | 0.56x | 新增 253（含 Vitest 205 / Node 43 / PW 5）、修改 196、未动 127 | 直接单测导入 56.0% 文件（70.9% LOC）；传递可达 89.6% 文件；104 文件（10,303 LOC）0 触达；`web/core/`（72 文件）直接单测率仅 29.2% |
| 引擎包 `packages/chat-engine/` | 23 文件 / 3,158 LOC | 5 文件 / 57 用例 / 1,726 LOC | 0.55x | 上游未动 4、修改 1 | 3 文件（280 LOC，含 `src/transport/stdio.ts`）无直接单测 |
| 部署桥接 `deploy/tm-searxng/bridge/` | 1 服务模块 | 1 文件 / 5 用例 / 229 LOC | — | 新增 1 | `test_bridge.py` 位于 `testpaths` 之外，CI 从未执行 |

---

## 表 1：CI 静默跳过、孤立测试与门禁缺口

此类问题导致测试虽然存在，但在每次 CI 中实际跳过或根本未进入执行列表。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 违反规范条款 | 现状与具体问题 | 处置方式 | 修复验收标准 | 优先级 | 状态 | 认领人 |
|---|---|---|---|---|---|---|---|---|---|---|
| `CI-01` | 共享服务 / 运行时 | `tests/runtime/test_native_engine.py`（12 用例）、`tests/runtime/test_ts_engine.py`（8 用例） | 上游修改 | 默认离线测试中标记前置条件需受控可见，不得静默长期跳过 | 两文件均在模块级 `pytestmark = pytest.mark.skipif(...)` 检查 `node` 与 `packages/chat-engine/dist/src/transport/stdio.js`；`backend` CI job 不安装 Node 也不构建 `chat-engine`，`chat-engine` job 不运行 Python，导致跨语言桥接测试在 CI 中 100% 静默跳过 | 接入 CI | 在 CI 中增加桥接 job（或前置构建 `packages/chat-engine` 后运行上述 20 个用例），日志中确认 20 个用例实际执行且非 `SKIPPED` | P0 | 待认领 | |
| `CI-02` | 共享服务 / API | `tests/api/test_security_guard.py`（21/25 用例带 `@requires_guard`） | 新增 | 关键安全检查与边界应在 CI 中得到有效验证 | CI 未安装 `requirements/guard.txt` 中的 `fastapi-guard`，导致限流、封禁与 CORS 协同测试在 CI 中大部分静默跳过 | 接入 CI | 在 CI 安装 `requirements/guard.txt` 或单设 job 运行 `tests/api/test_security_guard.py`，确保 25 个用例全部执行 | P0 | 待认领 | |
| `CI-03` | 证据 / RAG | `tests/services/rag/test_lightrag_ingress.py`、`test_lightrag_pipeline.py`、`test_lightrag_settings_wiring.py`、`test_lightrag_embedding_compatibility.py` | 新增/修改 | 不得保留长期无人执行的跳过分支或死模块 | `backend` CI job 未安装 `lightrag-hku`，上述 4 文件中 20+ 用例及整模块测试在 CI 跳过 | 核查并接入 CI 或清理 | 若 LightRAG 仍为支持的可选能力，则在 CI 补齐依赖执行；若已不再维护，则评估整体下线 | P1 | 待认领 | |
| `CI-04` | 共享服务 / 运行时 | `tests/runtime/coordination/test_redis_integration.py`（3 用例）、`test_redis_stress.py`（1 用例） | 新增 | 需明确标记并在 CI 验证分布式协调约定 | CI 未启动 Redis 服务，`DEEPTUTOR_TEST_REDIS_URL` 为空导致协调/压测全部跳过 | 接入 CI | 在 CI 中为带 `redis_integration` 标记的测试增加 Redis service container job 并稳定跑通 | P1 | 待认领 | |
| `CI-05` | 证据 / 共享服务 | `.github/scripts/backend-tests.sh` 中的 `--deselect`（2 用例）与 `--ignore`（1 文件） | 新增 | 每个测试独立准备合成数据与临时状态，不依赖本机配置与数据 | `test_api_lists_and_reads_per_file_status_with_kb_scope` 与 `test_review_api_lists_and_applies_the_three_actions` 因依赖本机设置和数据长期被 `--deselect` | 修复并恢复执行 | 将该 2 个 OCR 验收用例改造为使用 `tmp_path` 与合成夹具完全离线运行，从 `backend-tests.sh` 移除 `--deselect`；`test_prompt_cache.py` 继续保留付费隔离 | P1 | 待认领 | |
| `CI-06` | 共享服务 / 部署 | `deploy/tm-searxng/bridge/tests/test_bridge.py`（5 用例，229 LOC） | 新增 | 纳入版本库的测试应随 CI 运行 | 该测试位于 `pyproject.toml` 的 `testpaths` 之外，`.github/workflows/ci.yml` 中没有任何 job 执行它 | 接入 CI | 将其纳入 `ci.yml`（例如相关路径变动或 `backend` 测试步骤），确保 5 个桥接用例在 CI 运行 | P1 | 待认领 | |
| `CI-07` | 用户界面 / CI 全局 | `web/tests/**/*.audit.ts`（12 Playwright 文件，49 用例）与 CI `pytest` 跳过汇报 | 混合 | 跳过项必须显式可见；关键用户流需有自动化验证 | 12 个 Playwright 文件（含 `e2e/turn-lifecycle.audit.ts`、`e2e/multi-worker-turns.audit.ts`）未在 CI 执行；`pytest -q` 未输出跳过汇总且覆盖率配置尚未落盘 | 接入 CI / 完善门禁 | 为关键端到端用例配置可运行的 CI 触发方案；在 CI 的 `pytest` 命令开启 `-rs` 显式列出跳过项，并完成前后端 coverage 报告与阈值门禁落地 | P0 | 待认领 | |

---

## 表 2：纯源码正则检查、假集成测试与历史遗留守卫（优先删除或重写）

此类测试不导入也不执行生产代码，仅通过 `fs.readFileSync()` / `Path.read_text()` 对源码文本做正则匹配，极易出现“源码微调即误报”或“功能已坏仍全绿”的假阳性/假覆盖。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 违反规范条款 | 现状与具体问题 | 处置方式 | 修复验收标准 | 优先级 | 状态 | 认领人 |
|---|---|---|---|---|---|---|---|---|---|---|
| `DEL-01` | 用户界面 | `web/tests/starters-removed.spec.tsx`（85L）、`tailwind-migration.spec.tsx`（256L）、`removed-learning-routes.test.ts`（73L）、`no-unified-chat-context.test.ts`（38L）、`no-v1-chat-surface.test.ts`（76L） | 新增/修改 | 不以源码文本存在与否替代行为验证；历史删除守卫随时间演进即成噪声 | 仅断言旧文件不存在或源码不含特定标识符；其中部分重定向路由（如 `removed-learning-routes.test.ts`）如属现行契约，应测真实路由行为而非读取 `next.config.js` 文本 | 删除（路由重定向保留行为测试） | 删除历史清理类源码扫描文件；若仍有外部旧 URL 重定向需求，改为用 HTTP/路由逻辑测实际重定向响应 | P0 | 待认领 | |
| `DEL-02` | 用户界面 | `web/tests/integration/chat-workspace.spec.tsx`（25L）、`web/tests/integration/co-writer-workspace.spec.tsx`（23L） | 上游修改 | 集成测试必须走真实渲染或公开入口；不得名不副实 | 放在 `tests/integration/` 且后缀为 `.spec.tsx`，但既不挂载 React 组件也不导入应用模块，全篇仅靠 `fs.readFileSync` 正则匹配路由文件源码 | 删除或重写 | 若仅约束组件导入边界，移入 `.dependency-cruiser.cjs` / ESLint 并删除测试；若需验证工作区挂载行为，重写为 `@testing-library/react` 真实渲染测试 | P0 | 待认领 | |
| `DEL-03` | 用户界面 | 18 个面向组件/业务源码文本的纯正则 `web/tests/*.test.ts`（详见附录 A） | 新增/修改 | 断言用户可见结果，不锁定内部源码文本与实现步骤 | 不导入任何 `@/` 模块，直接正则扫描 `.tsx/.ts` 源码（如 `chat-provider-topology.test.ts`、`chat-resend-failed-turn.test.ts`、`admin-user-batches.test.ts`、`quiz-autoscroll.test.ts` 等），重构组件命名或拆分文件即误挂 | 删除或重写为行为测试 | 逐个甄别：纯实现耦合检查直接删除；代表真实交互或接口边界的改写为 Vitest 组件渲染测试或 `web/core/` 行为单测（CSS 令牌/i18n/生成契约一致性文件可保留或迁入专项静态检查脚本） | P0 | 待认领 | |
| `DEL-04` | 用户界面 | 24 个“导入代码 + 混杂 `readFileSync` 源码正则”的测试（8 个 `.spec.ts(x)` + 16 个 `.test.ts`，详见附录 B，如 `web/tests/admin-user-grants.test.ts`） | 新增/修改 | 单元测试只验证输入输出与公开契约，不夹带源码字符串扫描 | 在正常单测中混入对 `.tsx/.ts` 源码的正则断言，导致行为测试和源码文本强耦合 | 修复（剥离源码扫描） | 删除所有针对 `.ts/.tsx` 源码的 `readFileSync` 正则断言；若所测界面行为缺失组件测试，则在对应的 `.spec.tsx` 中补齐真实渲染断言 | P1 | 待认领 | |
| `DEL-05` | 共享服务 / 学务 | `tests/services/test_starters_removed.py`（54L）、`tests/services/test_ask_hint_removed.py`（24L） | 新增 | 不为已彻底删除的历史功能保留无行为风险的模块不存在性守卫 | 仅用 `importlib.util.find_spec(...) is None` 和读取 `mastery.json` 文本来确认旧功能已删除。注：`test_starters_removed.py` 中的 `test_legacy_starter_customization_is_dropped_on_read` 验证了旧配置反序列化兼容，属于有效行为 | 删减并迁移 | 删除 `find_spec` 与清单字符串 grep 用例及 `test_ask_hint_removed.py`；将 `test_legacy_starter_customization_is_dropped_on_read` 迁入 `tests/api/test_settings_router.py` 或配置相关测试后删除原文件 | P1 | 待认领 | |
| `DEL-06` | 学务 / 共享服务 | `tests/acceptance/course_draft/test_course_draft_i18n.py`（48L）、`tests/acceptance/course_topics/test_course_topics_scope.py`（30L）、以及 `deeptutor/services/doctor.py`（520L） | 新增/上游 | 验收测试测真实功能流程而非源码文本/AST 规则；死代码应清理而非补测试 | 前两文件不调用业务入口而直接读取源码文本做静态规则检查；`deeptutor/services/doctor.py` 经全局扫描生产代码与测试均 0 引用（疑似上游遗留死代码） | 迁移或删除 | 将 `course_draft_i18n` / `course_topics_scope` 的静态检查迁入 `tests/checks/` 或删除；确认 `doctor.py` 无 CLI/外部入口需求后直接移除 | P2 | 待认领 | |

---

## 表 3：现有测试质量缺陷修复（过度 Mock、巨型测试、宽泛异常、私有符号耦合）

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 违反规范条款 | 现状与具体问题 | 处置方式 | 修复验收标准 | 优先级 | 状态 | 认领人 |
|---|---|---|---|---|---|---|---|---|---|---|
| `FIX-01` | 用户界面 | 55 个含 `>=5` 次 `vi.mock()` 的 Vitest 文件（重点：`web/tests/chat/ChatWorkspace.learning-mode.spec.tsx` 29 次、`ChatWorkspace.smoke.spec.tsx` 24 次、`user-settings-page.spec.tsx` 19 次、`tm-new-course-dialog.spec.tsx` 14 次、`tm-chat-page.spec.tsx` 12 次等） | 新增 33、修改 19、未动 3 | 只替换边界依赖；避免用大量 mock 拼凑未真实发生的端到端流程 | 一个组件测试替换十余乃至近三十个内部 Hook/子组件/状态模块，实际在测试“mock 拼装脚本”而非真实组件协作 | 重写 / 拆分 | 将状态流转与协议拼装逻辑下沉为 `web/core/` 无 mock 单元测试；页面级测试只保留对网络 (`fetch`/WS)、`next/navigation` 等外部边界的替身，`vi.mock` 控制在外部边界内 | P0 | 待认领 | |
| `FIX-02` | 证据 / 账号与会话 / 学务 / 共享服务 | 46 个含 `>=20` 次 `patch`/`monkeypatch` 的后端测试及 8 个含 `>=120L` 巨型函数的测试（重点：`tests/api/test_knowledge_router.py` 175 patches/2907L、`tests/agents/chat/test_agent_loop.py` 170 patches/3417L、`tests/api/test_unified_ws_turn_runtime.py` 91 patches/含 204L 函数、`tests/api/test_settings_router.py` 70 patches、`tests/learning/test_point_learning_record.py` 52 patches/含 158L 函数等） | 新增 25、修改 17、未动 4 | 优先调用真实被测逻辑；拆分无关场景，失败信息应能直接定位条件与行为 | 大量使用内部函数打桩与百行以上单函数塞入多段流程，一处内部重构引发大面积脆弱失败，且覆盖了真实存储与协同路径的缺陷 | 重构 / 拆分 | 优先使用 `tmp_path`、内存/临时 SQLite 与外部 HTTP/模型边界替身替代内部方法 patch；将 120L+ 巨型测试拆为职责单一的独立场景用例 | P1 | 待认领 | |
| `FIX-03` | 跨上下文（主要：证据 / 共享服务 / 学务 / 讲解） | 18 个使用 `pytest.raises(Exception)` 或 `BaseException` 的文件（新增 12、修改 2、未动 4，全清单见附录 C，重点：`tests/services/search/test_default_search_chain.py` 7 处、`tests/contracts/test_consumer_contracts.py` 4 处、`tests/services/rag/test_weknora_pipeline.py` 4 处、`tests/acceptance/figure_selection/test_figure_selection.py` 3 处） | 新增为主 | 预期错误不能被宽泛的 `pytest.raises(Exception)` 接住，必须检查具体异常类型与错误信息 | 被测代码即便因 `AttributeError` / `TypeError` 等非预期 bug 崩溃，测试仍会误判通过 | 修复 | 全部替换为精确异常类（如 `ValueError`、`ValidationError`、`BridgeError`、`SearchChainError` 等）并校验 `match=` 或错误字段 | P0 | 待认领 | |
| `FIX-04` | 用户界面 | 5 个使用裸 `.toThrow()` 的 Vitest 文件：`web/lib/reader/existing-api.spec.ts`（2 处）、`web/tests/chapter-practice.spec.ts`、`web/tests/knowledge-create-progress.spec.tsx`（2 处）、`web/tests/latex-inline-tag.spec.ts`、`web/tests/try-again.spec.ts` | 新增 4、修改 1 | 测试异常时必须明确检查异常类型与有意义的错误内容 | 裸 `.toThrow()` 会接住任何运行时意外抛错（如 `ReferenceError` / `TypeError`） | 修复 | 全部改为 `.toThrow(SpecificError)` 或 `.toThrow(/期望错误关键字/)` 并核对错误属性 | P0 | 待认领 | |
| `FIX-05` | 账号与会话 / 证据 / 共享服务 | 22 个重度导入 `>=3` 个 `_private` 符号的后端测试（全清单见附录 D，重点：`tests/services/session/test_turn_runtime.py` 13 个、`tests/services/workspace/test_data_migration.py` 11 个、`tests/services/rag/test_attachment_library.py` 6 个、`tests/services/session/test_persistence_emphasis_insertions.py` 6 个） | 新增 9、修改 9、未动 4 | 公开接口测调用方可见约定与边界；私有辅助函数不要求逐个对应测试 | 测试直接绑定大量内部私有函数与常量签名，阻碍模块内重构且无法证明公开入口行为正确 | 重构 | 收敛到公开接口的行为与边界对照测试；若某辅助函数确属复杂独立纯算法（如排版修复），将其提升为明确的模块公开函数后再测 | P2 | 待认领 | |
| `FIX-06` | 账号与会话 / 证据 / 共享服务 | 仅断言 mock 被调用而未测可见结果的用例：`tests/services/session/test_context_builder.py`（`test_backoff_is_per_session`）、`tests/services/rag/test_graphrag_completion_adapter.py`（`test_probe_completion_uses_same_reasoning_options_as_persisted_settings`）；以及弱类型/空值断言：`tests/services/llm/test_error_mapping.py` 等 | 上游为主 | 只验证内部 mock 被访问或只断言非空/类型不算充分行为证据 | 部分用例仅验证 `assert_called_*` 或仅断言 `isinstance(...)` 而不校验映射后的错误信息、上下文截断结果或状态变化 | 修复 | 补齐调用方可见输出/请求载荷/异常内容断言，删除无关内部调用顺序约束 | P2 | 待认领 | |
| `FIX-07` | 用户界面 | 29 个 `>=600L` 超大前端测试文件（全清单见附录 E，重点：`web/tests/reader-minimal.spec.tsx` 1960L、`web/tests/core/turn-flow.test.ts` 1730L、`web/tests/chat-failed-submission-recovery.spec.tsx` 1692L、`web/tests/knowledge-route.spec.tsx` 1495L、`web/tests/chat/workspace-session-switch.spec.tsx` 1411L、`web/tests/knowledge-ocr-queue.spec.tsx` 1320L、`web/tests/citation-links.spec.tsx` 1299L） | 新增 23、修改 6 | 拆分彼此无关的场景，失败能快速定位到条件与行为 | 单文件上千行混杂几十个不相关前置状态与大量脚手架，维护成本高、定位困难 | 拆分 | 按业务子域/独立场景拆分为中小文件（建议单文件控制在 400–500 行以内），提炼共享数据工厂并剔除重复渲染 | P2 | 待认领 | |

---

## 表 4：覆盖盲区与高风险代码补测

> 说明：遵循 [测试怎么写](../docs/rules/testing.md)，“覆盖率可用于发现没有测试触及的代码，但不以达到某个数字作为测试完成标准”。前端补测重点倾斜向跨界面复用的 `web/core/`，不再为即将淘汰的旧 React 界面组件机械补测。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 来源 | 违反规范条款 | 现状与具体问题 | 处置方式 | 修复验收标准 | 优先级 | 状态 | 认领人 |
|---|---|---|---|---|---|---|---|---|---|---|
| `ADD-01` | 用户界面（`web/core/` 战略共享层） | `web/core/reading/`（0/4 直接单测）、`web/core/storage/`（0/3 直接单测）、`web/core/answer/`（5/18 直接单测）、`web/core/turn/`（12/40 直接单测） | Gradus 架构演进 | 公开接口、持久化格式与错误恢复必须有直接独立测试，不能仅靠旧 UI 组件间接传递覆盖 | 新旧前端共用的 72 个 `web/core/` 模块直接单测导入率仅 29.2%，大量核心状态机与存储逻辑仅靠旧 React 组件测试被动触达 | 补充 | 为 `web/core/` 下全部公开模块补齐无 DOM、无 React 的独立单元测试与异常/空值边界用例 | P0 | 待认领 | |
| `ADD-02` | 共享服务（`chat-engine`） | `packages/chat-engine/src/transport/stdio.ts`（201L）、`src/providers/service-call.ts`（51L）、`src/providers/one-shot.ts`（28L） | 上游/演进 | 跨进程协议与提供方边界需有独立行为与错误恢复测试 | 3 个文件共计 280 LOC 完全没有直接单元测试，其中 `stdio.ts` 承担 Python↔TS JSON-RPC 传输 | 补充 | 补齐帧粘包/分片解析、非法 JSON/未知方法报错、取消与半关闭流处理、以及单次调用错误映射测试 | P0 | 待认领 | |
| `ADD-03` | 账号与会话 | `deeptutor/services/session/turns/request_preparer.py`（1,139 LOC，22 函数） | 演进新增 | 公开入口与关键准备流程应有直接行为与边界测试 | 全仓体积最大的无直接单测模块，仅靠上游集成测试间接走过主路径，边界条件与失败回退缺乏隔离验证 | 补充 | 按公开准备入口补齐模式路由、来源/附件注入、配额/权限拒绝与部分失败降级对照用例 | P0 | 待认领 | |
| `ADD-04` | 共享服务 / 学务 | 后端静态 0 触达活代码：`deeptutor/tools/vision/coord_transform.py`（308L）、`block_parser.py`（175L）、`image_utils.py`（145L）；`deeptutor/learning/fill_blank_worker.py`（72L）；`deeptutor/api/routers/agent_config.py`（37L，2 路由） | 上游/演进 | 新增或保留的生产逻辑需有相应行为与边界测试 | 视觉坐标/框解析工具被 `visualizers/builtin.py` 使用但 0 测试；填空 worker 被 `fill_blank.py` 调用但 0 测试；`agent_config.py` 暴露 `/agents` 路由但 0 测试 | 补充（先确认路由是否废弃） | 为 `tools/vision/` 补坐标换算与边界校验测试；为 `fill_blank_worker.py` 补并发/异常结果测试；确认 `agent_config.py` 仍使用则补鉴权/CRUD 测试，否则下线 | P1 | 待认领 | |
| `ADD-05` | 共享服务 / 证据 | 高复杂度仅传递覆盖模块：`deeptutor/services/workspace/catalog.py`（474L，41 函数）、`deeptutor/agents/loop/loop_host.py`（422L）、`deeptutor/agents/notebook/analysis_agent.py`（349L）、`deeptutor/services/rag/tm_blocks/table_markdown.py`（267L）、`fffd_repair.py`（222L） | 演进新增 | 复杂状态管理与文本清洗逻辑需独立单测覆盖关键边界 | 缺乏直接单元测试，边角输入（坏表格、编码修复、多步 loop 终止边界、目录损坏恢复）缺少独立验证 | 补充 | 为各模块公开接口补充正反对照用例与异常恢复测试 | P1 | 待认领 | |
| `ADD-06` | 学务 / 共享服务 / 账号与会话 | 高路由数但仅 1 个测试文件引用的 API 路由：`deeptutor/api/routers/calendar.py`（15 路由）、`plugins.py`（13 路由，351L）、`subagents.py`（9 路由，245L）、`skills.py`（9 路由）、`unified_ws.py`（384L） | 上游/演进 | 公开接口、权限检查与状态转换要覆盖有效/无效/允许/拒绝边界 | 接口端点多但测试引用集中且偏薄，权限越界与异常输入覆盖可能不足 | 补充 | 结合动态 coverage 报告，为未覆盖路由分支补全鉴权拒绝 (401/403)、参数校验 (422) 与错误恢复测试 | P1 | 待认领 | |
| `ADD-07` | 共享服务 / 学务 | 测试密度较低的 `deeptutor/services/*` 子包：`subagent`（4,235L / 13 测试文件）、`calendar`（1,544L / 5）、`search`（4,784L / 17）、`voice`（3,286L / 14） | 上游/演进 | 有可观察风险与外部边界的模块应补全行为对照测试 | 相对同体量模块（如 `session`、`config`），单位代码测试覆盖密度明显偏低 | 补充 | 结合 CI coverage 报告找出未覆盖的高风险分支（如超时、状态转换、提供商错误），按需补测试 | P2 | 待认领 | |
| `ADD-08` | 讲解 | `tutor/plugin/tm/services/configured_models.py`（37L）、`tutor/scripts/style_audit/style_scorer.py`（146L）、`tutor/scripts/prompt_file.py`（39L）、`tutor/scripts/add_versions.py`（21L） | 新增 | 提示词与模型配置加载失败需按约定报错，不能静默回退 | 经全量 `tutor/` 测试扫描，`configured_models.py` 未被直接测到边界失败路径；`style_scorer.py` 与 `add_versions.py` 在全仓无引用 | 补充或清理 | 为 `configured_models.py` 补缺失/错误配置失败测试；确认 `style_scorer.py` / `add_versions.py` 不再使用则删除，否则补单测 | P2 | 待认领 | |
| `ADD-09` | 共享服务 / 用户界面 | CI 与构建关键脚本：`scripts/check_architecture.py`（169L）、`scripts/check_minimal_install.py`（167L）、`scripts/check_module_install.py`（129L）、`scripts/build_modules.py`（124L）、`scripts/export_contracts.py`（66L）、`web/scripts/i18n_audit.mjs`（198L）、`web/scripts/route_budgets.mjs`（175L） | 新增 | 能让机器检查的门禁自身不能静默失效 | 门禁与发版打包脚本 0 单测，若正则或路径解析退化可能出现“假绿门禁” | 补充 | 为每个核心检查/打包脚本补至少 1 组正例放行 + 反例拦截的快速单元测试 | P2 | 待认领 | |

---

## 附录：待清理/修复文件完整明细

### 附录 A：前端纯源码正则测试清单（共 41 个文件，不导入任何 `@/` 应用代码）

**1. 建议删除或迁移为静态检查/行为测试（25 个）：**

- **Vitest 中假集成与历史清理守卫（4 个）**：
  - `web/tests/integration/chat-workspace.spec.tsx`（25L，改为渲染测试或删除）
  - `web/tests/integration/co-writer-workspace.spec.tsx`（23L，改为渲染测试或删除）
  - `web/tests/starters-removed.spec.tsx`（85L，删除）
  - `web/tests/tailwind-migration.spec.tsx`（256L，删除）
- **Node 测试中历史删除/禁止模式守卫（3 个）**：
  - `web/tests/removed-learning-routes.test.ts`（73L）
  - `web/tests/no-unified-chat-context.test.ts`（38L）
  - `web/tests/no-v1-chat-surface.test.ts`（76L）
- **Node 测试中耦合组件/业务源码实现的文本正则检查（17 个）**：
  - `web/tests/acceptance/course_binding/learning-routes-and-strings.test.ts`（59L）
  - `web/tests/admin-user-batches.test.ts`（62L）
  - `web/tests/chat-provider-topology.test.ts`（18L）
  - `web/tests/chat-resend-failed-turn.test.ts`（53L）
  - `web/tests/design-token-parity.test.ts`（100L）
  - `web/tests/internal-route-contract.test.ts`（97L）
  - `web/tests/knowledge-api-boundaries.test.ts`（61L）
  - `web/tests/markdown-renderer-code-fallback.test.ts`（41L）
  - `web/tests/mastery-path-rename.test.ts`（35L）
  - `web/tests/mastery-study-layout.test.ts`（27L）
  - `web/tests/native-button-title.test.ts`（74L）
  - `web/tests/quiz-autoscroll.test.ts`（25L）
  - `web/tests/quiz-image-answer.test.ts`（29L）
  - `web/tests/quiz-option-latex.test.ts`（71L）
  - `web/tests/settings-provider-slices.test.ts`（38L）
  - `web/tests/subagent-harnesses.test.ts`（84L）
  - `web/tests/task-model-copy.test.ts`（127L）
  - `web/tests/wire-api-settings-contract.test.ts`（65L）
  *(注：以上共 18 个文件，连同前面 4+3 共 25 个；另有部分构建/静态规则文件如下归类。)*

**2. 属于架构/主题令牌/本地化/构建资产静态检查（16 个，可评估保留或迁入 lint/check 脚本）：**

- 主题与样式令牌检查：`web/tests/acceptance/theme_tokens/contrast.test.ts`、`fonts.test.ts`、`muted-text-alpha.test.ts`、`tokens.test.ts`、`web/tests/semantic-colour-usage.test.ts`
- 国际化与生成契约检查：`web/tests/chinese-locale-terms.test.ts`、`web/tests/i18n-placeholders.test.ts`、`web/tests/generated-contracts.test.ts`
- 架构边界与构建脚本配置检查：`web/tests/architecture-contracts.test.ts`、`web/tests/no-page-module-imports.test.ts`、`web/tests/build-wrapper.test.ts`、`web/tests/compact-locale-loader.test.ts`、`web/tests/dev-heap-ceiling.test.ts`、`web/tests/probe-imports.test.ts`、`web/tests/run-node-tests-windows.test.ts`、`web/tests/tooling-config.test.ts`

### 附录 B：前端混杂源码正则断言的测试清单（共 24 个）

- **Vitest（8 个）**：
  - `web/tests/mastery-outline-capability.spec.ts`
  - `web/tests/math-span-regex.spec.ts`
  - `web/tests/presentation-normalize.spec.ts`
  - `web/tests/chat-message-row-visibility.spec.tsx`
  - `web/tests/keyboard-viewport.spec.tsx`
  - `web/tests/knowledge-detail.spec.tsx`
  - `web/tests/learning-display-content.spec.tsx`
  - `web/tests/theme-follow-system.spec.tsx`
- **Node（16 个）**：
  - `web/tests/acceptance/course_binding/course-contract.test.ts`
  - `web/tests/admin-user-grants.test.ts`
  - `web/tests/appearance-settings-page.test.ts`
  - `web/tests/capability-catalog.test.ts`
  - `web/tests/code-block-themes.test.ts`
  - `web/tests/codebuddy-auth-settings-contract.test.ts`
  - `web/tests/codex-oauth-client.test.ts`
  - `web/tests/codex-oauth-settings-contract.test.ts`
  - `web/tests/ima-connection.test.ts`
  - `web/tests/lightrag-indexing-model.test.ts`
  - `web/tests/mastery-workspace-action.test.ts`
  - `web/tests/proxy-policy.test.ts`
  - `web/tests/question-card-assessment.test.ts`
  - `web/tests/settings-context-boolean-hydration.test.ts`
  - `web/tests/settings-context-ui-sync.test.ts`
  - `web/tests/settings-readiness-i18n.test.ts`

### 附录 C：宽泛异常断言清单

**Python `pytest.raises(Exception)`（18 个文件）：**
- `tests/acceptance/book_meta_lookup/test_book_meta_lookup.py`（2 处）
- `tests/acceptance/figure_selection/test_figure_selection.py`（3 处）
- `tests/acceptance/learning_data/test_learning_data_lifecycle.py`（1 处）
- `tests/acceptance/notation_first_use/test_notation_snapshot.py`（1 处）
- `tests/adapters/test_tm_mastery_adapter.py`（1 处）
- `tests/contracts/test_consumer_contracts.py`（4 处）
- `tests/plugins/test_recovery_boundaries.py`（2 处）
- `tests/scripts/test_import_ocr_cache.py`（1 处）
- `tests/services/embedding/test_disable_ssl_verify.py`（1 处）
- `tests/services/ocr_incremental/test_bib_retries_and_replacement.py`（1 处）
- `tests/services/parsing/test_cache_signature_fallback.py`（1 处）
- `tests/services/rag/test_weknora_pipeline.py`（4 处）
- `tests/services/search/test_default_search_chain.py`（7 处）
- `tests/services/search/test_search_providers.py`（2 处）
- `tests/services/search/test_web_search_runtime.py`（1 处）
- `tests/services/skill/test_read_skill_error_messages.py`（1 处）
- `tutor/tests/unit/test_planner_fields_units.py`（2 处）
- `tutor/tests/unit/test_search_contract.py`（1 处）

**前端裸 `.toThrow()`（5 个文件）：**
- `web/lib/reader/existing-api.spec.ts`（2 处）
- `web/tests/chapter-practice.spec.ts`（1 处）
- `web/tests/knowledge-create-progress.spec.tsx`（2 处）
- `web/tests/latex-inline-tag.spec.ts`（1 处）
- `web/tests/try-again.spec.ts`（1 处）

### 附录 D：后端重度导入私有符号清单（导入 `>=3` 个 `_private` 符号，共 22 个文件）

- `tests/services/session/test_turn_runtime.py`（13）
- `tests/services/workspace/test_data_migration.py`（11）
- `tests/services/rag/test_attachment_library.py`（6）
- `tests/services/session/test_persistence_emphasis_insertions.py`（6）
- `tests/i18n/test_japanese_locale.py`（5）
- `tests/services/config/test_chat_params_config.py`（5）
- `tests/utils/test_pdf_backend.py`（5）
- `tests/api/routers/test_quiz_judge_unit.py`（4）
- `tests/core/test_agentic_client_provider_kwargs.py`（4）
- `tests/services/test_ocr_attachment_provider.py`（4）
- `tutor/tests/integration/test_tm_service.py`（4）
- `tests/api/test_sessions_truncation.py`（3）
- `tests/capabilities/test_setup_capability.py`（3）
- `tests/learning/test_grader.py`（3）
- `tests/logging/test_formatters.py`（3）
- `tests/services/config/test_runtime_settings.py`（3）
- `tests/services/rag/test_cheap_first_lanes.py`（3）
- `tests/services/rag/test_cheap_first_language_queries.py`（3）
- `tests/services/session/test_persistence_protected_spans.py`（3）
- `tests/services/session/test_turn_runtime_subscribe.py`（3）
- `tests/services/session/test_turn_runtime_title.py`（3）
- `tests/services/test_subagent_backends.py`（3）

### 附录 E：前端超大测试文件清单（`>=600` LOC，共 29 个文件）

- `web/tests/reader-minimal.spec.tsx`（1960L）
- `web/tests/core/turn-flow.test.ts`（1730L）
- `web/tests/chat-failed-submission-recovery.spec.tsx`（1692L）
- `web/tests/knowledge-route.spec.tsx`（1495L）
- `web/tests/chat/workspace-session-switch.spec.tsx`（1411L）
- `web/tests/reader-chapter-toc.spec.tsx`（1367L）
- `web/tests/knowledge-ocr-queue.spec.tsx`（1320L）
- `web/tests/citation-links.spec.tsx`（1299L）
- `web/tests/reader-original-pdf.spec.tsx`（1216L）
- `web/tests/settings-select-stability.spec.tsx`（1128L）
- `web/tests/core/chat-operations.test.ts`（1062L）
- `web/tests/chat/ChatWorkspace.smoke.spec.tsx`（1053L）
- `packages/chat-engine/test/native-engine.test.ts`（972L）
- `web/tests/core/composer.test.ts`（931L）
- `web/tests/course-draft-textbooks.spec.tsx`（905L）
- `web/tests/chat/turn-order.spec.tsx`（874L）
- `web/tests/chat/composer-switch-height.spec.tsx`（833L）
- `web/tests/admin-model-settings.spec.tsx`（824L）
- `web/tests/page-view.spec.tsx`（790L）
- `web/tests/question-sources-page.spec.tsx`（772L）
- `web/tests/trace-memory.test.ts`（723L）
- `web/tests/tm-shell.spec.tsx`（721L）
- `web/tests/settings-concurrency.spec.tsx`（718L）
- `web/tests/tm-reply-actions.spec.tsx`（704L）
- `web/tests/knowledge-detail.spec.tsx`（670L）
- `web/tests/course-draft-menu.spec.tsx`（647L）
- `web/tests/ask-user-segments.test.ts`（626L）
- `web/tests/reader-header.spec.tsx`（624L）
- `web/tests/provider-registry-workflow.spec.tsx`（607L）
