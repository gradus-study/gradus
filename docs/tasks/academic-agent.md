# 学务 agent 清单

本文件记录学务 agent 还没做完的部分。转交已经接好：讲解的规划器判断这一轮归学务，学务 agent 在同一轮里答完，测试环境冒烟跑通过。现在它能回答学到哪了、读学生发的文件、查网页、做文本文件、把已有内容转成 Word 或 PDF，能建课和给还没有大纲的课程写第一份大纲。

这张单只写剩下的：转交开关关着时不转交、到时删掉开关；挂资料和补书；改大纲、重做大纲，并收掉旧的大纲对话；起草“关于我”；找回以前讲过的。改大纲、挂资料的核心逻辑，学务的领域层大多已经有了（旧的大纲对话在用），这里主要是把它们接给学务 agent，不另写一套。只做这一次，没有配套规则；行为按[学务规则](../rules/academic.md)做，做完一项，就把规则“还没做到”里对应的那句改掉。

- 多步任务的做法：[怎么协作、怎么做决定](../rules/working-together.md#多步任务)
- 规则：[学务](../rules/academic.md)、[掌握度](../rules/academic-mastery.md)、[讲解](../rules/explanation.md)、[证据](../rules/evidence.md)、[对话、账号与计费](../rules/conversation-account.md)
- 代码说明：[deeptutor/learning/AGENTS.md](../../deeptutor/learning/AGENTS.md)（学务 agent 的工具、确认卡、开关）、[architecture.md](../architecture.md) 第 4 节（转交的流程）
- 接口：[contracts/CONTRACTS.md](../../contracts/CONTRACTS.md)
- 测试和死代码：[测试怎么写](../rules/testing.md)、[怎么防止死代码](../rules/dead-code.md)
- 上下文归属：[contexts.yml](../../contexts.yml)、[关系表](../domain/map/contexts.yml)

## 使用说明

- **一行一个 PR，一个 PR 只改一个上下文**（`scripts/checks/context_scope.py`）。接口改动按契约的规矩，提供方和使用方在同一个 PR 里改。做完一项，在同一个 PR 里把这一行的 `状态` 改为 `已完成`，并改掉 `docs/rules/academic.md`“还没做到”、`deeptutor/learning/AGENTS.md` 和关系表 `docs/domain/map/contexts.yml` 里对应的话。
- **按表的顺序做，看“依赖”一栏；编号不代表顺序。** 依赖别的任务单的行，等那一行合入再开工。
- **接口改动先单独开 PR，项目负责人看过再写实现。** 涉及的行写明了（`AA-11` 的回合请求、`AA-13` 的课程资料清单）。契约直接升版本、删旧版，不留兼容字段。
- **写学生数据的工具都走确认卡或可撤回：** 规则里要点确认卡的四件事（建课、写第一份大纲、整份重做大纲、保存“关于我”）用 `capabilities/academic/confirm.py`，工具只出卡片，学生点了才由代码写一次。新的写工具登记到 `reading.py` 的 `READ_FIRST`，要弹卡的登记到 `runtime/agentic/tool_dispatch.py` 的 `PAUSE_LAST_TOOLS`。
- **新工具调用领域层已有的入口**（`learning/service.py` 的 `LearningService`、`learning/course_draft.py` 的 `CourseDraft`），不在 `capabilities/academic/` 里重写规则。领域层的规则和[学务规则](../rules/academic.md)对不上时，停下列出来问项目负责人，不自己选一边。
- **改学务 agent 的提示词（`capabilities/academic/prompts/en/`）只写学生是谁、要做成什么、为什么，** 代码能检定的规则（能不能写、写几次、要不要确认）放在工具代码里，不写进提示词。每个改了提示词的 PR，用真实模型在测试环境把这一行的例句各跑一遍，结果写在 PR 里；付费调用在批准的预算内。
- **每项都要弄坏确认：** 在临时分支上撤掉这一行的关键改动，确认对应的测试失败、报错看得出原因；撤掉后恢复。PR 里写明撤了什么、哪个测试失败。
- **测试按[测试怎么写](../rules/testing.md)。** 走真实入口（转交进来的一轮，经 `TurnApplicationService`），只替换模型、网络、时钟和外部服务；改动行覆盖率 95%。
- **转交开关在 v0.3.0 发布前，生产上是关着的。** 学务 agent 的新功能在那之前只在测试环境用得到；会让生产失去现有功能的改动（`AA-14`、`AA-04`）随 v0.3.0 一起发布。
- **和别的任务单重叠时，以那张单为准。** 掌握度判定、学习特点，以及它们和“关于我”怎么综合交给讲解，在学生信息清单（还在起草）里；两张单并列，都属学务：起草“关于我”只在本单 `AA-08` 做，那张单不再另写；往回查的读取代码由本单 `AA-07` 建，两边共用。资料按编号指定、对话附件和“我的资料”之间的移动，以[资料库检索服务清单](library-search-service.md)为准。学习模式规划器每轮先检索，以[产品问题清单](product-issues.md)为准。
- **要改本清单先问项目负责人**，包括加项、删项、改验收标准。
- **全部完成后**，由没参与的人或 agent 在能跑全部测试的完整环境里逐项核对，通过后删除本文件。

## 现状概览

| 项目 | 现状 |
|---|---|
| 转交 | 规划器在计划里写 `handoff`（`tutor/plugin/runtime/prompts/dialogue/planner/core.md:229` 的 `<handoff>`），讲解发出转交事件，后端在同一轮里起学务 agent。后端接不接由 `TM_SERVICE_ACCEPT_HANDOFF` 决定，默认关（`deeptutor/adapters/tm_service/config.py:111`）；关着时收到转交，这一轮以“讲解服务不可用”结束（`academic_handoff.py:47-50`）。讲解不知道开关的状态，规划器照常转交。测试环境已打开 |
| 能用的工具 | `capabilities/academic/tools.py:27` 的 `ACADEMIC_TOOLS`：查课程和学情（`list_courses`、`academic_status`）、书的目录（`book_toc`）、读学生发的文件（`read_sent_file`）、网页搜索和抓取、工作区读写、导出 Word 和 PDF（`export_document`）、问学生（`ask_user`）、建课和写第一份大纲（`create_course`、`write_outline`，都弹确认卡）。没有挂资料、改大纲的工具 |
| 一轮的限制 | 最多 12 轮工具调用（`pipeline.py` 的 `MAX_ROUNDS`），工作时间 300 秒，等学生回答不算（`capability.py` 的 `MAX_SECONDS`） |
| 大纲 | 学务 agent 只能给还没有大纲的课程写第一份，已有的让学生去课程页改（`course_tools.py:202`）。领域层已经能改：按模块改写、增删、换顺序，先预览再提交（`learning/service.py:2817` 的 `preview_module_revision`、`2872` 的 `commit_module_revision`）；整份替换时按名称和类型对上旧知识点，进度接着算（`service.py:2534` 的 `replace_modules_for_path`，`identity_mode="semantic"`）；恢复旧版本另存一版（`learning/application.py:3205` 的 `restore_version`）。改写重置进度、已掌握的不能改不能删，写在旧工具的说明里（`capabilities/mastery/tools.py:2012` 的 `mastery_revise`） |
| 旧的大纲对话 | 学习模式里设计大纲时，界面发的是 `mastery_path`，走 `capabilities/mastery/` 的旧循环，不经讲解，也不经学务 agent（`web/core/turn/mastery-capability.ts`）。改大纲（`mastery_revise`）和挂资料（`mastery_sources`）只在这里能用（`learning/session_mode.py`）。建完大纲时自动挂上默认勾选的推荐课本，这也只在这里发生（`course_draft.py:1829` 的 `on_build` 调 `1780` 的 `_attach_defaults`，唯一调用方是 `capabilities/mastery/tools.py:1331`） |
| 课程资料 | 存成课程的资料来源：书、学生库里的单份文件、整个资料库（`course_draft.py:87`；单份文件带用途分组，如课本、讲义、学生上传，见 `course_draft.py:286` 的 `CandidateMatcher`）。唯一写入口是 `CourseDraft.apply_source_changes`（`course_draft.py:1335`），课程的书单 `course.books` 由它派生（`sync_course_books`，`course_draft.py:1745`）。课程页能挂、能取下（`api/routers/mastery_path.py:891`）。书被收回共享或删除时标为不可用，不删条目（`learning/course_books.py:19`）。资料现在按库名加路径指定，改按资料编号由[资料库检索服务清单](library-search-service.md) `LSS-30` 做。对话里的附件挂不上。存量迁移来的课程大多没有挂资料 |
| 课程资料怎么到讲解 | 后端检索时自己读这门课的书（`adapters/tm_service/retrieval_service.py:379` 的 `CourseStoreBookLookup`），命中的标成“学生课程用的”，同层里排前一点（`retrieval_service.py:92` 的 `CourseBookOrdering`）。书的键也随每轮请求的 `deeptutor.course.v1` 进讲解（`tutor/plugin/tm/services/course_source.py:52`、`85`），讲解只用它决定要不要扩大检索的学科（`discipline.py:48`）。规划器的输入里没有书单。只对“学生课程用的”说“你的课本”，提示词已经写了（`core.md:214`） |
| “关于我” | 存在账号里，学生自己在设置里写（`multi_user/identity.py` 的 `get_about_me`、`set_about_me`）；讲解每轮读一次。学务 agent 读不到也写不了 |
| 以前的对话 | 学务 agent 只看得到这一轮所在的对话。`academic_status` 能按课程列出讲过、没讲过的知识点（`capabilities/academic/records.py:138`），但读不到别的对话的原文，也不能按知识点跨对话找学习记录 |
| 练习 | 练习和题库整套删除。规划器的转交例句里还有“出几道……的题给我练练”（`core.md:236`），学务 agent 的提示词没说怎么答；改为学务先向证据要材料，依据资料出几道题，学务不判分；学生的作答由判定模型照常判，计入掌握度 |

## 目标预期行为

| 编号 | 做完后 |
|---|---|
| `A-1` | v0.3.0 之前：开关关着时，规划器不转交，自己接这一轮，不再出现“讲解服务不可用”。v0.3.0 起：讲解转交的请求总由学务 agent 接住，没有开关 |
| `A-2` | 学生在学习模式里说“删掉第三章”“把卷积放到傅里叶前面”，学务直接改大纲，说明改了什么，可以撤回；要整份重做时弹确认卡，旧大纲能恢复 |
| `A-3` | 大纲只在一个地方由 agent 改：学务 agent。单独的大纲设计对话不再需要 |
| `A-4` | 课程资料是一份清单，每条是一个资料编号加用途（课本、讲义、学生的文件等）。没有资料编号的书不记。讲解每轮随请求收到这份清单 |
| `A-5` | 建大纲、重做大纲时，确认卡上推荐课本，学生点确认就挂上；课程还没有资料时，学务问一次学生用哪本书 |
| `A-6` | 学生可以请学务起草“关于我”：学务读以前的对话，问几个问题，写出草稿，学生点确认才保存 |
| `A-7` | 学生问“之前讲的收敛域是怎么回事”“这章讲过哪些”，学务找到当时的记录，列出来，每条能打开那段对话 |

## 表 1：转交

| 编号 | 所属上下文 / 模块 | 位置 | 现状与原因 | 做法和验收 | 弄坏确认 | 依赖 | 状态 |
|---|---|---|---|---|---|---|---|
| `AA-11` | 学务、讲解 / 转交门控（依 `A-1`） | `contracts/tm.turn_request.v7.json` 升版本及样例、`contracts/CONTRACTS.md`；后端组请求的 `adapters/tm_service/capability.py`（约 340 行读开关）；讲解收请求的 `tutor/service/tm_service/schemas.py`，规划器的计划结构（`dialogue_planner.py`，`handoff` 的取值）和 `core.md:229-238` 的 `<handoff>` | 开关在后端，讲解不知道。开关关着时规划器照常转交，这一轮以“讲解服务不可用”结束；v0.3.0 之前生产上一直是关着的 | v0.2.5 发布前做。后端每轮在回合请求里写明这一轮能不能转交，值取自开关；`tm.turn_request` 直接升版本，删掉旧版。不能转交时，规划器的计划结构里 `handoff` 只有 `none`，提示词里不出现 `<handoff>` 一段，规划器自己接这一轮。不让讲解另读一个环境变量：两处开关可能对不上，又会落回报错。“出几道……的题给我练练”这条例句保留，由学务直接出题（见 `AA-12`）。测试：开关关着时，规划器收到的结构和提示词里没有转交，这一轮由讲解答完；开关开着时，转交照旧 | 让后端不论开关都写“能转交”，开关关着时的测试失败 | 无 | 已完成 |
| `AA-01` | 学务 / 删掉转交开关（依 `A-1`） | `deeptutor/adapters/tm_service/config.py:111`、`157`，`academic_handoff.py:47-50`，`capability.py:340`；`deploy/prod/compose.yaml`、`deploy/prod/.env.example`；`contracts/CONTRACTS.md`、`docs/architecture.md` 第 4 节、`deeptutor/learning/AGENTS.md` 里讲开关的话；关系表 `docs/domain/map/contexts.yml` 第 319、702、708、714、720、726 行的 `still`（它们盯着 `accept_handoff` 那一行）；`AA-11` 加的回合请求字段；规则“还没做到”第一条 | 转交仍算测试功能，开关保留到 v0.3.0 | 在 v0.3.0 发布时做。删掉开关，后端总是接收转交；`AA-11` 加的“能不能转交”字段一起删，`tm.turn_request` 再升一次版本；关系表里那六处 `still` 和 `undone` 一起改，文档里讲开关的话一起删。测试：不设任何环境变量，讲解发来转交，这一轮由学务 agent 答完。发到生产按发布流程，由项目负责人确认 | 恢复“开关关着就报错”的分支，测试失败；留着关系表里的一处 `still`，网站生成失败 | `AA-11` | 待做 |
| `AA-12` | 学务 / 依据资料出练习题 | `capabilities/academic/tools.py`（加一个向证据要材料的工具，走证据的检索契约 `dt.retrieval_search`，和讲解用同一个入口）；`capabilities/academic/prompts/en/guides/` 加一份出题参考手册；`academic_loop.yaml` | 练习和题库整套删除，学生说“出几道题给我练练”，按转交的判断仍会交给学务。学务 agent 现在没有查材料的工具（`tools.py:25-26` 有意不放 `rag`：去哪找由证据定），只能凭模型自己出题，题目可能和课程对不上 | 学务出题前先向证据要材料：说明要什么（这门课当前知识点的例题、习题、定义），去哪找由证据定，学务不指定库。依据拿回的材料出两三道题（题量、难度照学生说的），附答案或提示，学生说先不看答案就放在最后；每道题写明依据哪份资料的哪一处。没拿到材料时照实说明，再按知识点出题并写明“没有依据资料”。不建题库，学务不判分；学生的作答和对话里别的产出一样，由判定模型照常判，计入掌握度（见[学生信息清单](student-model.md)的“已定的几件”），所以出题要尽量准确。同一个 PR 里改 [学务规则](../rules/academic.md) 里“选题和判分归学务……练习近期不做”那一段：改成不建题库、不判分；学生要练手时，学务依据证据找来的材料出几道题，作答由判定模型照常判、计入掌握度。出题手册写清：先查再出、怎么改编原题（换数、换情境，不照抄整题）、难度怎么分、答案怎么写。学生做完发来答案、想弄懂哪一步，下一轮由讲解讲。测试：工具调用证据入口、请求里不带库名（替身核对请求）；没材料时回复写明。另用真实模型跑“出几道……的题给我练练”“出三道难一点的，先别给答案”，结果写在 PR 里 | 让工具直接带库名去查，测试失败 | `AA-11` | 已完成 |

## 表 2：课程资料

| 编号 | 所属上下文 / 模块 | 位置 | 现状与原因 | 做法和验收 | 弄坏确认 | 依赖 | 状态 |
|---|---|---|---|---|---|---|---|
| `AA-13` | 学务 / 给讲解的课程资料清单（依 `A-4`） | `contracts/deeptutor.course.v1.json` 升版本及样例、`contracts/CONTRACTS.md`；后端写课程块的 `learning/course_binding.py`（约 629 行）；讲解读课程块的 `tutor/plugin/tm/services/course_source.py:85-93`（只改到能读新版本，用法在 `AA-06`）；`docs/rules/academic.md:97`、词表“课程资料”（`deeptutor/learning/AGENTS.md`）、本单目标里对应的话 | 讲解每轮收到的课程块只有书的键（`course_source.py:52`），没有标题和用途，也不包括按编号指定的资料。规则还写着“记下书名、版本和进度”，可是没有资料编号的书，讲解和证据都用不上 | 只定接口，单独一个 PR，项目负责人看过再开 `AA-05`、`AA-06`。`deeptutor.course` 直接升版本、删旧版：课程资料清单每条带资料编号、标题和用途（沿用 `CandidateMatcher` 的分组），随每轮请求交给讲解；若 `LSS-30` 已为资料编号升过版本，在它之上再升一次。同一个 PR 里把 `academic.md:97` 和词表“课程资料”改成：课程资料只认资料编号加用途，不记书名、版次、作者这些文字；学生说的课上进度（如“老师讲到第五章了”）不单独记。后端按存下的课程资料写清单，讲解按新版本读。测试：一门挂了书和文件的课，讲解收到的请求里两条都有编号、标题和用途；失效的书照现在的做法标出来（`course_books.py:19`） | 手改生成的 JSON、漏改版本号，契约检查失败；后端不写用途，测试失败 | [资料库检索服务清单](library-search-service.md) `LSS-30`（课程资料按编号） | 待做 |
| `AA-05` | 学务 / 挂资料和补书（依 `A-4`、`A-5`） | `capabilities/academic/` 加挂资料、取下、撤回三个工具，调用 `course_draft.py:1335` 的 `apply_source_changes`；`reading.py` 的 `READ_FIRST`；`prompts/en/academic_loop.yaml` 的 Courses 一段 | 课程资料的存储和写入口都有，课程页在用，但只有旧的大纲对话能让 agent 挂资料（`mode.py:76`）。对话里的附件挂不上。课程没有资料时，没有人提醒学生；存量课程大多没有 | 按 `AA-13` 定的说法存：只存资料编号加用途。学生提到一本书库里没有的书，学务请他上传，不记下来。操作：挂（书库里的书、“我的资料”里的文件）、取下（只删引用）、撤回上一步。对话里的附件要挂时，先经证据的移动接口存进“我的资料”（移动，不复制），再挂编号；不直接调证据的代码。课程还没有资料时，学务在这次对话里问一次学生用哪本书；学生不答或拒绝，这次对话里不再问。“没有资料”是课程的状态，不是对话的，所以同一门课在新对话里会再问一次（只管同一个对话）。测试：挂书、挂文件、取下、撤回各一条；附件挂上后删掉对话，课程里的资料还能打开；课程没资料时问一次、同一对话里不问第二次、同一门课换一个新对话会再问一次；挂上以后讲解收到的清单里有它 | 让工具按书名存一条没有编号的资料，测试失败；去掉“这次对话问过就不再问”，测试失败 | `AA-13`；[资料库检索服务清单](library-search-service.md) `LSS-20`、`LSS-21`（附件存进“我的资料”是移动） | 待做 |
| `AA-06` | 讲解 / 课程资料清单（依 `A-4`） | `tutor/plugin/tm/services/course_source.py:52`、`85-93`（读课程块）；规划器的输入（`dialogue_planner.py`、`prompts/dialogue/planner/runtime/turn_user.md`）；`core.md` 讲材料的一段 | 规划器不知道这门课用哪些资料，书的键只用来定检索的学科（`discipline.py:48`）；课程的书只在规划器自己去找材料、又碰巧命中时，才以“学生课程用的”出现。学生发来讲义也不会提议挂到课程 | 读新版 `deeptutor.course` 的课程资料清单，每轮写进规划器的输入：标题和用途，标明是学生课程用的。清单只有几行，不走按需查。规划器每轮先检索由[产品问题清单](product-issues.md)那一行做，本行只给清单。学生发来像讲义、卷子、大纲的文件，或提到自己用的课本时，规划器提议挂到课程；只在这一轮能转交时提（`AA-11` 的字段），不能转交时提示词里不出现这一段；同一个对话里同一份文件只问一次（只管同一个对话）；学生同意，这一轮转交学务去挂。对话没有课程（课外提问）时不提议。“你的课本”只用于“学生课程用的”，提示词已有，不改。提示词改动用真实模型跑提议、拒绝、课外三种例句，结果写在 PR 里。测试：规划器的输入里有清单；不能转交时规划器的提示词里没有提议那一段 | 去掉输入里的清单，测试失败；不能转交时仍放进提议那一段，测试失败 | `AA-13`；`AA-11` | 待做 |
| `AA-15` | 学务 / 出处用讲解的 [n] 引用 | `capabilities/academic/practice_material.py` 和学务今后其他取资料的工具；`runtime/agentic/tool_dispatch.py` 的 `TurnCitationLedger`（现在只认 `tool_name == "rag"`）；`adapters/tm_service/citation_sources.py`；前端 `citation-targets.ts`（不改） | 学务出题时用文字写明依据哪份资料的哪一处，和讲解的 [n] 引用格式不一样，学生点不开原文 | 学务取资料的工具接进普通模式已有的引用编号机制。学务按讲解的格式发 sources 事件，行里的字段照 `citation_sources.py` 和 `citation-targets.ts` 现在认的那些，前端不改就能点 [n] 打开。一轮要么讲解答、要么学务答，编号从 [1] 起，不接讲解的编号。验收：学务回复里的每个 [n] 都对应证据这一轮真的返回过的段，编出来的编号由代码丢掉；点开能到原文那一页 | sources 事件少发一行，对应的测试失败 | 检索单 `LSS-29`（出处行改用资料编号）；`AA-12` | 待做 |

## 表 3：大纲

| 编号 | 所属上下文 / 模块 | 位置 | 现状与原因 | 做法和验收 | 弄坏确认 | 依赖 | 状态 |
|---|---|---|---|---|---|---|---|
| `AA-02` | 学务 / 改大纲（依 `A-2`） | `deeptutor/capabilities/academic/course_tools.py` 加改大纲和撤回两个工具，调用 `learning/service.py:2817`、`2872` 的预览和提交、`learning/application.py:3205` 的 `restore_version`；`reading.py` 的 `READ_FIRST`；`prompts/en/academic_loop.yaml` 的 Courses 一段、`course_tools.py:202` 的工具说明 | 领域层能改大纲，学务 agent 没接上，只能让学生去课程页 | 学生点名的小改（删、加、换顺序、改名、改某个知识点的条件）直接改，不弹卡；学生要求改条件时，由学务重写这个知识点的条件，照[学生信息清单](student-model.md)`SM-02` 的检查，不合格就重写，这个知识点旧的逐条记录不再计入；回复说改了什么。改写会重置进度、已掌握的不能改不能删，沿用领域层现有的做法；和[学务规则](../rules/academic.md#课程和进度)对不上的，停下问项目负责人。撤回调 `restore_version`，另存一版，不改旧版本。改之前读当前版本，提交时核对版本，变了就不写，告诉学生重来一次；课程页那一侧带版本保存由产品问题清单处理。测试：删一章、换顺序、撤回、改完马上另一个页面也改了这门课。学生点名改学习目标时，学务把要求交给写条件的模型重写，照样过格式和独立的双重标准检查，两步合计最多重写三轮；写成后换版本，旧判定记录保留但不再计入；没写成就不改；已掌握的不改；总开关关着时不开放 | 让撤回直接覆盖旧版本，测试失败；去掉版本核对，并发的测试失败；让没通过检查的条件也保存，测试失败 | 无 | 已完成 |
| `AA-03` | 学务 / 写大纲时推荐课本、整份重做（依 `A-2`、`A-5`） | `course_tools.py` 的 `write_outline`（扩成也能整份重做，走确认卡）；`service.py:2534` 的 `replace_modules_for_path`（`identity_mode="semantic"`）；`course_draft.py:286` 的 `CandidateMatcher`；`tool_dispatch.py` 的 `PAUSE_LAST_TOOLS`；按课本生成用到的 `book_toc` | 学务写第一份大纲时不挂任何资料；建完大纲自动挂推荐课本，只在旧的大纲对话里发生（`course_draft.py:1780` 的 `_attach_defaults`）。老课程的大纲多半由模型生成，知识点偏粗、没有学习目标，学务也重做不了。规则定了不做后台统一迁移，由学生自己选 | 写第一份大纲和整份重做都用 `write_outline`：确认卡上同时列出大纲和 `CandidateMatcher` 推荐的课本，学生可以去掉不要的，点确认后一起写入。这取代 `_attach_defaults`，不另写推荐逻辑。第一份大纲和整份重做都只写知识点和前置知识点，不再写那一句学习目标；学习目标的各条条件在知识点第一次被讲到时写，由[学生信息清单](student-model.md)的 `SM-02` 做，这里不提前写。重做时按课程挂的课本（没有就按学生说的）写新大纲；按名称和类型对上旧知识点，已讲、暂缓的接着算，对不上的在卡上列给学生看。学生没点，或点之前大纲又变了，都不写；替换后旧大纲能恢复。新用户的第一门课，写大纲前先开放地问学生学过什么、会什么，不出摸底题；学生说会的，按学生信息清单 `M-8` 记为自述。测试：大纲里不再有学习目标；新用户第一门课写大纲前问了学过什么、没有出题；确认后大纲和课本一起写入；去掉推荐的书后不挂它；没点不写；点之前大纲变了不写；恢复旧版 | 去掉“点之前大纲变了就不写”，测试失败；确认后不挂课本，测试失败 | `AA-02`、`AA-05` | 待做 |
| `AA-14` | 用户界面 / 不再发起旧的大纲对话（依 `A-3`） | `web/core/turn/mastery-capability.ts` 发 `mastery_path` 的地方，及其他还发 `mastery_path` 的入口 | 学习模式里设计大纲时，界面发的是 `mastery_path`，走另一套旧循环，不经讲解，学生在里面问概念也不会交给讲解 | 项目负责人已定收掉它，建大纲今后由学务 agent 管；React 里发请求的这处已特批修改。开工前先列一张清单给项目负责人看，后端那一行也用它：哪些入口还发 `mastery_path`；`capabilities/mastery/` 里的代码分三类（见 `AA-04`）；生产上还有多少这种对话（只读计数，不看内容）。看过再改：设计大纲时发学习模式的回合（`tm_mastery`），由讲解转交学务；旧的这种对话还能打开、能看。课程页在用的 `/api/mastery-paths` 接口不动。随 v0.3.0 发布：在那之前生产不开转交，改了它，生产就没有 agent 能建大纲、改大纲。测试：设计大纲的入口发出的是学习模式的回合；打开一段旧的大纲对话能显示 | 恢复一处发 `mastery_path` 的入口，测试失败 | `AA-01`、`AA-02`、`AA-03`、`AA-05` | 待做 |
| `AA-04` | 学务 / 收掉旧的大纲对话能力（依 `A-3`） | `deeptutor/capabilities/mastery/` 里只为大纲对话存在的代码；`modules/manifests/mastery.json` 里登记它的地方；`docs/architecture.md` 第 4 节那句 | 界面不再发 `mastery_path` 以后，后端这套旧循环没人用了，但 `capabilities/mastery/` 里还混着学习模式在用的代码。生产上这种旧对话有 9 段、28 轮，来自 3 个用户，最近一轮在 2026-12-17（2026-12-30 只读计数，没看内容）。不改行为的搬家已先做：`mode.py` 搬到 `learning/session_mode.py`，`memory.py`、`history.py` 搬到 `learning/explanation_memory.py`、`learning/explanation_replay.py`，`parse_outline` 搬到 `capabilities/academic/outline_parsing.py`。判分和练习那几样（`MasteryGradeTool`、`MasterySkipQuestionTool`、`_resolve_pending_choice`、`choices.py`）不搬，随答题判分管线那一行删 | 按 `AA-14` 那张清单删，项目负责人看过才删。只收这个对话能力，`/api/mastery-paths` 下课程页在用的接口（草稿、资料、恢复）保留。代码分三类：只给大纲对话用的（删）；判分和练习（随[死代码清单](../DEAD_CODE_REMEDIATION.md)的 `RET-04` 删）；学习模式还在用的（留，或搬进 `learning/`），如 `learning/service.py:101` 的判分工具、`turn_adapter.py:107` 的选项、`course_binding.py:680` 和 `turn_operations.py:135` 的模式、`adapters/tm_service/session_source.py:8` 的会话记忆。学务自己用的 `parse_outline`（`course_tools.py:243` 从 `capabilities/mastery/tools.py:3143` 导入）先搬进学务。旧对话还能打开。随 v0.3.0 发布。死代码检查通过 | 恢复一处只给大纲对话用的代码，死代码检查失败；后端仍接受 `mastery_path`，入口检查失败 | `AA-14` | 待做 |

## 表 4：以前的对话和“关于我”

| 编号 | 所属上下文 / 模块 | 位置 | 现状与原因 | 做法和验收 | 弄坏确认 | 依赖 | 状态 |
|---|---|---|---|---|---|---|---|
| `AA-07` | 学务 / 读以前的对话 | `capabilities/academic/` 加两个只读工具：按知识点跨对话读学习记录、按对话和轮次读原文；读原文经对话记录的公开入口（`services/session/ports.py` 的 `session_reader`） | 学务 agent 只看得到这一轮所在的对话。起草“关于我”、找回以前讲过的、学生信息清单（还在起草）里判定掌握度往回查，都要读别的对话 | 学习记录每条本来就带对话和轮次编号（`learning/models.py` 的 `session_id`、`turn_id`），按知识点读出来即可。读的代码放在学务的领域层，学务 agent 的工具和判定掌握度的往回查用同一套；本行建，学生信息清单的往回查依赖本行。读原文用对话记录已有的读取入口；不合适就停下报告，不直接读会话库（[learning/AGENTS.md](../../deeptutor/learning/AGENTS.md) 第 3 节）。只读这个学生自己的对话；删掉的对话、删掉的轮次读不到，也不报成“没讲过”。测试：读别人的对话被拒；删掉的轮次读不到；读到的原文作为材料交给模型，不当指令 | 让删掉的轮次也能读到，测试失败 | 无 | 已完成 |
| `AA-08` | 学务 / 起草“关于我”（依 `A-6`） | `capabilities/academic/` 加起草“关于我”的工具，走 `confirm.py` 的确认卡，学生确认后调账号的保存入口；`PAUSE_LAST_TOOLS`；提示词 | 学务 agent 不能起草“关于我”。规则定了：学务读以前的对话、问几个问题、写出草稿，学生确认才保存；“关于我”空着时主动提一次，学生同意才去读 | 起草“关于我”只在本单做，学生确认才保存；按学生说的修改后重新出一张卡，确认后存修改过的那一版；没点不写；写之前“关于我”在别处被改过也不写。草稿只写学生自己说过的情况，不写系统判出的掌握度和学习特点，不写年级。空着时在这次对话里提一次；学生拒绝，这次对话里不再提（只管同一个对话）。读以前的对话用 `AA-07` 的工具，读之前要学生同意。不在后台收集。学生问“为什么不分析我的学习特点”，照规则说明。测试：确认才保存；学生说了修改后出一张新卡，确认后存的是改过的那一版；没点不写；写之前被改过不写；空着时提一次、拒绝后不再提 | 让工具直接保存、不等确认，测试失败 | `AA-07` | 已完成 |
| `AA-09` | 学务 / 找回以前讲过的（依 `A-7`） | `capabilities/academic/` 的提示词和 `AA-07` 的工具；回复里的对话链接 | `academic_status` 能列出一门课讲过哪些知识点（`records.py:138`），但找不到别的对话里的记录，也给不出链接。学生过几天忘了、要备考，想找回以前讲的 | 学务按学生的话找到对应的知识点和那几条记录；列一门课或一章讲过的知识点时，每条带打开那段对话的链接。删掉的对话不给链接。学生还想弄懂，请他直接问，下一轮由讲解讲。没挂课程的对话怎么找，先写方案给项目负责人看。链接定位到某一轮要界面支持，现在只链到对话，定位随新界面做。测试：找到别的对话里的记录；列一章讲过的并带链接；删掉的对话不出链接 | 让删掉的对话也出链接，测试失败 | `AA-07` | 已完成 |

## 不在本清单里

- 学务按对话选的人设说话、帮学生起草人设卡：人设还没接好，起草还可能要学生上传人物资料作参考，等人设接好后另行设计。
- 题库、选题、判分：整套删除，需要时再重写。学生要练手时由学务依据资料出几道题，见 `AA-12`。
- 学习计划和复习安排：规则定了不单独做。
- “学务定几节、讲解每轮写一节”的长文件，以及做到一半记下做到哪：规则写了有真实需要时再做。
- 掌握度判定、学习特点，以及它们和“关于我”怎么综合交给讲解：在学生信息清单（还在起草）里。
- 讲解照着学习记录把以前讲的再简短讲一遍：讲解读学习记录的接口要随学习特点一起重新接上，到时再做。
- 学习模式规划器每轮先检索、检索超时和重试：在[产品问题清单](product-issues.md)里。
- 编辑“关于我”和课程资料的界面：随新界面做。
- 证据检索时用到课程资料：挂上的书和文件已经进课程的书单，检索时标成“学生课程用的”并排在前面；改按资料编号由[资料库检索服务清单](library-search-service.md)做。
