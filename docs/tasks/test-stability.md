# 测试稳定性清单

本文件记录用代码衡量并防止测试不稳定的任务：同一份代码，测试有时过、有时不过。办法分三类：从 CI 的历史结果里统计哪些测试不稳定，每次 CI 打乱测试顺序，用静态规则拦住常见的不稳定写法。已知的两个不稳定测试的修复也列在这里。

- 多步任务的做法：[怎么协作、怎么做决定](../rules/working-together.md#多步任务)
- 规则：[测试怎么写](../rules/testing.md)、[代码、注释和文档怎么写](../rules/code-and-docs.md)
- 上下文归属：[contexts.yml](../../contexts.yml)
- 只看改动的检查和每周报告的写法：[死代码规范](../rules/dead-code.md)、`scripts/checks/dead_code_report.py`、`.github/workflows/dead-code-report.yml`

## 使用说明

- **一项一个 PR。** 做完一项，在同一个 PR 里把这一行的 `状态` 改为 `已完成`。修存量时一个 PR 只改一个上下文（`scripts/checks/context_scope.py`）。
- **每项都要弄坏确认：** 在临时分支上故意加一处该项要发现的问题，确认检查失败或报告列出它、报错写明怎么改；撤掉后恢复。PR 里写明做了哪几种弄坏、结果如何。
- **只拦新增。** 静态规则只报本 PR 新增或改动的行，写法照 `scripts/checks/plain_comments.py`；存量写进只减不增的基线，或列进清单分 PR 修。
- **不加自动重试。** 后端和前端单元测试不装失败重跑的插件，不调高超时来掩盖问题：重跑通过会让不稳定的测试从结果里消失。浏览器测试已有的一次重试保留，结果照旧列进运行摘要。
- **工具固定版本**，写进开发依赖或 `devDependencies`，随安装一起装，不在 CI 里临时下载。
- **要改本清单先问项目负责人**，包括加项、删项、改验收标准。
- **全部完成后**，由没参与的人或 agent 在能跑全部测试的完整环境里逐项核对，通过后删除本文件。

## 现状概览

| 项目 | 现状 |
|---|---|
| 测试结果文件 | 后端、讲解、运行时集成、安全防护、Node 和 vitest 各任务都已输出 JUnit XML，浏览器测试输出 Playwright JSON。它们只交给 `scripts/checks/run_summary.py` 写运行摘要，不上传，任务结束就没了 |
| 重跑记录 | GitHub 记得每次运行的第几次尝试（`run_attempt`）。截至写本清单时最近 200 次 CI 运行里有 6 次重跑过，但重跑前失败的是哪个测试，只能翻日志 |
| 重试 | 只有浏览器测试在 CI 里重试一次（`web/playwright.config.ts`），运行摘要列出“重试才通过”的测试。pytest 和 vitest 不重试 |
| 测试顺序 | 后端按文件大小分片（`tests/_support/shard.py`），每片内顺序固定；vitest 按文件分片，每个文件内顺序固定。顺序依赖查不出来 |
| 打乱顺序的工具 | pytest-randomly 5.1.0 是纯 Python 包，在生产镜像的 Python 3.15.3 自由线程版里装上能跑。vitest 自带 `--sequence.shuffle` 和 `--sequence.seed` |
| 本机试跑打乱顺序 | 在 `main` 上、本机 8 个 worker，各用种子 1227 和 4242 跑一遍。后端离线套件（不含 `wall_clock`，约 20,700 个测试）：默认顺序有 8 个失败，都是本机少装工具引起的，和顺序无关；打乱后种子 1227 多出 1 个失败（`tests/api/test_frontend_contract_export.py` 的 `test_committed_openapi_matches_the_rendered_contract`，生成的接口文件末尾不同），种子 4242 没有新增。vitest（480 个文件、4,472 个测试）：默认顺序全过；种子 1227 失败 6 个，种子 4242 失败 2 个，合计 7 个不同的测试，见 `FL-05`。讲解的测试没有试跑 |
| 前端异步写法 | 没装 eslint-plugin-testing-library。试跑 7.16.3（791 个测试文件）：`await-async-queries`、`await-async-utils`、`await-async-events`、`no-wait-for-side-effects`、`no-await-sync-queries` 都是 0；`prefer-find-by` 26 处（18 个文件），`no-wait-for-multiple-assertions` 12 处（4 个文件），`prefer-presence-queries` 9 处，`no-render-in-lifecycle` 4 处。和稳定无关、存量又大的不进本清单：`prefer-user-event` 1934、`no-node-access` 1411、`no-container` 380、`no-unnecessary-act` 330 |
| 真实等待、当前时间、随机数 | 后端测试（`tests/`、`tutor/tests/`、`deeptutor/learning/tests/`）：非零的 `asyncio.sleep` 约 280 处、`time.sleep` 54 处、`time.monotonic` 168 处、`time.time` 101 处、`datetime.now` 27 处、`uuid.uuid4` 15 处、未设种子的 `random`（ruff `S311`）30 处，共涉及 249 个文件，其中不少是假服务里模拟慢响应或给超时计时，要逐处判断。前端测试：用 `new Promise(r => setTimeout(r, n))` 等待约 90 处（58 个文件），其中 0 毫秒 11 处，没开假定时器又用非零延时等待的文件 14 个；`Date.now()` 118 处（60 个文件），`performance.now()` 13 处；`Math.random()`、无参数的 `new Date()` 为 0 |
| React act 警告 | 已按失败处理：`web/tests/setup/rendered.ts` 在每个测试前接管 `console.error`，出现 act 警告就抛错 |
| 已知的不稳定测试 | `web/tests/chat/StandaloneComposer.smoke.spec.tsx` 和 `web/tests/voice-settings.spec.tsx` 各一个，见 `FL-11`、`FL-12` |

没选：

- 每个测试连跑几十遍：费时，只能查一次，查不到 CI 机器负载高时才出的问题。
- 失败自动重跑（pytest-rerunfailures、vitest `retry`）：CI 变绿了，不稳定的测试也藏起来了。
- 第三方的不稳定测试平台：多一个平台，还要把测试结果交出去；GitHub 已有的运行记录加 JUnit XML 够用。

---

## 表 1：从 CI 历史统计

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `FL-01` | 共享服务 / CI 与检查 | `.github/workflows/ci.yml` 里输出测试结果的各任务：`backend`、`tutor-tests`、`web`（Node 测试）、`web-unit`、`chat-engine`、`runtime-integration`、`security-guard`、`browser` | 结果文件只用来写运行摘要，任务结束就丢了；事后查不到哪次运行哪个测试失败 | 每个任务在 `if: always()` 下把结果文件上传成构建产物，名字里带任务名、分片序号和 `github.run_attempt`，重跑不会覆盖上一次尝试的结果；保留 14 天；`chat-engine` 没有 JUnit 输出的，补上。测试失败时也要上传。弄坏确认：在临时分支上让一个后端测试和一个 vitest 测试失败，重跑失败的任务，运行里能下载到两次尝试各自的结果文件，第一次里有失败记录 | P0 | 已完成 |
| `FL-02` | 共享服务 / CI 与检查 | 新增 `scripts/checks/flaky_report.py` 和它的测试；新增每周运行、也可手动运行的工作流（或并入 `.github/workflows/dead-code-report.yml` 的每周报告），在 GitHub 的机器上跑 | 不稳定的测试只有碰上的人知道，没有排行，修没修好也看不出 | 用 GitHub API 取最近 7 天的 CI 运行和每次尝试，下载 `FL-01` 的结果文件。同一个提交上某个测试先失败、后来又通过（同一运行的重跑，或同一提交的另一次运行），记一次不稳定；浏览器测试“重试才通过”的也算。报告按测试列出：不稳定次数、跑过的次数和失败率、最近一次失败的运行链接，按次数排序；另列出本周新出现的和上周有本周没有的。写进运行摘要和构建产物，不做门禁，失败不挡合入。手动运行一次，贴出报告。弄坏确认：在临时分支上加一个按随机数失败一半的测试，推几次并重跑失败的任务，手动运行后报告里排在前面 | P0 | 已完成 |

## 表 2：打乱测试顺序

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `FL-03` | 共享服务 / CI 与检查 | 后端和讲解的测试依赖（`pyproject.toml` 和 `requirements/` 里对应的文件，按[本机开发](../development.md)的做法更新）；`ci.yml` 的 `backend`、`tutor-tests`、`runtime-integration`；`docs/development.md` 的测试表 | 后端测试顺序固定，依赖前一个测试留下的状态也能一直通过。本机试跑见现状概览 | 固定版本装上 pytest-randomly，CI 每次用新种子，种子写进运行摘要；`docs/development.md` 写明怎么用同一种子复现（`-p randomly --randomly-seed=N`）、本机怎么关掉。和分片、`pytest-xdist` 一起用时同一种子顺序相同，复现时 worker 数也要相同，文档写明。只打乱测试顺序，pytest-randomly 每个测试前重置 `random` 种子的功能要说明开不开、为什么。打乱后失败的测试先按 `FL-04` 修完再开；修不完的，先只在每周报告里打乱跑，不挡合入。弄坏确认：加一对靠模块级变量传值的测试，打乱后在某个种子下失败，用同一种子在本机复现出同样的失败 | P1 | 已完成 |
| `FL-04` | 共享服务 / 测试 | `tests/api/test_frontend_contract_export.py` 的 `test_committed_openapi_matches_the_rendered_contract`；`FL-03` 试跑时新发现的，按上下文另列 | 种子 1227 打乱后失败：生成的接口文件和提交的不一样，像是先跑的测试改了路由或模型的全局状态。这是后端唯一一个，修完就能开 `FL-03` | 逐个改成测试自己准备数据和状态，不靠执行顺序；一个 PR 只改一个上下文。改完连续三个不同种子全过。弄坏确认：每个修好的测试，把修复撤掉后在原来失败的种子下重新失败 | P1 | 已完成 |
| `FL-05` | 用户界面 / CI 与检查 | `web/vitest.config.mts`；`ci.yml` 的 `web-unit`；`docs/development.md` 的测试表 | 文件内测试顺序固定。本机试跑打乱后失败的：`tests/ask-user-terminal-turn.spec.tsx`（两个种子都失败）、`tests/mastery-question-group.spec.tsx`（找不到输入框）、`tests/tm/reply-row.spec.tsx`（按钮少一个）、`tests/practice-entrypoints.spec.tsx`、`tests/presentation-context.spec.tsx`、`tests/compose-tab-ownership.spec.tsx`（焦点不对）、`tests/chat/ChatWorkspace.learning-mode.spec.tsx`。默认顺序在同一环境全过，但只跑了一遍，其中可能有和顺序无关、碰巧失败的 | 先用同一种子逐个复现，分清是顺序依赖还是偶发失败，再逐个修：测试自己准备状态，不靠先跑的测试。上面 7 个修完后，CI 用 `--sequence.shuffle` 加新种子，种子写进运行摘要，文档写明用 `--sequence.seed=N` 复现。连续三个不同种子全过才开。弄坏确认：在一个文件里加一对共用模块级变量的测试，打乱后在某个种子下失败，用同一种子在本机复现 | P1 | 已完成 |

## 表 3：静态规则

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `FL-06` | 用户界面 / CI 与检查 | `web/package.json` 的 `devDependencies`；`web/eslint.config.mjs` 里只管测试文件的一节；`ci.yml` 的 `web` 任务 | 没有规则拦异步写法的错误。存量数字见现状概览 | 固定版本装上 eslint-plugin-testing-library，只对 vitest 测试文件开下面几条，设为 `error`：`await-async-queries`（`findBy*` 没有 `await`，断言在结果出来前就跑完了）、`await-async-utils`（`waitFor` 没有 `await`，同上）、`await-async-events`（`userEvent` 的操作没有 `await`，下一步在操作做完前就开始了）、`no-await-sync-queries`（给同步查询加 `await`，看着像在等其实没等）、`no-wait-for-side-effects`（`waitFor` 里点按钮、发请求，每次重试都再做一遍）、`no-wait-for-multiple-assertions`（`waitFor` 里放几个断言，第一个过了就不再等后面的）、`prefer-find-by`（`waitFor` 包 `getBy*`，改成 `findBy*`）、`prefer-presence-queries`（判断不存在用 `getBy*`，会在等待时提前抛错）、`no-render-in-lifecycle`（在 `beforeEach` 里渲染，失败时看不出是哪个测试的问题）。Playwright 的浏览器测试不在范围内。存量 51 处修掉，不留基线。弄坏确认：每条规则各写一处违例，`npx eslint` 都失败，报错指到那一行 | P1 | 已完成 |
| `FL-07` | 共享服务 / CI 与检查 | `pyproject.toml` 的 ruff 配置；新增 `scripts/checks/test_determinism.py` 和它的测试；`ci.yml` 的 `lint` 任务 | 后端测试里的真实等待、当前时间、随机数没有检查。存量数字见现状概览，要逐处判断，不能一次改完 | 用 ruff 的 `TID251`（禁用 API）列出 `time.sleep`、`asyncio.sleep`、`time.time`、`time.monotonic`、`datetime.datetime.now`、`datetime.datetime.utcnow`、`datetime.date.today`、`uuid.uuid4` 和 `random` 模块级函数，只对三个测试目录生效（其余目录在 `per-file-ignores` 里关掉）；`asyncio.sleep(0)` 不报。检查脚本只报本 PR 新增或改动的行，写法照 `scripts/checks/dead_symbols.py`。确实要用的，在同一行写 `# noqa: TID251` 和原因。报错写明改法：时间用固定值或替身，等待改成等条件或事件，随机数用带种子的 `random.Random(n)`。存量不进门禁，按文件数列进 `FL-10` 的清单。弄坏确认：在测试里各加一处 `time.sleep(0.1)`、`datetime.now()`、`random.random()`，CI 失败；加上带原因的 `noqa` 后通过；改业务代码里的同样写法不报 | P1 | 已完成 |
| `FL-08` | 用户界面 / CI 与检查 | `web/eslint.config.mjs` 里只管测试文件的一节；`ci.yml` 的 `web` 任务 | 前端测试里的真实等待和当前时间没有检查。存量数字见现状概览 | 用 ESLint 的 `no-restricted-syntax` 和 `no-restricted-properties` 拦：`setTimeout` 的非零延时等待（`new Promise(r => setTimeout(r, n))` 这类）、`setInterval`、`Date.now()`、无参数的 `new Date()`、`Math.random()`、`performance.now()`、`crypto.randomUUID()`。开了假定时器的文件里，`setTimeout` 等待不报（用 `vi.useFakeTimers` 判断，判断不了就整条规则只对新增行报）。只拦本 PR 新增或改动的行：存量用 `eslint-disable-next-line` 加原因一次性标上，或用检查脚本按改动行过滤，二选一并在 PR 里说明。报错写明改法：用 `vi.useFakeTimers` 和 `vi.setSystemTime`，等待改成 `findBy*` 或 `waitFor` 等条件。弄坏确认：在一个没开假定时器的测试里加 `await new Promise(r => setTimeout(r, 50))` 和 `Date.now()`，`npx eslint` 失败；开了假定时器的文件里同样的等待不报 | P1 | 已完成 |
| `FL-09` | 用户界面 / 测试 | `web/tests/setup/rendered.ts` | React act 警告已按失败处理，每个测试前接管 `console.error`，出现 act 警告就抛错 | 新写一个在 `act` 外更新状态的组件测试，测试失败，错误里写着 `Unexpected React act warning` | P1 | 已完成 |
| `FL-10` | 各上下文 / 测试 | `FL-07`、`FL-08` 列出的存量，按上下文分 PR | 存量真实等待、未固定的时间和随机数 | 每个 PR 只改一个上下文，改完后那一块的存量从报告里消失；确实要用的留 `noqa` 或 `eslint-disable` 加原因。弄坏确认：每个 PR 抽一处改过的测试，把被测代码弄坏，测试仍然失败 | P2 | 已完成 |

## 表 4：已知的不稳定测试

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `FL-11` | 用户界面 / 测试 | `web/tests/chat/StandaloneComposer.smoke.spec.tsx` 的 “does not count files that were removed meanwhile” | 偶尔失败：异步操作后马上用 `getByRole` 找输入框，界面还没更新完，找不到 | 找元素前先等条件（`findBy*` 或 `waitFor`），不靠时间巧合；不调高超时。在本机按 CI 的 worker 数连跑本文件 50 次全过。弄坏确认：把修复里的等待改回同步查询，在本机加压（多开 worker）时能重新复现失败 | P0 | 已完成 |
| `FL-12` | 用户界面 / 测试 | `web/tests/voice-settings.spec.tsx` 的 “previews the unsaved model, exposes playback and discards the clip after edits” | 偶尔失败：断言 `vi.fn()` 被以 `'blob:preview'` 调用时还没调用。试跑 `prefer-find-by` 在这个测试里也标出一处 | 断言前等到预览地址真的生成，不靠时间巧合；不调高超时。在本机按 CI 的 worker 数连跑本文件 50 次全过。弄坏确认：去掉等待后加压能复现失败 | P0 | 已完成 |
| `FL-13` | 账号与会话 / 测试 | `tests/multi_user/test_stream_revocation.py` | 本机全量后端测试 `-n 4` 时这个文件挂起，单独跑能过；main 上也如此。复查：本机两遍全量 `-n 4 -p randomly` 都没复现——种子 1227：19650 passed、817 秒；种子 4242：19650 passed、735 秒；本文件单独跑 37 passed。挂起是在 `PI-43`（先移除流租约，再等收尾）合入之前看到的，很可能就是那个问题。以后 CI 上再出现挂起，凭 faulthandler 的栈另开一行 | 先查清挂在哪里（`faulthandler` 的栈）、被谁的共享状态拖住，再修：等条件、复位状态，不加重试、不调大时限。修好后本机全量 `-n 4` 跑完不挂。弄坏确认：撤掉修复，能按同样方式重新挂起或失败 | P1 | 已完成（未复现） |
| `FL-14` | 用户界面 / 浏览器测试 | `web/tests/e2e/turn-lifecycle.audit.ts` 的 “the answer goes on once the student has replied to the model's question”；`web/tests/e2e/fixtures/chat.ts` 的 `ask` | #296 的 CI 上失败一次、重试后通过：填入问题后发送按钮一直不可用，页面快照里输入框是空的，像是填进去的问题被清掉了 | 先查清是什么清掉了输入框；如果是真实学生也会碰到的情况（刚打开页面就打字，内容丢失），停下报 Lead，作为产品问题另列。属于测试写法的，在 `ask` 里等到页面可输入的明确状态再填，不靠时间巧合、不调高超时。本机连跑本用例 50 次全过。弄坏确认：撤回产品修复并用旧写法，加压 50 次复现失败。结果：清掉输入框的是产品问题，输入框从普通文本框换成编辑器时会丢掉已输入的字，作为 `PI-46` 处理（#330，去掉替换，输入框直接用编辑器）；`ask` 等编辑器可见、确认填入的文字在场再发送（#308）。本机整套应用连跑本用例 50 次：不加压 50 次全过，10 个占满 CPU 的进程加压下 50 次全过。弄坏确认：恢复替换（撤回 #330）并把 `ask` 改回直接填入，同样加压 50 次里 1 次失败，症状与 CI 相同（填入后发送按钮一直不可用）。只撤回等待（保留 #330，`ask` 改回直接填入）同样加压 50 次全过：丢字的根因在产品，已由产品修复消除，等待只是额外保险 | P1 | 已完成 |
| `FL-15` | 用户界面 / 对话页测试 | `web/tests/chat/chat-workspace-navigation.spec.tsx` 的 `expandComposer` | #315 的 CI 上 “wires the composer expand to the sidebar Compose tab” 找不到 Compose 按钮，重跑仍失败。原因：侧边面板（`LazySessionViewerPanel`）第一次用到时才加载，帮手点了“展开”后只等一个宏任务就去找 Compose 标签；这个测试排在文件里第一个跑、面板模块还没加载时必定失败（单独跑这一条、或种子 52371033785 都能复现），排在后面时面板已经加载过才会通过 | 帮手等 Compose 按钮出现（`findByRole`）再返回，不靠固定的一拍；后一条测试判断按钮消失前也就有了按钮出现过的证据。单独跑和种子 52371033785、1227、4242、9001 都过，整个 web 单测打乱跑过。弄坏确认：撤掉等待，单独跑这一条失败 | P1 | 已完成 |
| `FL-16` | 共享服务 / 测试 | `tests/adapters/test_tm_service_budget.py` 的 `test_stalled_upstream_times_out_and_disconnects` | CI 上偶发 `IndexError`：`stub.snapshot()[0]` 取不到记录。原因：客户端的 0.2 秒预算在桩服务的线程登记这次请求之前就用完了，客户端断开时记录表还是空的，等待条件直接抛错而不是继续等。本机加压跑不出来；在桩登记请求前临时插 0.5 秒延迟能稳定复现 | 等待条件先确认已有记录、再看这条记录是否发现客户端已断开；桩之后处理到这条请求时登记它，并照常检测到客户端已断开，断言不变；如果桩始终没登记，等待超时、测试失败，不会误判通过。种子 1227、4242、9001 跑整个 `tests/adapters` 各 1471 passed。弄坏确认：去掉“先确认有记录”，保留 0.5 秒延迟，重现 `IndexError`。局限：迟到的情形里超时发生在连接阶段，不是卡住阶段 | P1 | 已完成 |
| `FL-17` | 用户界面 / 测试 | `web/tests/knowledge-linked-folders.spec.tsx` 的 “links a folder without automatically starting its first sync” | 本机整个 web 单测打乱跑（种子 52371033785）时偶发找不到 “Link folder” 按钮，单独跑这个文件 6 次里 1 次失败。原因：测试只等到 `listLinkedFolders` 被调用就同步去取按钮；列表为空且还在加载时，组件显示的是加载中界面，没有这个按钮，要等列表返回才出现 | 用 `findAllByRole` 等按钮出现再点，不调时限、不改断言。本文件打乱跑种子 52371033785、1227、4242、9001 都过。弄坏确认：让第一次取列表晚 20 毫秒返回，旧写法稳定失败（找不到按钮），新写法通过 | P1 | 已完成 |
| `FL-18` | 共享服务 / 测试 | `tests/adapters/test_tm_mastery_adapter.py` 的 `test_cancellation_propagates_and_disconnects`；同文件的 `_wait_for` | #333 的 CI 上 “condition was not met in time”：等桩收到请求并发出第一批事件时超时。原因：文件自带的 `_wait_for` 用 2 秒墙钟上限判定结果，还用 `sleep(0)` 空转占着 CPU；CI 负载高时，从发起请求到桩线程发出第一个事件可以超过 2 秒，健康的测试被判失败 | 去掉 `_wait_for`，三处等待改用 `tests/_support/timing.py` 的 `eventually`（每 5 毫秒查一次，只有 30 秒的挂起保护，不判定健康的测试）；等待的条件和后面的断言不变。种子 1227、4242、9001 跑整个 `tests/adapters` 都过。弄坏确认：在桩的 slow 模式发第一个事件前临时插 2.5 秒延迟，旧写法稳定失败、新写法通过 | P1 | 已完成 |

## 不在本清单里

- 发现不稳定测试后先隔离（跳过并登记）的流程：等每周报告跑几周、看清数量再定。
- 浏览器测试的不稳定：已有重试和运行摘要，`FL-02` 会把它们算进排行，修复另开。
- 用测试运行时间的波动预测不稳定：数据攒够再看。
