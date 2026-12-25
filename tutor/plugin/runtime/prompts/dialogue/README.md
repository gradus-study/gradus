# 每轮规划与写作提示词

规划器决定本轮从哪讲起、讲什么、顺序与提问，以笔记交出（公式、推导关键步、数值、例子、出处都在笔记里；`shape` 只转告学生自己提的篇幅或格式要求）；写作器负责全部写作：开头结尾、段落、句子、过渡、版式、篇幅、术语怎么带出，默认人设卡只改变口吻。没有动作目录、动作手册、固定句数或重复提问判定。

## 规划器

`planner/core.md` 给目标、输入优先级和输出说明，`planner/wiki/index.md` 每轮常驻。`open_page` 按 id 读取 wiki，每轮最多两次调用（失败和重复也计数），处境页与链接中的 T 技法页均可打开；未知 id 只返回处境页列表。T6 不用打开：本轮第一次检索时由代码随结果附上，不计入这两次。`search_material` 检索材料，必填要哪一种：学生发来的内容（`from_student`）或参考材料（`reference`），不说去哪里找；每轮最多三次。学生自己的东西不论是这次发的还是以前存的，都选 `from_student`（学生把课本作为文件发来时，问课本原话也是）；证据侧先查本对话的文件，没有或没找到再查学生的其他资料，不查课本、不上网。短文件与图片已随会话给出，本轮给过的由代码排除；查参考材料时，书里合适的图随结果以 `<figures>` 返回（编号、图注、书和页），规划器在 `content_notes` 里写 `[fig-N]` 才会用。什么都没找到时工具结果写明，规划器只在少了原文讲不下去时才向学生要。某一种查全了且没有更多时，同样的请求再要一次由代码直接回答，换说法仍会检索；没查全时仍可再要。`turn_picture` 把横放或倒放的图转正，只在有图时提供，每轮最多六次。`read_earlier_turn` 按摘要里的编号读取本会话较早一轮的原话，每轮最多三次，只在有摘要或上一轮过长时提供；过长的上一轮默认返回结尾，其余部分按 offset 选读。`submit_plan` 提交七字段 JSON：`reading`、`content_notes`、`shape`、`question_goal`、`point`、`point_closed`、`handoff`；转交学务时另有可选的 `handoff_request`。代码只校验传输形状，不裁决教学选择。

`planner/runtime/turn_user.md` 包含检索状态占位和会话（材料随 `search_material` 的结果到达）；代码前置学生资料、非空的 `<reply_language>`、记号事实，以及长对话的 `<session_summary>` 与 `<missing_turn>`；学生发过附件时再加 `<attachments>`（文件文字与没读到的附件），图片放在同一条消息的文字之后。语言取 `metadata.deeptutor.language` 原始代码，未设置则省略标签。`course_points.md` 只在学生绑定了课程时附上：列出本轮可上报的知识点，并请规划器在计划里多填一个 `turn_focus` 字段（本轮焦点）；没有课程时提示词与工具都不变。`repair.md` 只报告字段错误；`json_mode.md` 明示无工具模式不能开页、检索、验算或读较早的原话，按常驻索引直接输出 JSON，不预载页面。

## 写作器

`writer/core.md` 是写作指导。核心后依次拼装：

1. `<reply_language>`：与规划器同值，空值省略，按学生最新消息的语言回复。
2. `<voice_card>`：每轮必带 `writer/voice/default.md`；按 id 取卡的接口目前对所有 id 都返回默认卡，尚未实现选卡。
3. `<notation_context>`：课程记号、会话已用符号和学生写法；启用首次使用提示时紧随其后附上。
4. `<session_summary>`：仅长对话；与规划器同一份摘要，去掉存档编号与书目位置，是背景，不可引用。
5. `<turn_plan>`：`reading`、`point`、`shape`、`content`、`question`、`point_closed`；空行与 `none` 行省略。
6. `<sources>`：有材料时附上，与规划器读取同批候选，沿用证据预算和来源编号。
7. `<figures>`：计划点名了原书的图时附上，只有编号、图注、书和页，没有图片地址。
8. `<attachments>`：学生发过文件或有附件没读到时附上；图片随学生最新消息发送，与规划器最后看到的是同一张。

会话原文及学生最新消息作为后续聊天消息。写作器只负责措辞，不另加教学内容。`runtime/turn_plan.md`、`notation_context.md`、`notation_first_turn.md` 是运行时数据外壳。

## 校验与评估

`dialogue_checks.py` 保留内部用词、公式标记、引用和空回复检查；HTML 实体复原，空回复由写作器调用层重试一次。篇幅、数值个数、新符号数（现有新术语计数的代理）、表外符号及客套话只写入轮次 `metrics`，不拦截、不重写。没有按动作限长、结尾问题检查或重复提问判断。

提示词以英文编写，出处只放 HTML 注释，由 `PromptRegistry` 加载时剥掉。修改提示词须升版本，同步 `docs/prompts/INVENTORY.md`、金样与 `VERSIONS.lock.json`；目录说明不是提示词资产。
