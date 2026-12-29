# 测试整改期间发现的业务问题清单

本文件记录测试整改（已完成，见 git 历史）期间发现、当时因为暂停功能改动没有修的业务问题：学生或管理员会碰到的错误，以及几处只缺测试的地方。每一行都在写本清单时的 `main` 上读过代码，带严格 xfail 的都跑过、仍然按预期失败。另有一条是用户反馈的（`PI-01`）。只做这一次，没有配套规则；行为按现行规则改，规则没写的，在 PR 里说明。

- 多步任务的做法：[怎么协作、怎么做决定](../rules/working-together.md#多步任务)
- 规则：[对话、账号与计费](../rules/conversation-account.md)、[证据](../rules/evidence.md)、[学务](../rules/academic.md)、[掌握度](../rules/academic-mastery.md)、[通用服务](../rules/shared-services.md)、[用户界面](../rules/ui.md)、[讲解](../rules/explanation.md)
- 测试和死代码：[测试怎么写](../rules/testing.md)、[怎么防止死代码](../rules/dead-code.md)
- 上下文归属：[contexts.yml](../../contexts.yml)、[关系表](../domain/map/contexts.yml)

## 使用说明

- **一行一个 PR，一个 PR 只改一个上下文**（`scripts/checks/context_scope.py`）。相关的几处合成了一行，仍然一个 PR 做完。做完一项，在同一个 PR 里把这一行的 `状态` 改为 `已完成`。
- **先复现，再修。** 每行都写了复现方法。先写一个在 `main` 上失败的测试，再改产品代码；已有严格 xfail 的，修好后去掉 xfail 标记，这是验收的一部分。复现不出来的，停下来在 PR 里写清试了什么，问项目负责人，不凭推断改。
- **每项都要弄坏确认：** 在临时分支上撤掉这一行的关键改动，确认新测试失败、报错看得出原因；撤掉后恢复。PR 里写明撤了什么、哪个测试失败。
- **测试按[测试怎么写](../rules/testing.md)。** 走真实入口，只替换模型、网络、时钟和外部服务；改动行覆盖率 95%。界面改动要真的打开页面操作。
- **会删掉或改坏学生已有数据的行**（`PI-08`），按[难以撤回的事](../rules/working-together.md#做决定)，合入前先问项目负责人。
- **和别的任务单重叠时，以那张单为准。** `PI-13`、`PI-16`、`PI-17`、`PI-18`、`PI-40` 碰的文件会被[资料库检索服务清单](library-search-service.md)搬走或改写：哪张单先合入，另一张在新位置上验收同一个行为，不重复做。
- **要改本清单先问项目负责人**，包括加项、删项、改验收标准。
- **全部完成后**，由没参与的人或 agent 在能跑全部测试的完整环境里逐项核对，通过后删除本文件。

## 现状概览

| 项目 | 现状 |
|---|---|
| 来源 | 整改各单的报告和审查里记下的问题约 100 条，外加用户反馈 1 条；表 8 是更早记下、还没修的问题。逐条在 `main` 上核对：已修好的、归别的任务单的、等项目负责人定的，都不列在表里，见“不在本清单里” |
| 已有严格 xfail 守着的 | 11 个测试、15 个用例，都在写本清单时跑过、仍然失败：引用编号、自己库里的书、重建报失败、名字带斜杠（2 个）、模型列表、未登录读设置、断线后的书目（3 个用例）、损坏的旧事件、删对话后留下的原话和任务链接 |
| 最常见的一类错 | 权限服务没答复，被当成“没有权限”或“没有这本书”。[规则](../rules/conversation-account.md#权限)已定：出错或超时就说暂时查不到、请稍后再试，不当成没有 |
| 第二类 | 同一个资料库在不同地方用不同的标识（`account:kb:名字`、`admin:kb:名字`、`account:<账号>:kb:名字`、`user:kb:名字`），对不上就显示找不到，或者附上两份 |

## 目标预期行为

- **学生第一眼和常用的路径不坏：** 登录页按浏览器语言显示；新建的资料库建好就能打开；刷新后回答和工具行的位置和流式时一样；引用编号点开是模型引用的那本书；重新生成成功的对话有标题。
- **查不到不说成没有。** 权限服务忙、超时或断线时，说暂时查不到、请稍后再试；不显示空清单，不说“不允许”，不悄悄去掉工具。
- **出错说清是什么错。** 供应商拒绝、搜索出故障、识别服务因预算拒绝、配置文件损坏，都要让管理员或学生看得出来，提示跟着界面语言。
- **一个资料库一个标识。** 建库、书目、选书、课程书单用同一种写法。
- **删对话按规则删干净。** [规则](../rules/conversation-account.md#删除重新生成和编辑)已定：来自这段对话的依据和链接也删掉，档位不退回。
- **坏数据只坏它自己。** 旧版留下的损坏事件、名字带斜杠的旧库，只影响那一条，不让整段对话或同目录的其他库打不开。

---

## 表 1：账号与会话（含权限和对话记录）

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `PI-01` | 账号与会话 / 对话标题 | `deeptutor/services/session/turns/executor.py`（约 1334 行）、`turns/title_service.py` | 用户反馈：第一次回答失败，重新生成成功后，对话一直叫 “New conversation”。只有 `not is_regenerate and turn_status == "completed"` 才起标题，重新生成的一轮一律跳过；而起标题的服务本身已经只在标题还是默认值时才动 | 去掉重新生成的限制，同时核对编辑后重答、旁支对话两条路径。测试走真实的发消息和重新生成入口，只替换模型：第一次失败、重新生成成功后有标题；手动改过名的不被覆盖；已有标题的对话重新生成不改标题。弄坏确认：恢复 `is_regenerate` 条件，第一条测试失败 | P0 | 已完成 |
| `PI-02` | 账号与会话 / 对话记录 | `deeptutor/services/session/turns/lifecycle.py` 的 `_publish_live_event`；`turns/executor.py` 调 `_stamp_content_offset` 的地方 | 刷新后工具行错位：工具调用恰好是第 25 个待写事件时，先写库、后标位置，库里这一条没有 `assistant_content_offset`，刷新后工具行跑到回答开头 | 先标位置再发布和写库。复现：24 个正文事件后接一个工具调用，读回库里的事件，带着位置，刷新后的版面和流式时一致；再测第 26、50 个。弄坏确认：把标位置挪回发布之后，测试失败 | P0 | 已完成 |
| `PI-03` | 账号与会话 / 权限 | `deeptutor/access/casdoor_backend.py`（`check` 默认 `raise_busy=False`）、`casdoor_client.py`；`deeptutor/api/routers/knowledge.py` 的 `_require_library_creation`；书目接口 | 资料库多的账号（约 50 个）单次权限检查 1.5–3 秒，超过时限就当成没有权限：建库回 403 “not permitted”、书目 503。后端刚启动几个人同时用时，权限检查超时，`/api/tools` 回 503，有消息发不出去，每次发布后都可能遇到 | 先测清一次检查随资料库数怎么变慢（合成 50 个库，记每一步用时），找出原因再改，PR 写明前后数字。超时或没答复时，建库等单项检查回 503 “暂时查不到，请稍后再试”，不回 403；真被拒的仍是 403。测试：50 个库的账号在时限内拿到结果；权限服务不答复时建库是 503、错误文字不说不允许；真拒绝是 403。弄坏确认：把没答复改回当作拒绝，测试失败 | P1 | 已完成 |
| `PI-04` | 账号与会话 / 发消息 | `deeptutor/services/session/turns/request_preparer.py`（约 485 行，`aallowed_optional_tools` 的 `Busy`）；工具说明的界面文字 | 权限服务没答复时，这一轮去掉全部工具继续回答，学生不知道，以为模型不会查书或搜网页。按[规则](../rules/conversation-account.md#权限)，查不到要说暂时查不到 | 这一轮照常回答，但发一条学生看得见的提示（跟界面语言），说工具这次暂时用不了、可以稍后重试；日志记原因。测试：权限服务不答复时，事件流里有这条提示，回答照常结束；正常时没有。弄坏确认：去掉提示，测试失败 | P1 | 已完成 |
| `PI-05` | 账号与会话 / 发消息 | `request_preparer.py`：`ensure_session`（约 197、280 行）在模型选择等检查（约 435 行）之前 | 新对话第一条消息被拒（如选了没授权的模型），会话列表里多出一个 0 条消息的 “New conversation” | 检查都过了再建会话，或被拒时删掉这一次新建的空会话；已有对话被拒时不动。测试：没授权的模型发第一条消息被拒，列表里没有新会话；已有对话里被拒，对话还在。弄坏确认：恢复先建会话，测试失败 | P1 | 已完成 |
| `PI-06` | 账号与会话 / 错误提示 | `deeptutor/access/casdoor_adapters.py`（“Model selection denied” 等）；`request_preparer.py` 把 `PermissionError`、`LookupError` 原样转成文字的地方；`deeptutor/services/session/organization.py` 的 `validate_parent_assignment` | 不少拒绝提示只有英文；旁支对话的父对话不存在时，错误文字只有一个会话 ID | 学生能看到的拒绝和找不到，都改成跟界面语言的完整句子，说清是什么不行、怎么办；不把内部 ID 当提示。中英日文案检查通过。测试：中文界面下选没授权的模型、旁支对话的父对话已删，各得到中文提示，提示里没有会话 ID。弄坏确认：改回原样转文字，测试失败 | P1 | 已完成 |
| `PI-07` | 账号与会话 / 对话记录 | `deeptutor/services/session/sqlite_store.py` 的 `_legacy_trace_preview_sync` 和读旧事件的地方 | 旧会话的事件里混有不是对象的项时，整段对话打不开（AttributeError）。只有旧版留下的损坏数据会触发 | 跳过坏的那一项，其余照常显示。去掉 `tests/api/test_sessions_event_preview.py::test_an_event_that_is_no_object_does_not_stop_the_conversation_from_opening[answer]` 的 xfail。弄坏确认：去掉跳过，测试失败 | P1 | 已完成 |
| `PI-08` | 账号与会话 / 删除对话 | `deeptutor/services/session/deletion_lifecycle.py`（约 82 行，任务板只响应 `purge`）；学习记录里存 `tm_events`、`mastery_events` 原话的地方；`deeptutor/services/mcp/session_state.py` 的 `loaded_tools.json`；`delete_session_proposals` | 删了对话：任务上还留着链接，点进去 404；学习记录的事件里仍有学生原话的摘录（`learner_said`、`taught`）；对话的 `loaded_tools.json` 不删；课程提议删没删，没有测试能发现。[规则](../rules/conversation-account.md#删除重新生成和编辑)和[掌握度规则](../rules/academic-mastery.md)已定：来自这段对话的依据也删，档位不退回 | 普通删除就去掉任务链接、删掉来自这段对话的原话摘录和 `loaded_tools.json`，档位不变。去掉 `tests/services/conversation_files/test_deleting_a_conversation.py` 里 `test_a_task_does_not_link_to_a_deleted_conversation`、`test_no_words_of_a_deleted_conversation_are_kept` 的 xfail；改掉和规则矛盾的旧断言（`test_deletion_lifecycle.py` 里“普通删除保留链接”、`test_deleting_a_conversation_keeps_teaching_events_and_misconception_evidence`、`deeptutor/learning/tests/test_learning_data.py` 约 533 行起的“事件保留”）；补一个删对话后课程提议被删的测试。改了“删除”连带删什么，合入前先问项目负责人。弄坏确认：任务板恢复只响应 `purge`，测试失败 | P1 | 已完成 |
| `PI-09` | 账号与会话 / 实时推送 | `deeptutor/api/main.py` 用 `@app.middleware("http")` 的几个中间件；`api/routers/calendar.py` 的 `/stream`、`task_board.py` 的 `/events` | 浏览器离开或刷新时，这两个推送接口记 500（“No response returned”），淹没真错误 | 客户端自己断开不记 500，也不记错误级日志。测试：打开推送后断开连接，日志里没有 500 和 “No response returned”；推送里真抛错时仍记错误。弄坏确认：恢复原样，测试失败 | P2 | 已完成 |
| `PI-10` | 账号与会话 / 回合 | `deeptutor/services/session/turns/lifecycle.py` 的 `close` | 一轮刚结束、它的结束回调还没跑的那一瞬间关闭服务，清理任务没被等到 | 关闭时把这种回合的清理也等完。测试：让回合结束和关闭交错（用事件控制先后，不用真实等待），清理一定跑完。弄坏确认：去掉修复，测试失败 | P2 | 已完成 |
| `PI-42` | 账号与会话 / 停止回答 | `deeptutor/services/session/turns/executor.py` 的取消分支、`deeptutor/app/service.py` 的 `cancel_turn_and_wait`；前端收到回合结束事件后更新消息的地方；`web/tests/audit/turn-lifecycle.audit.ts` 的停止用例 | 学生点停止时，如果回答正在写进数据库，回合结束事件里可能没有最终存下的那条消息的编号（`assistant_message_id`），页面就停在点停止那一刻的半段；刷新后读到的却是另一版（有时是完整回答，状态还是“已停止”）。测试整改时 `test_an_answer_that_is_slow_to_store_is_not_stored_again[cancelled]` 在 CI 上缺这个编号；浏览器审计的停止用例点了停止没等服务端确认就放行假模型，也撞上过同一种交错 | 回合结束事件无论停止和保存谁先谁后，都带上最终存下的消息编号，页面以存下的那条为准（内容和状态都一致，刷新前后不变）。后端测试用事件控制先后，覆盖“保存前停止”“保存中停止”“保存后停止”三种，断言事件里的编号就是库里那条。浏览器停止用例改为等服务端确认取消后再放行假模型。弄坏确认：去掉事件里的编号，后端测试失败 | P0 | 已完成 |
| `PI-43` | 账号与会话 / 流式连接 | `deeptutor/access/streams.py` 的 `StreamRegistry.unregister`；`deeptutor/api/stream_guard.py` 的 `StreamGuardMiddleware` 收尾；`tests/api/test_stream_disconnect.py`、`tests/multi_user/test_stream_revocation.py` | 流式连接结束时要从进程内的登记表（用于登出、会话结束、账号停用时立刻断开该账号的流）里删掉自己的租约。现在中间件的 finally 先等几步收尾，`unregister` 也是先等收尾再移除；请求被反复取消（anyio 一类的取消作用域，或关进程时事件循环先关）时，移除这一步走不到，租约永远留在表里。生产的 uvicorn 断开时不取消应用任务，按代码看不触发，但测试里 TestClient 会触发，导致全量测试时 `test_stream_revocation` 24 个失败 | 租约先同步移除、再等收尾，收尾被取消也不影响移除；`revoke()` 照常能找到仍在进行的流。测试：请求被取消（含连续取消）后登记表为空；两文件同进程跑全部通过，不在测试里手动复位登记表。弄坏确认：把移除挪回收尾之后，测试失败 | P1 | 已完成 |
| `PI-44` | 账号与会话 / 对话上下文 | `deeptutor/services/session/model_history.py`（约 124 行，问题与回答配组）；PI-T11 留下的 strict xfail（`tests/services/session/test_conversation_context_assembly.py`） | 学生停止回答后，半截回答没有和它的问题配成一组：只有带完整 `model_turn` 的回答或学务回答才会配组。对话长到要把旧历史压成摘要时，问题被压进摘要，半截回答被接在摘要后面，模型看到的上下文末尾是“摘要 + 半截回答”，不知道它在答哪个问题 | 停止后的半截回答和它的问题配成一组，压缩历史时一起保留或一起进摘要；完整回答、学务回答的配组不变。测试走真实的回合入口和 `ContextBuilder`，去掉 PI-T11 的 xfail 后通过；PI-T11 随之改为已完成。弄坏确认：恢复原配组条件，测试失败 | P2 | 已完成 |
| `PI-45` | 账号与会话 / 回合 | `deeptutor/services/session/turns/executor.py` 的取消分支和收尾、`deeptutor/services/session/turns/lifecycle.py` 的 `_turn_task_done`、`deeptutor/app/service.py` 的 `cancel_turn_and_wait`；`tests/app/test_multiworker_turn_application.py` | 取消一个正在等学生回复（`waiting_input`）的回合时，`cancel_turn_and_wait` 说会等持有回合的 worker 清理完，实际只等到回合写成终态、租约释放，再多等一个轮询间隔。取消这条路上租约在发出回合结束事件之前就释放了，worker 之后才关事件尾流、把回合从本地执行表删掉、退出数据活动锁，所以函数返回时本地清理可能还没做完。`test_remote_cancel_waits_for_waiting_turn_teardown` 因此偶发失败 | 取消的回合把租约留到本地清理全部做完（任务结束回调里）再释放；正常完成和失败的回合仍在回合结束事件前释放，好让下一轮马上能开始。原测试一字不改，连跑 30 次通过；另加一条测试把 worker 卡在清理中，断言此时租约仍在、`cancel_turn_and_wait` 没有返回。弄坏确认：恢复取消路径原来的释放位置，新测试失败。其他回合生命周期测试和不需 Redis 的 runtime-integration 测试照过 | P1 | 已完成 |

## 表 2：证据

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `PI-11` | 证据 / 资料库 | `deeptutor/api/routers/knowledge.py` 的 `create_knowledge_base`；`deeptutor/services/workspace/knowledge.py` 的 `qualified_kb_id`；`deeptutor/access/casdoor_resources.py` | 管理员新建资料库后，页面说 “This knowledge base could not be found…”，其实建好了（8 次 8 次出现）。建库返回 `account:kb:名字`，书目里是 `admin:kb:名字`，对不上。普通账号没测过 | 建库返回的标识和书目、打开、上传用的一样。测试走真实的建库接口：管理员和普通账号各建一个库，用返回的标识马上打开、列书、上传都成功。浏览器里实际新建一次，不出现找不到。弄坏确认：恢复原来的返回值，测试失败 | P0 | 已完成 |
| `PI-12` | 证据 / 资料库 | `deeptutor/api/routers/knowledge.py` 的重建和上传完成处；`tests/api/knowledge_router/test_reindex.py` | 重建或上传后，索引已发布、能搜到，但保存“完成”记录失败时，任务、进度和库状态都报 error。原来只对已删掉的 LightRAG 引擎区分“已发布” | 索引已发布的，记录失败只记警告并重试写记录，任务和库状态是完成。去掉 `test_reindex_task_does_not_report_a_published_version_as_failed_when_bookkeeping_fails` 两个用例的 xfail。弄坏确认：去掉“已发布”的判断，测试失败 | P0 | 已完成 |
| `PI-13` | 证据 / 书目 | `deeptutor/access/casdoor_adapters.py` 的 `_visible_resource`、`list_books`、`list_libraries`、`book_info`；正文和来源页的提示文字 | 列出资料库之后权限服务才断线，书和库被跳过，`book_info` 返回空，等于说“没有这本书”；正文说 “Document is not available”，来源页说 “unavailable or access was revoked”，没说是权限服务忙 | 没答复不当成拒绝：列表报暂时查不到，`book_info` 报忙；正文和来源页说暂时查不到、请稍后再试。没有放行。去掉 `tests/evidence/test_catalog.py::test_an_outage_after_listing_is_not_an_empty_shelf` 三个用例的 xfail，再补提示文字的测试。弄坏确认：把没答复改回拒绝，测试失败 | P1 | 已完成 |
| `PI-14` | 证据 / 资料库 | `deeptutor/access/casdoor_resources.py` 的 `child(root, key)`；删库接口 | 旧版留下的、名字带斜杠的资料库：列表正常，但同一目录里的其他库打不开（404），它自己也删不掉。生产上没有这种名字 | 带斜杠的旧名只影响它自己，并能删掉。去掉 `tests/api/knowledge_router/test_deletion.py` 里两个测试的 xfail。弄坏确认：去掉修复，测试失败 | P2 | 已完成 |
| `PI-15` | 证据 / 资料库 | `knowledge.py` 上传时解析裸名 `default` 的地方；`knowledge_catalog()` | 修“默认”这类词的后续（#103）：上传到裸名 `default` 时，若管理员共享了一个同名的库，仍存进自己的默认库；别名路径上调 `knowledge_catalog()` 偏慢（22 个工作区约 0.7 秒），只需要库名 | 先写测试确认第一条的实际去向，再按 #103 的原则改：一个名字只指一个库，有同名库时不落进默认库。第二条改成只读库名，PR 写明前后用时。弄坏确认：恢复原写法，测试失败 | P2 | 已完成 |
| `PI-16` | 证据 / 书目 | `book_info` 和读书的地方 | ① 换了文件但没重建索引时，`book_info` 仍给旧目录和旧页码（重建后正常）；② 资料库里指向库外的软链接，文件名仍可查到，内容读不出来；③ 空白 PDF 的正文返回 “--- Page 1 ---”，没当成没有文字 | ① 先查是否有意，写进 PR；不是有意的，标出“需要重建”。② 库外的软链接不出现在书目里。③ 没有文字的页按没有文字处理。各一条测试。弄坏确认：每条撤掉修复，对应测试失败 | P2 | 已完成 |
| `PI-17` | 证据 / 学生资料检索 | 读共享目录 `kb_config.json` 的地方；教材一侧的提示 | 授权之后共享目录的 `kb_config.json` 写坏，连学生自己的资料也列不出（说自己的资料搜不了），教材一侧只说没有选中资料库，不说读取失败。只在假权限服务下见到 | 坏的共享配置只影响共享的库，自己的资料照常；提示说读取失败。测试用真实的读取入口和一个写坏的文件。弄坏确认：恢复原样，测试失败 | P2 | 已完成 |
| `PI-40` | 证据 / 检索；共享服务 / 普通模式 | 资料库检索返回结果的地方（`deeptutor/services/rag/pipelines/library_search/`）；`deeptutor/tools/builtin/__init__.py` 的 `_rag_visual_model_message`（约 530 行）和 `resolve_for_rag`（约 540 行） | 普通检索不会把书里的图交给模型：没有检索引擎返回 `visual_asset_id`，把图交给模型的那段走不到，只有点名图号或页码时才发。检索途中被撤权，`resolve_for_rag` 抛错，已找到的文字也丢了（也在这条走不到的路径上）。项目负责人已定：一轮检索本来就应该返回检索到的图 | 分两个 PR，各改一个上下文：证据一侧，检索命中的段落带着它的图时，结果里带 `visual_asset_id`；普通模式一侧，把这些图交给模型。撤权分支保留：检索途中被撤权，已找到的文字照常给模型，只是不带被撤的图。测试用合成的书和图走真实的检索和工具入口：带图的段落命中后，模型收到这张图；不带图的不发；撤权时文字还在、图不在。验收只到功能接通、有测试；图对回答好不好的效果另做评测，不在本行。证据一侧（检索结果带 `visual_asset_id`）由[资料库检索服务清单](library-search-service.md)的 `LSS-04` 完成，本单不再单独修；普通模式一侧（把图交给模型，以及检索途中被撤权时 `resolve_for_rag` 不丢已找到的文字、只去掉被撤的图，用真实的权限替身测）仍按本行做，在 `LSS-04` 合入后开工。弄坏确认：证据一侧不返回 `visual_asset_id`，或普通模式不发图，测试失败 | P1 | 待做 |
| `PI-41` | 学务 / 课程；证据 / 书目 | `deeptutor/learning/course_draft.py` 生成书单处（`"available": bool(source.available)`，约 1209、1516 行）及课程书单的读取 | 资料库主人收回共享或删掉书后，课程草稿和书单里已附上的书仍标“可用”，学生点开阅读或让讲解查这本书时才失败 | 读取书单时按当前权限重新判断：没有权限或书已删除的，保留在书单里，标为不可用并说明原因（收回共享 / 已删除）；恢复共享后自动变回可用；不从书单里删除。测试用真实的授权与书目对象：收回、删除、恢复三种情况各一条。弄坏确认：去掉重新判断，测试失败 | P2 | 已完成 |

## 表 3：学务

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `PI-18` | 学务 / 建课选书 | 课程草稿的挑书和候选（`api/course_draft` 对应的产品代码）；`mastery_status` 给模型的候选 | 自己库里的书：挑书存 `account:<账号>:kb:<库>`，候选用 `user:kb:<库>`，挑过的书在材料里不打勾，再勾会附上两份。`mastery_status` 给模型的候选只有裸库名，模型照抄去添加会被拒 | 挑书、候选和给模型的候选用同一种标识，模型照抄能加上。去掉 `tests/api/course_draft/test_picked_books.py::test_a_picked_book_of_an_own_library_is_its_candidate` 的 xfail；补一条：模型用 `mastery_status` 给的候选添加，成功且不重复。弄坏确认：恢复原标识，测试失败 | P1 | 已完成 |
| `PI-19` | 学务 / 建课 | `mastery_status` 列资料的地方 | 权限服务断线时，`mastery_status` 给空的资料清单，不说原因（草稿接口回 503 是对的） | 断线时告诉模型暂时查不到资料、请稍后再试，不给空清单。测试：权限服务不答复时，工具结果里有这句、没有空清单。弄坏确认：恢复空清单，测试失败 | P1 | 已完成 |
| `PI-20` | 学务 / 掌握度 | `deeptutor/capabilities/mastery/choices.py` 的 `recover_options_from_turn`（约 259 行） | 两个题干一个是另一个的开头就算同一题：同一轮有 “Which?” 和 “Which river is the longest?” 时取到后一张卡的选项，该判对的答案没被批改。只影响没存选项文字、题干很短的旧卡 | 题干完全相同才算同一题。测试用上面的例子。弄坏确认：恢复前缀匹配，测试失败 | P2 | 已完成 |
| `PI-21` | 学务 / 判题 | `deeptutor/api/routers/quiz_judge.py` 取图的地方 | 取不到的本站图片（别人的、已删的），把站内地址原样发给外部模型，供应商可能因此拒绝整次判题（推测，没用真供应商试）；判题取图不查对话是否正在删除（附件下载接口会查）；客户端连上没发请求就断开时，没有收回当前账号 | 取不到的图不发给模型，判题照常进行并说明少了哪张；正在删除的对话里的图不取；断开时收回账号。各一条测试，模型用替身。弄坏确认：撤掉每处修复，对应测试失败 | P2 | 已完成 |

## 表 4：用户界面

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `PI-22` | 用户界面 / 阅读 | `web/components/workspaces/WorkspaceNavigation.tsx` 的 `ScopeCanonicalizer` | 阅读页选中一本书后，网址连改两次；第二次之前点「阅读」，地址里补写 `dt_workspace` 的 `router.replace` 取消了刚开始的跳转，点了没反应（本机间隔约 0.1 秒，网慢时可能更长） | 补写工作区不取消正在进行的跳转。组件测试：跳转开始后再触发补写，最终停在点击的目标页；浏览器里实际点一次。弄坏确认：恢复原写法，测试失败 | P1 | 已完成 |
| `PI-23` | 用户界面 / 对话 | `web/features/chat/components/ChatWorkspace.tsx`（约 950 行，`shell.chat.replyDone`） | 被后端重启打断的回答，读屏念 “Reply complete”，和页面上的中断提示矛盾 | 回答中断、失败或被停止时，读屏念对应的状态，不念完成；正常结束仍念完成。中英日文案检查通过。测试各状态一条。弄坏确认：改回只看流是否结束，测试失败 | P1 | 已完成 |
| `PI-24` | 用户界面 / 对话 | `web/core/turn/saved-visual.ts` 的 `readVisual`；`web/core/turn/message-content.ts` 的 `normalizeMessageContent` | 旧对话里的图只有 `render_type`、没有 `payload.data` 和 `code.content` 时，`JSON.stringify(undefined)` 返回空值，接着 `.trim()` 抛 TypeError，可能让旧对话打不开；`normalizeMessageContent([null])` 显示 “null” | 缺内容的图不显示、不抛错；空项不显示。单元测试各一条，再用一段含这种图的对话渲染整页。弄坏确认：撤掉修复，测试失败 | P1 | 已完成 |
| `PI-25` | 用户界面 / 标题栏 | 对话页标题栏 | 手机 390 宽：账号有课程时，标题栏多出「选择课程」，对话标题只剩一个字母。820 宽时标题栏 4 个按钮折成两行 | 390 宽时标题至少显示几个字，按钮不挤掉标题；820 宽一行放下。在 `web/tests/e2e/chat-header-overlap.audit.ts` 加“有课程的账号”这种情况，320、390、820、1440 四种宽度都过。弄坏确认：恢复原布局，测试失败 | P1 | 已完成 |
| `PI-26` | 用户界面 / 写作面板 | 写作面板的“展开” | 编辑器没加载完就点“展开”，会请求打开写作标签两次（看来只是把同一标签叫到前面，没在真实面板验证）。现有测试等编辑器加载好才点 | 先在真实面板复现；确有两次请求的，只请求一次。测试在编辑器加载完之前点“展开”。复现不出来的，在 PR 里写明，补上这个时刻的测试 | P2 | 已完成 |
| `PI-46` | 用户界面 / 对话输入框 | `web/components/chat/home/ComposerInput.tsx`；`web/components/editor/MarkdownEditorImpl.tsx`；`web/components/editor/useLazyMarkdownEditor.ts` | 输入框先显示普通文本框，编辑器懒加载完再替换。替换时文本框在一次提交里被删掉，编辑器却要到之后的 effect 里才建好、拿到焦点，中间按下的键落到 body 上丢掉。学生刚打开页面就打字会碰上；CI 上 `composer-editor-swap-typing` 时有时无地得到 `abcef` | 项目负责人定：输入框只用编辑器，随页面一起加载，去掉懒加载和占位文本框。编辑器在 layout effect 里建好并拿到焦点，之前的服务端渲染只有不可输入、`aria-busy` 的外框。`composer-editor-swap-typing` 改写成“页面打开后立刻逐键打字不丢”；输入法、Compose 标签页、手机键盘和对话输入的测试按默认顺序和几个种子都过。弄坏确认：恢复懒加载替换，新测试失败。对话页体积从约 1,539 KB 增到 3,103 KB，预算相应调高，体积优化另做 | P1 | 已完成 |

## 表 5：讲解

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `PI-27` | 讲解 / 配置 | `tutor/plugin/tm/infra/registry.py` 的 `model_has_vision`、`ModelRegistry.load`；`tutor/service/tm_service/config.py` | 模型能力表内容损坏时照常启动，所有模型都当作不能看图，没有报错。模型登记表或阀门的 JSON 损坏时，报错不说是哪个文件；登记表是列表时报 AttributeError | 能力表读不出或格式不对，启动时报错并拒绝启动，报错写明文件路径；登记表和阀门损坏、类型不对时，报错写明哪个文件、哪里不对。测试各一条。弄坏确认：恢复读不出就当不能看图，测试失败 | P1 | 已完成 |

## 表 6：通用服务（普通模式、工具、设置、搜索、文字识别）

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `PI-28` | 共享服务 / 设置 | `deeptutor/api/routers/settings.py` 的公开读取 `GET /api/settings/ui` | 没登录时回 401：读主题要先有账号，登录页拿不到语言，只能显示英文。每个学生第一眼看到的就是登录页 | 访客回 200，语言按浏览器；主题用默认的 Clearity，明暗跟随用户系统（`prefers-color-scheme`，接口给 `system`），不读部署方存的任何设置。去掉 `tests/api/settings_router/test_public_read_and_permissions.py::test_sign_in_page_reads_its_language_before_anyone_signed_in` 的 xfail；改掉同文件 `test_visitor_gets_the_browser_language_and_nothing_about_the_deployment` 里期望管理员主题（`dark`）的断言，改为期望 `system`，并且管理员存了别的主题时访客也拿不到。浏览器里退出登录：中文浏览器看到中文登录页，系统切成深色时登录页跟着变深。弄坏确认：恢复要求账号，或改回读管理员的主题，测试失败 | P0 | 已完成 |
| `PI-29` | 共享服务 / 普通模式 | `deeptutor/agents/loop/citation_numbers.py`（约 258 行，`_emitted_row_markers`） | 引用编号对到别的书：资料正文里以下一个编号开头的行（如参考文献页的 `[2] …`）被当成下一条来源，学生点开 `[4]` 是另一本书。只在一个引擎上实测过，其他引擎共用这段 | 只认来源行本身的编号，正文里的不算。去掉 `tests/agents/chat/test_citation_numbers_of_real_sources.py::test_a_page_of_references_does_not_take_the_number_of_the_next_row` 的 xfail。弄坏确认：恢复原判断，测试失败 | P0 | 已完成 |
| `PI-30` | 共享服务 / 普通模式 | `deeptutor/agents/loop/loop_host.py` 的 `check_finish`、`redirect_finish`；`loop_state.py` 的 `_join_answer_parts` | 学习模式里“关于我”没存上时，会让模型补写一次，前后两段回答直接接在一起，中间没有空格或换行。拼接本来是给“输出到上限后接着写”用的 | 补写的一段和前一段之间分段；输出到上限的续写仍然直接接上。测试两种情况各一条，模型用替身。弄坏确认：恢复直接拼接，第一条测试失败 | P1 | 已完成 |
| `PI-31` | 共享服务 / 设置 | `deeptutor/services/llm/cloud_provider.py` 的 `fetch_models`、`local_provider.py` | 管理员拉取模型列表时，供应商回 401、500 或连不上，页面得到 200 和空列表，看不出是密钥错了 | 接口和拉取函数删除，全仓找不到引用；模型页的发现列表不受影响 | P1 | 已完成 |
| `PI-32` | 共享服务 / 网页搜索 | `deeptutor/services/search/providers/tavily.py`（`data.get("results", [])`） | Tavily 返回 200 但缺 `results` 时，被当成没有结果。它是默认搜索链的最后一家，学生看到“没查到”，看不出是搜索出了故障。Exa 同样情况会报错 | 缺 `results` 时按故障处理，和 Exa 一致。测试：真实请求打到假服务，返回缺字段，得到故障而不是空结果。弄坏确认：恢复默认空列表，测试失败 | P1 | 已完成 |
| `PI-33` | 共享服务 / 文字识别 | `deeptutor/services/ocr/provider.py` 的 `_convert` | 配了云端引擎但它们都不可用时，自家服务因预算或没配置而拒绝的原因被盖掉，学生只看到 “OCR could not complete this document.” | 把自家服务拒绝的原因带出来，学生看到能看懂的原因（预算用完、没配置）。测试：云端不可用、自家服务因预算拒绝，看到预算的提示。弄坏确认：恢复原写法，测试失败 | P1 | 已完成 |
| `PI-34` | 共享服务 / 文字识别 | `deeptutor/services/ocr/__init__.py` 的导入链；`deeptutor.services.ocr.prepare` | 每份扫描件多等约 0.6 秒：准备页面的子进程导入 `prepare` 时连带载入整套服务（约 0.7 秒，单独的 `pdf_backend` 约 0.07 秒） | 准备代码移出这条导入链。测试：在新进程里导入 `prepare`，不载入服务模块（查 `sys.modules`）。PR 写明前后用时。弄坏确认：把导入加回去，测试失败 | P2 | 已完成 |
| `PI-35` | 共享服务 / 技能 | `deeptutor/services/skill/service.py` 的 `_validate_tag_list` | 保存技能时带不合规的标签（如 `bad/tag`），接口返回成功，标签被悄悄丢掉 | 不合规的标签回 400，说明哪个标签、规则是什么；读旧文件时照旧跳过坏标签。测试走保存接口。弄坏确认：恢复悄悄丢掉，测试失败 | P2 | 已完成 |
| `PI-36` | 共享服务 / 工具 | `deeptutor/services/mcp/user_config.py` 的 `load_user_mcp_config` | 学生自己的 MCP 设置文件不是 UTF-8 时直接抛错（`UnicodeDecodeError` 不在捕获的类型里）；别的坏文件都当作空设置。现有测试规定账号侧的 ValueError 要抛出来 | 先看学生现在会看到什么，写进 PR；按坏文件处理，学生看到设置文件读不出的提示，不让整页出错。测试用一个非 UTF-8 文件。弄坏确认：恢复原样，测试失败 | P2 | 已完成 |
| `PI-37` | 共享服务 / 事件总线 | `deeptutor/events/event_bus.py`；`deeptutor/api/main.py`、`deeptutor/runtime/orchestrator.py` 的调用 | 事件总线换了事件循环后，`queue.get()` 出错立即重试、不让出，会卡住整个进程。正式服务只有一个循环，目前碰不到；产品里没有人订阅这条总线，`EventBus.reset()` 也没有调用者 | 先确认没有订阅者，按[死代码规范](../rules/dead-code.md)整个删掉，连同发布方和只测它的测试；确有用处的，改成 `start()` 新建队列、`publish()` 先启动再放事件，测试“两个事件循环先后启停都收到事件”。弄坏确认：删除的，死代码检查和全部测试通过；修复的，撤掉修复后测试卡住超时失败 | P2 | 已完成 |
| `PI-38` | 共享服务 / 安全防护 | `deeptutor/api/security_guard.py`；`deeptutor/api/main.py` 里挂它的地方；`deeptutor/services/config/runtime_settings.py` 的开关；`requirements/guard.txt` 和生成它的源头；`pyproject.toml` 里相关的项；`.github/workflows/ci.yml` 的 `security-guard` 任务和路径过滤；`.github/workflows/dead-code-report.yml`；`deeptutor/api/README.md`；`tests/api/test_security_guard.py`，以及 `tests/test_ci_workflows.py`、`tests/test_packaging_metadata.py`、`tests/checks/test_dead_code_report.py` 里提到它的地方 | 安全防护中间件（fastapi-guard，限流、封禁）默认关闭；生产的 Python 3.15 自由线程版装不了它，README 写的在容器里开启的方法不成立。项目负责人已定：删掉，限流以后在 Cloudflare 上做，不在应用里做 | 按[死代码规范](../rules/dead-code.md)整个删掉，不留开关和转发；CORS 等仍在用的中间件不动。`git grep -i "security_guard\|fastapi-guard\|fastapi_guard\|guard.txt"` 在代码、配置、CI 和文档里找不到（git 历史除外）；测试整改（已完成，见 git 历史）里让 CI 跑安全防护测试的那一项是历史记录，不改。死代码检查、规则写法检查和全部测试通过；本机起一次后端，接口照常应答 | P1 | 已完成 |
| `PI-39` | 共享服务 / 打包 | `scripts/build_modules.py`、`check_minimal_install.py`、`check_module_install.py`、`install_validation.py`；`MANIFEST.in` 里列它们的行；`ci.yml` 里构建功能包 wheel 的步骤；`tests/modules/test_source_distribution.py`、`tests/checks/test_gate_scripts.py` 等只测它们的测试；`docs/development.md`、`deeptutor/modules/README.md` 里讲分模块打包的地方 | 分模块打包现在打不了包：只装核心包跑不起来（普通对话会加载资料库模块），`build_modules.py` 生成的依赖是空的、测试发现不了。Gradus 只发完整镜像。项目负责人已定删掉。死代码清单的 `FN-09` 是同一件事，随本行删 | 先列出每个脚本的调用方，写进 PR。只给分模块打包用的脚本、CI 步骤、测试和文档删掉；镜像和本机安装还在用的保留，不在本行删：模块清单（`deeptutor/modules/`）、`requirements/modules/`、`scripts/install_extras.py`、`scripts/sync_module_requirements.py`。镜像能照常构建，CI 全过；`FN-09` 在同一个 PR 里标为已完成 | P2 | 已完成 |

## 表 7：只缺测试（产品行为对，没有测试守着）

这些地方现在的行为是对的，或者走不到，但改坏了没有测试会失败。按[测试怎么写](../rules/testing.md)补；每条弄坏确认：把被测行为改坏，新测试失败。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 缺什么 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `PI-T01` | 学务 / 填空 | `deeptutor/learning/fill_blank_worker.py` | 常驻子进程的内存上限（`RLIMIT_AS`）和每题 CPU 限额没有测试 | 在子进程里分别超内存、超 CPU，只有这一题失败，下一题照常 | P2 | 已完成 |
| `PI-T02` | 共享服务 / 文件读取 | `tests/utils/test_bounded_documents.py` | 启动时第一次清理残留目录没有测试（只测了第二次） | 启动前放一个够旧的残留目录，启动后马上被删；新的不删 | P2 | 已完成 |
| `PI-T03` | 证据、共享服务 / 测试 | `tests/services/rag/tm_blocks/test_vendor_schema_gate.py` 约 87 行、`tests/services/llm/test_public_exports.py` 约 4 行、`tests/services/rag/test_visual_assets_loader.py` 约 58 行 | 断言太弱，被测行为坏了也能过 | 改成断言具体结果；一个 PR 只改一个上下文 | P2 | 已完成 |
| `PI-T04` | 用户界面 / 浏览器测试 | `web/tests/e2e/` | 没有浏览器测试的：模型报错时学生看到什么；进程丢失后点重试；手机上滚动课程来源列表。`mobile-keyboard.audit.ts` 有 3 处固定等待（`waitForTimeout`）；自己的机器上跑时 Casdoor 数据卷有残留 | 补三条测试，放进 CI 的浏览器任务；固定等待改成等条件；本机跑完清掉数据卷，`docs/development.md` 写明 | P2 | 已完成 |
| `PI-T05` | 共享服务、账号与会话 / 测试 | `tests/agents/chat/test_agent_loop_provider_errors.py::test_cold_start_stalled_provider_settles_with_bounded_retries`（1 秒总时限）；`tests/services/session/test_academic_courses.py` 的 second_click、late_click（读到上一张卡的等待状态后只等 0.05 秒）；`tests/app/test_multiworker_turn_application.py::test_an_answer_that_is_slow_to_store_is_not_stored_again[cancelled]`（CI 上缺 `assistant_message_id`） | 机器忙时失败。最后一个要先分清是测试等得不对，还是停止和保存交错时消息编号真的会丢；是产品问题就停下来报给项目负责人加行 | 等条件，不靠时间；不调高时限。本机按 CI 的 worker 数连跑 50 次全过 | P1 | 待做 |
| `PI-T06` | 共享服务 / CI 与检查 | `scripts/checks/diff_coverage.py` 的 `EXCLUSION_MARKER`；`web/scripts/i18n_audit.mjs`；`web/scripts/route_budgets.mjs`；`.github/workflows/ci.yml`；`tests/test_ci_workflows.py` | `# pragma: no coverage` 不写原因也能通过（结尾的 `\b` 让它不算标记，覆盖工具却照样排除）；`i18n_audit.mjs` 不扫 `web/context/`（`QuizFollowupContext.tsx` 有界面文字）；`route_budgets.mjs` 的首页跳转、公共部分上限、`/settings` 上限、缺文件按 0 算都没人守，也不在 CI 跑；`runtime-integration` 的 Redis 和桥接两步没有 `if: ${{ !cancelled() }}`，Redis 镜像没固定摘要，`flask`、`requests` 没固定版本，路径过滤漏了 `tests/_support/` | 每条检查各加一个会让它失败的样例；CI 改动和 `tests/test_ci_workflows.py` 一起改 | P2 | 已完成 |
| `PI-T07` | 账号与会话 / 回合 | 回合的事件流和用量 | 出错事件自带 completed 状态时应改成 failed；用量记录结束后没有复位；结束事件先于落盘发给页面、取消时覆盖已结束的状态、实时事件去重、离开的订阅者没清掉、队列关闭时已结束却不补结束事件 | 每种情况一条测试，走真实的回合入口 | P2 | 已完成 |
| `PI-T08` | 账号与会话 / 权限 | `tests/access/`；`tests/casdoor_fake.py`；`casdoor_backend.py` 的 `_knowledge_scope` | 共享库列表忽略权限服务的拒绝时没有测试失败；资料库授权多给写权限；路由层和写入层两道“管理员不能被分配”；保存时核对账号身份；默认授权按名字子串认人、漏掉建库权限；删除权限不记审计、操作者传错、`grant_set` 日志缺失；修复后不核对结果、写入没确认也当成功。假权限服务的 `enforce` 只看第一个资源、不看 `isEnabled` 和 model，比真服务宽松 | 先把假服务改得和真服务一样严，再逐条补测试；改严后原来的测试有失败的，逐个判断是测试错还是产品错，产品错的停下来报给项目负责人 | P2 | 已完成 |
| `PI-T09` | 学务 / 迁移和判分 | 课程迁移、判分 | 迁移：规划后库已变化仍写入、不核对这一轮属于该会话、未完成的轮也迁移；判分：模型说 `supported=false` 仍放行、题号对不上、引文归一化后为空仍放行 | 每种情况一条测试；发现产品确实这样做的，停下来报给项目负责人加行 | P2 | 已完成 |
| `PI-T10` | 证据 / 附件识别 | `tests/` 里附件识别的测试 | 旧的一次识别被取代时会不会清空当前的检索分块；重试成功后上一次的产物文件没删；同一次识别被两个请求同时取回，后到的会不会删掉已完成的产物 | 每种情况一条测试。若[资料库检索服务清单](library-search-service.md)的 `LSS-20` 先合入，在新位置补 | P2 | 已完成 |
| `PI-T11` | 账号与会话 / 对话 | 对话上下文的组装 | 停止后的半截回答没有显式接在它的问题下面；侧边对话带上自己以前的图片；旧图片取自别的分支；结束帧里的用量丢失 | 每种情况先核对产品行为，再补测试；产品确实有问题的，停下来报给项目负责人加行 | P2 | 已完成 |

## 表 8：早先记下、还没修的问题

早先记下的问题逐条在写这张表时的 `main` 上核对过：已修好的、已经过时的、归别的任务单的不列，编号留空（见“不在本清单里”）。这些都还没有严格 xfail 守着，复现方法写在各行；读代码得出、没有复现过的，写明了。依赖别的任务单的，写在验收标准末尾。

| 编号 | 所属上下文 / 模块 | 目标文件 / 范围 | 现状与具体问题 | 验收标准 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| `PI-47` | 用户界面 / 答案显示 | `web/core/answer/latex-normalize.ts` 的 `plausibleMathBody`（约 191 行）。导出文件的判定（`deeptutor/capabilities/academic/export/spans.py` 的 `_between_prices`）属于学务，只作对照，不改 | 中文写法（“$5 到 $10”“每件$5到$10”）已按原文显示，剩两种英文写法：`from $5 to $10 each` 被当成公式 `5 to`，规范化还吃掉空格，变成 `to$10`；`$5-$10` 被当成公式 `5-`。原因：判定只把 3 个字母以上的英文单词当散文，`to` 只有两个字母，`-` 被当成运算符。已复现：用 vitest 跑 `processMarkdownContent`，再经 remark-math 解析，看产出的公式节点。导出 Word、PDF 时已经认得价格 | 两个价格之间是英文介词或连字符时不当公式，`$5x$`、`$n$ 到 $m$`、`$x-1$` 仍显示成公式；判定写法可以参照导出那条，只改网页这一侧。测试覆盖这几种写法，笔记页和讲解页各一条。弄坏确认：恢复原来的判定，`from $5 to $10` 和 `$5-$10` 的测试失败 | P2 | 待做 |
| `PI-48` | 用户界面 / 引用；共享服务 / 普通模式 | 普通模式回答里来源的显示；上传后“正在识别”的提示 | 普通模式问资料库里的内容，答案和页码都对，但只写成“某文件第 4 页”，点不开；接口返回里带了来源和页码。当时测试的资料库是脚本带上的，没从界面菜单选过，还没从界面复现。另外首次上传后，“正在识别”旁边同时显示“这个知识库当前不可用。”，约 2 秒后消失。引用编号对到别的书是另一个问题，本单 `PI-29` 已修 | **先从界面选资料库复现**，复现不出来就停下来问项目负责人。复现后查清是后端没给引用编号还是界面没渲染，写进 PR；按查到的那一层改，另一层不动，所以只有一个 PR、只改一个上下文。修好后引用能点开到那一页；识别中不再显示“不可用”。测试走真实页面。弄坏确认：去掉修复，测试失败 | P1 | 待做 |
| `PI-49` | 共享服务 / 文件预览 | `deeptutor/services/office_preview.py` 的 `_input_filter`（约 247 行） | 没下载完、文件头坏掉的 `.doc`、`.xls`，或改了扩展名的网页，会被 LibreOffice 当纯文本转换，得到几十到几百页乱码 PDF，还算成功。`.ppt` 已按文件头指定导入格式修好 | 先查乱码会不会进对话附件的正文或资料库索引，写进 PR。`.doc`、`.xls` 照 `.ppt` 的做法按文件头指定导入格式；文件头不对的，按读不了处理，说明原因。测试各用一个坏文件。弄坏确认：去掉 `.doc` 的判断，测试失败 | P2 | 待做 |
| `PI-50` | 账号与会话 / 权限测试替身 | `tests/casdoor_fake.py` 的 `InMemoryCasdoorBackend._run`（约 86 行）；对照 `deeptutor/access/casdoor_backend.py` 的 `_run`（约 497–502 行）；把 `asyncio.to_thread` 换成同步执行的测试（课程草稿、书目、识别队列等） | 线上的权限服务在事件循环里被同步调用时报 `sync_on_event_loop`，测试替身特意跳过了这个检查。之前因此有一处同步查权限的改动过了 CI，在测试环境才暴露。测试整改期间收紧了替身的策略比对、换了假时钟，这项仍没加 | 替身和线上一样，在事件循环里同步调用时报 `sync_on_event_loop`。因此失败的测试改成真的放进线程，不改产品代码去迁就。补一条长扫描书走 `status_with_library` 的测试。弄坏确认：把 `deeptutor/api/routers/attachments.py`（约 115–116 行）里 `is_saved` 或 `status_with_library` 任一处的 `asyncio.to_thread` 改回同步调用，都有测试失败 | P1 | 待做 |
| `PI-51` | 证据 / 补搜网页 | `deeptutor/adapters/tm_service/retrieval_search_v5_runtime.py` 的 `classify_kb_search`（约 200 行）；判定的日志 | 资料库里只有相近主题、没有答案时，不会上网查：最高的精排分过了门槛就算“够用”，精排分只说明主题相近，不说明有答案，也不看时效。例：问某个新版本的编程语言有什么新特性，没有上网。问“最新的指南改了没有”时，依据教材引用的旧版就说“没有改” | 分两步。先在日志里记每次判定的最高分（不记检索词原文），用三类问题对照：资料能答的、只有相近主题的、问最新情况的，结果写进 PR。再按结果提改法，给项目负责人看过再改判定。问“最新”时由证据决定要不要上网核对版本；查不到新版，讲解只说依据哪一版，不下“没有改”的结论。弄坏确认：第二步合入后，恢复旧判定，“只有相近主题”的那组测试失败。依赖：[资料库检索服务清单](library-search-service.md)的 `LSS-11`（补搜条件）先合入 | P1 | 待做 |
| `PI-52` | 证据 / 错误原文 | `deeptutor/services/rag/embedding_binding.py`（约 265 行，`"answer": str(exc)`）、`query_rewrite.py`（约 136、188 行）、`source_visuals.py`（约 439 行） | 这几处出错时把异常原文放进结果的 `answer`、`content` 或说明里。工具出口已经拦住，学生看不到，但原文仍会进日志和交给模型的材料。读代码得出，没有逐条复现 | 改成错误类别，原文只进日志的脱敏字段。要删的外围检索引擎不改，随[死代码清单](../DEAD_CODE_REMEDIATION.md)删。`embedding_binding.py` 会随[资料库检索服务清单](library-search-service.md)搬走或删掉，不在这里改。每处一条测试：出错时结果里只有类别，没有异常原文。弄坏确认：恢复一处 `str(exc)`，测试失败。依赖：资料库检索服务清单完成后，再看剩下的 `query_rewrite.py`、`source_visuals.py` 两处还在不在，还在就照本行改 | P2 | 待做 |
| `PI-55` | 讲解 / 学科 | `tutor/plugin/tm/services/bridge.py` 的 `_search`（约 565 行，按候选覆盖 `discipline`）；`tutor/plugin/tm/services/discipline.py` 的 `retrieval_scope`（约 45 行）；`tutor/plugin/teaching_pipe.py` 约 717 行先等学科判断的地方 | 学科有三个用处：共享课本库按书的学科标签过滤；写作器的记号表、引用格式和人设；选写作模型。规划器在检索请求里填学科（`criteria.discipline`），但外部模型对学科拿不准时，`_search` 按它的前两个候选各搜一次，把规划器填的盖掉。每轮还要先等学科判断（最多 4 秒）才开始规划 | 检索只认规划器填的学科，没填就不限学科；`retrieval_scope` 和按候选各搜一次的代码删掉。学科判断只留给写作器（记号表、引用格式、人设、选模型），移到后台和规划同时开始，写作器要用时再取，没有就用关键词判断的学科。会改变检索结果，合入前在测试环境用真实模型比较几轮，结果写进 PR（付费调用在预算内）。弄坏确认：恢复按候选覆盖，“规划器填了学科，检索请求里就是这个学科”的测试失败；改回先等判断再规划，“判断未返回时规划已开始”的测试失败 | P2 | 待做 |
| `PI-57` | 证据 / 共享库权限 | `deeptutor/api/routers/knowledge.py` 的 `set_default_kb`（约 2146 行）；GitHub 来源定时同步的地方 | ① 对别人的库有写权限的人，能通过 `PUT /knowledge-bases/default/{kb}` 改库主的默认库，网页只是藏了按钮；② 有写权限的人被收回授权后，他登记的 GitHub 来源仍定时往库里同步，直到库主删掉这个来源 | ① 只有库主能改默认库，别人回 403。② 同步前核对登记人现在还有没有写权限，没有就停，并在来源列表上标明。测试用真实的权限替身。弄坏确认：去掉①的检查，测试失败；去掉②的核对，测试失败 | P1 | 待做 |
| `PI-58` | 证据 / GitHub 来源 | GitHub 来源同步写文件和删文件的地方（`deeptutor/knowledge/manager.py` 一带） | ① 来源的文件存成 `book (2).md` 时，学生删掉它、再自己传回 `book.md`，来源删除时会删到学生那份（已复现）；② 同步写入文件后、记下名字前被强行中断，再同步会多一份（已复现） | ① 有对应记录但文件已不在的，跳过删除，不按名字删别的文件。② 找名字时先看内容是否相同，相同就认作同一份。各一条测试。弄坏确认：恢复按名字删，①的测试失败 | P2 | 待做 |
| `PI-60` | 共享服务 / 用量记账 | `deeptutor/services/ocr/billing.py`；文字识别发起处 | 文字识别只记全站的总账，不记到账号。读代码得出。算向量的记账不在这一行，由[资料库检索服务清单](library-search-service.md)处理 | 文字识别的用量记到发起的账号名下，和对话的模型用量同一套记法。测试：一个账号上传一份要识别的文件，用量记在它名下。弄坏确认：去掉账号，测试失败。依赖：[资料库检索服务清单](library-search-service.md)里文字识别和加书的接口定下后再做，记账写在新位置 | P2 | 待做 |
| `PI-61` | 共享服务 / 后台 | `deeptutor/api/routers/system.py` 的 `test_search_connection`（约 361 行，约 386 行同步调 `web_search`） | 管理员点“测试搜索”时，在事件循环上同步联网，这期间所有请求卡住。读代码得出 | 测试搜索放进线程或改用异步调用。测试：测试搜索进行时，另一个请求照常返回（用事件控制先后，不用真实等待）。弄坏确认：改回同步调用，测试失败 | P2 | 待做 |
| `PI-62` | 证据 / 资料库 | `deeptutor/api/routers/knowledge.py` 的 `_overridden_kb_manager`（约 202 行） | 靠“两次取到的对象不同”认出测试补丁，不同就跳过权限检查。产品里碰不到，但这是给测试留的后门 | 改成显式的测试开关，产品代码里没有；或者让测试走真实入口，删掉这段。弄坏确认：两次取到不同对象时仍跳过检查，测试失败 | P2 | 待做 |
| `PI-64` | 讲解 / 失败的说明 | `tutor/plugin/tm/services/turn_outcome.py` 的 `record_failure`（约 27 行） | 余额用完（402）、密钥失效这类重试也没用的错误，只记一条普通警告。学生看到“这一轮没答成”，维护者要翻日志才知道 | 这类错误单独记原因码，日志记成错误级别；告警发到哪里，开工前问项目负责人。测试：模拟 402，日志里有这个原因码，学生看到的提示照旧。弄坏确认：去掉原因码，测试失败 | P2 | 待做 |
| `PI-65` | 讲解、证据 / 检索说明 | `tutor/plugin/tm/services/bridge.py` 的 `_SEARCH_LIMITS`（约 455 行）、`_COMPLETE_SEARCH`；后端写这句说明的是 `deeptutor/services/rag/pipelines/library_search/coverage.py` 的 `unread_note`（约 200 行） | 共享教材库里有书没读到时，后端在检索结果里写了说明，但讲解只转固定的几句，这句到不了规划器，导师可能把“没查到”说成“书里没有”。另缺“没有配置网页搜索”一句 | 分两个 PR，各改一个上下文。证据一侧：`unread_note` 在限定了书目时只算范围内的书；没有配置网页搜索时，结果里写一句说明。讲解一侧：和[资料库检索服务清单](library-search-service.md)的补搜条件用同一套说法，只在测过匹配程度、确实偏低（`low_match`）或者没找到材料时，把没读到的书那句转给规划器；没测出匹配程度（`match_unmeasured`）和检索失败时不转，这两种情况已有各自的说明。这句归到“这一轮再查也没用”，用固定句子，不带文件名；没有配置网页搜索那一句也照转。测试各一条，`match_unmeasured` 和检索失败时不转也各一条。弄坏确认：去掉这一条匹配，测试失败；让 `match_unmeasured` 时也转，测试失败。依赖：[资料库检索服务清单](library-search-service.md)的 `LSS-10`、`LSS-12` 先合入，说明的写法以它们为准 | P2 | 待做 |
| `PI-66` | 共享服务 / 普通模式 | 普通模式的提示词（`deeptutor/agents/chat/prompts/`） | 普通模式的回答会说内部过程，如“我先查看 PDF 技能提供哪些提取方法”“我查看一下本轮附件所在目录”，还会说“工作区”。复测两次都有 | 先用存下的对话数出现多少次，写进 PR。能由代码管的先由代码管；要改提示词的，只写为什么学生用不上这些话，不列禁用词。在测试环境用真实模型跑几轮，结果写进 PR。弄坏确认：恢复原提示词，同一组问题里又出现内部过程 | P2 | 待做 |
| `PI-69` | 用户界面 / 课程页；学务 / 课程 | `web/components/space/learning/EditTopicRouteDialog.tsx` 和 `web/lib/learning-api.ts` 的 `updateMasteryTopicMap`（约 815 行）；课程绑定对话的接口；`deeptutor/learning/application.py` 的 `_point_owner_id`（约 3464–3477 行，`local-admin`） | ① 课程草稿页保存大纲已带版本、版本变了回 409；学习页的“编辑路线”对话框保存时不带版本，两处同时保存时先保存的那份被静默覆盖；② 课程绑定接口不查对话存不存在：`set_session_mode` 已经查了，其余是哪个接口还没确认；③ 归属为 `local-admin` 的旧课程，登录后的管理员讲课不记学习记录。读代码得出 | 分两个 PR，各改一个上下文：①是用户界面（后端已会回 409），②③是学务和课程接口。① 学习页对话框保存时带上读到的版本，版本变了提示刷新。② 开工前先确认指的是哪个绑定接口，写进 PR；找不到不查对话的接口就关掉这一项；找到了，对话不存在回 404。③ 先只读数生产有没有这种课程，没有就删掉 `local-admin` 的分支，有就问项目负责人。各一条测试。弄坏确认：去掉对话框里的版本，①的测试失败；去掉 404 检查，②的测试失败 | P2 | 待做 |
| `PI-70` | 讲解 / 规划器找材料 | `tutor/plugin/tm/services/dialogue_planner.py`（`_Caller`、`_send` 里写死的 `tool_choice="required"`，`MaterialSearch` 的调用计数，单次检索的时限与重试）；检索工具说明和“没检索”提示里“不需要就不查”的话；`tutor/plugin/runtime/prompts/dialogue/planner/core.md` 讲何时找材料的段落；规划器输入里课程的课本清单（依学务单 `AA-13`、`AA-06` 的课程资料清单） | 学习模式里规划器自己决定查不查。提示词允许通识题不查，规划器又看不到课程挂了哪几本课本，碰上“简述 X”这类课本上的定义题常常一次都不查，学生反映“完全不查参考文献”，只有在提问里写明“查询知识库”才查。偶尔查了，又被单次检索的时限截断，拿到“检索未完成”后不重试，凭自己的知识作答 | 每轮第一步必须先发起一次检索，然后照常规划；第一步用 `tool_choice` 指定检索工具，接口不接受时降级为第一步只给检索工具，并按模型记住降级；第一次回复仍没有检索时退回重问一次，还没有就照常往下走，不让这一轮失败。“本轮已发起检索”另记标志，不靠检索计数。单次检索时限 60 秒，超时后在剩余时间里自动重试一次。规划器输入写明课程挂的课本（标题和用途），提示词说明课本上的知识点先对照课本；改提示词按提示词的写法规范。开工前在测试环境对规划器用的各模型各发一次指定检索工具的请求，看是否被接受（付费，在批准的预算内）。测试：指定工具、降级、退回重问三条路径各一条；超时重试；学生只回“对”“继续”的短轮也先检索。另用测试环境多轮脚本复测“简述 X”类题都检索、引用课本。弄坏确认：去掉强制，第一步不检索的测试失败；去掉重试，超时测试失败 | P1 | 待做 |
| `PI-71` | 账号与权限 / 对话流 | `deeptutor/access/streams.py` 的流内复查（`RECHECK_SECONDS` 每 15 秒一次，约 90–122 行）；`deeptutor/access/casdoor_backend.py` 的 `Busy`（约 522、555 行） | 回答进行中每 15 秒向 Casdoor 复查一次账号状态。服务器负载高时这次复查超时，记 `stream refused reason=rpc_error undecided=True`，整条回答当场被停，页面显示“发送失败”。本机整套应用 50 次连跑出现 1 次，同一时段有几十条 `Authorization is busy`。学生在服务器慢时同样会碰到 | 不改“Casdoor 不可用时一律拒绝”：只在判不了（超时、连不上）时，在剩余时间里重问一次，仍判不了再停；Casdoor 明确拒绝的照旧立即停。先用存下的失败快照和日志确认停流的就是这次复查。一条测试：第一次复查超时、第二次通过，回答不中断；两次都超时，回答停止。弄坏确认：去掉重问，第一条测试失败；明确拒绝也重问，账号被禁用的测试失败 | P2 | 待做 |
| `PI-72` | 讲解 / 规划器 | `tutor/plugin/tm/services/teaching_plan.py` 的 `citation_problems`（约 500 行）、`fill_plan`（约 701 行）和 `_apply`（约 784 行）；`tutor/plugin/tm/services/dialogue_planner.py` 里把问题退回规划器、收下重交计划的那段，以及 `write_outline` 整副替换计划的处理 | 一道级数收敛区间题：规划器有三行依据写成了不存在的材料编号，系统退回后，规划器只重交了这三行，最后交给写作器的计划只剩这几行，回答漏了 x=1 处的判定和最终结论。测试存档里有一例；不给学习特点的一组走同一条路，也会碰到。读代码看，`fill_plan` 和 `_apply` 只改点到名的行、其余保留；只有新的 `write_outline` 会整副替换计划。所以丢行更可能是：退回后规划器用 `write_outline` 只写了这三行，系统把它当成整副新计划收下。还没用存档复现确认 | 先用存档里那次的最后几轮请求复现，确认规划器重交时用的是哪个工具。若是 `write_outline`：退回问题之后、计划已有内容时，`write_outline` 交来的计划缺了原有的行，就不收下，退回一句说明（要改哪几行用 `fill_plan`，要整副重写须写全），再给一次机会。若复现出的是别的路径，按实际路径改，写进 PR。一条测试走真实的退回路径：计划有 6 行，其中 3 行依据编号不存在，模型替身退回后用 `write_outline` 只交这 3 行，最后交给写作器的计划仍有 6 行，或这一轮再退回一次而不是交出 3 行的计划。弄坏确认：撤掉“缺行不收下”这一处检查，测试失败 | P1 | 待做 |
| `PI-73` | 讲解 / 服务关闭 | `tutor/service/tm_service/` 的关闭流程（`aclose`）；`tutor/plugin/tm/infra/judge.py` 的同步判定重试；测试 `tutor/tests/integration/test_tm_service.py::TmServiceCancellationTests::test_aclose_stops_real_sync_judge_retry_on_loopback` | CI 上这个测试在 3.15t（关掉 GIL 的 Python）下卡了 5 分钟，被卡住打印调用栈的设置停下，worker 崩溃。栈里看得到线程池里的同步判定在等待，事件循环在等关闭。如果产品代码真有这个问题，服务关闭时正在重试的同步判定停不下来，关闭就会一直挂着。只在 CI 上碰到过一次，还没有复现过 | 先确认能稳定复现：在 3.15t 下单独循环跑这个测试至少 200 次，再在 `-n 4` 加压下跑 200 次，记下卡住的次数和栈。复现不了就带着数据回来问项目负责人，不改代码。能复现：先分清卡在产品代码还是测试本身（测试里的回环服务、线程事件），修在出问题的那一层；关闭时取消信号要传到同步判定的重试循环里，重试等待能被打断。验收：修后同样循环 200 次、加压 200 次都不卡。弄坏确认：去掉取消信号的传递，循环里能再次卡住（用超时判失败，不靠人看） | P2 | 待做 |

## 不在本清单里

**已在别的任务单里：**

- 只剩测试在用的旧话题向导（`TopicWizardSteps.tsx` 的 `SourcesStep`、`hooks/useTopicSourceLibrary.ts`）：[死代码清单](../DEAD_CODE_REMEDIATION.md)的 `WEB-02`。
- 普通账号改 IMA 配置没有测试：IMA 随[死代码清单](../DEAD_CODE_REMEDIATION.md)的 `RET-03` 退场。
- 同一账号里能引用另一个对话的附件：[资料库检索服务清单](library-search-service.md)的 `LSS-20`、`LSS-22`、`LSS-25` 把附件改成每个对话一个附件库，别的对话的库查不了、读不了。
- 讲解拿到的课程快照里没有后面的知识点（原 `PI-67`）：学生记录那张任务单会用新版本取代 `deeptutor.mastery_snapshot.v3`，“后面的知识点从哪来”在那张单的接口 PR 里一起定。
- 共用工作区根目录下经软链接读到别人的文件（原 `PI-59`）、迁移工作区后学习记录读成“未讲”（原 `PI-68`）：都属于选文件夹工作区，随[死代码清单](../DEAD_CODE_REMEDIATION.md)的 `RET-02` 定去留；定了保留再加回本清单。
- 旧的课程话题草稿接口（原 `PI-53`）：`POST /api/mastery-paths/topics/draft` 只有前端的 `generateMasteryTopicDraft` 在调，而它只剩测试在用，按死代码处理，见下一段。
- `typescript-native` 引擎把工具结果原样交回（原 `PI-54`）：测试环境和生产都没打开这个引擎，先定引擎留不留，留下再修。

**死代码，还没列进[死代码清单](../DEAD_CODE_REMEDIATION.md)：** 按[死代码规范](../rules/dead-code.md)处理，补进那张清单前先问项目负责人。

- 接口层 1 MiB 的回答截断，前面已按 16 KB 截过。
- 课程话题草稿：`deeptutor/learning/topic_generation.py` 的 `generate_topic_draft`、`_retrieved_context`，路由 `POST /api/mastery-paths/topics/draft`，前端 `web/lib/learning-api.ts` 的 `generateMasteryTopicDraft`。
- `ConversationCleanup.abandon_turn_cards`。

**不列的：**

- Maxima 算不出两类特殊函数积分（原 `PI-56`）：已修，测试已改成“Maxima 可以无法判断，但总结论成立”；还没放进镜像冒烟里跑，归测试的事。
- 讲解进行中 websocket 被 4001 断开（原 `PI-63`）：卡住服务的原因（运行时联网下载分词表）已修，分词表随镜像打包；复查时查不到就断开，合[权限规则](../rules/conversation-account.md#权限)“不可用时一律拒绝”，不改；聊天页会自动重连接着收。
- 模型目录的单项保存不在同一把锁里：只有多个后端进程同时保存才会丢，现在是单进程。
- 没有协调器时，取消回合可能谎报“已停止”：生产总有协调器，走不到。
- 「我的学习」不列规划中的课程：有意如此，只列大纲已定的课程（`my-learning.ts` 的 `isLearning`），中文写的是“还没有在学的课程”。
