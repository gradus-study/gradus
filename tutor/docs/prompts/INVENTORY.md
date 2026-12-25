# Gradus 提示词清单

列出 Gradus 自有、会作为模型输入的全部提示词。
运行时统一经 `plugin/tm/infra/prompt_registry.py` 的 `PromptRegistry` 读取；
提示词正文保存在 `plugin/runtime/prompts/`，
按目录组织，一次模型调用一个文件（`notation.md` 等）：文件内每节以
`<!-- prompt: <节名> -->` 开头，注册名 `<dir>/<rest>` 先查独立文件 `<dir>/<rest>.md`，不存在再查
`<dir>.md` 的 `<rest>` 节。`.json` 资源与独立保留的单文件继续按直接路径读取。

## 汇总

- 逻辑提示词资产：**65**，由运行时清单逐项校验（README 不算提示词）。
- 物理文件：**45**（对话规划器的 wiki 有 20 个处境页与 8 个技法页；README 与版本元数据不计）。
- 版本规则：每个资产声明版本——`.md` 首行（或节首）`<!-- version: N -->`，`.json` 记在
  `_versions.json` 版本映射里；模型可见文本变更必须递增版本。
  `tests/fixtures/prompt_golden/VERSIONS.lock.json` 锁定「版本 ↔ 内容哈希」，由
  `tests/support/prompt_versions.py --write` 生成，`tests/unit/test_prompt_versions.py` 校验两者同步。
- 组合 golden：`tests/support/prompt_golden_cases.py`。
- 逐字节 golden：`tests/unit/test_prompt_registry_golden.py`。

## Golden 复现

`tests/fixtures/prompt_golden/` 存着每个提示词渲染后的文本。有意改了提示词正文，就在 `tutor/` 里重新生成，并检查 `git diff` 只有想改的地方：

```bash
export PYTHONPATH=tests/stubs:$PWD/plugin:$PWD
python tests/support/prompt_versions.py --write
python tests/support/prompt_golden_cases.py tests/fixtures/prompt_golden
```

范围说明：清单收的是**会进入模型消息的提示文本**（system / user / JEV state 与 questions /
写作器计划）。日志、进度文案、正则、UI 回复不算。

“位置”列：每段只有一个物理位置。合并文件写成 `文件#节`（例如 `notation.md#recap_header`）；
独立文件写直接路径。
占位符列只列真正经 `PromptRegistry.render()` 渲染的 `{name}`；字面花括号（如 LaTeX、JSON 示例）不计。

## discipline（8）

| 名字 | 位置 | 用途 | 占位符 |
|---|---|---|---|
| `discipline/kev_criteria_chemistry` | `plugin/runtime/prompts/discipline.md#kev_criteria_chemistry` | 学科 / 意图 JEV 题干：化学（无机/有机/物化/反应与平衡） | — |
| `discipline/kev_criteria_cs` | `plugin/runtime/prompts/discipline.md#kev_criteria_cs` | 学科 / 意图 JEV 题干：计算机（算法/数据结构/编译/操作系统/网络） | — |
| `discipline/kev_criteria_engineering` | `plugin/runtime/prompts/discipline.md#kev_criteria_engineering` | 学科 / 意图 JEV 题干：工程（信号/电路/系统/DSP/电磁/自动控制） | — |
| `discipline/kev_criteria_math` | `plugin/runtime/prompts/discipline.md#kev_criteria_math` | 学科 / 意图 JEV 题干：数学（证明/定理/代数/分析/几何/数论） | — |
| `discipline/kev_criteria_medical` | `plugin/runtime/prompts/discipline.md#kev_criteria_medical` | 学科 / 意图 JEV 题干：医学（解剖/生理/病理/临床/药理） | — |
| `discipline/kev_criteria_neutral` | `plugin/runtime/prompts/discipline.md#kev_criteria_neutral` | 学科 / 意图 JEV 题干：都不是/通用 | — |
| `discipline/kev_criteria_physics` | `plugin/runtime/prompts/discipline.md#kev_criteria_physics` | 学科 / 意图 JEV 题干：物理（力学/热学/光学/电磁学/势场与守恒） | — |
| `discipline/kev_question` | `plugin/runtime/prompts/discipline.md#kev_question` | 学科 / 意图 JEV 题干：这段学习内容属于哪个学科门类？ | — |

## notation（7）

| 名字 | 位置 | 用途 | 占位符 |
|---|---|---|---|
| `notation/existing_detail` | `plugin/runtime/prompts/notation.md#existing_detail` | 全局符号约定：条目后的含义括注 | {meaning} |
| `notation/existing_item` | `plugin/runtime/prompts/notation.md#existing_item` | 全局符号约定：已讲过符号的条目（- {label}{detail}） | {label}、{detail} |
| `notation/recap_header` | `plugin/runtime/prompts/notation.md#recap_header` | 全局符号约定：回顾（本课程早前讲过） | — |
| `notation/recap_intro` | `plugin/runtime/prompts/notation.md#recap_intro` | 全局符号约定：早前会话讲过的符号，不再解释，除非学生问 | — |
| `notation/reused_header` | `plugin/runtime/prompts/notation.md#reused_header` | 全局符号约定：本轮复用（上一轮或更早讲过） | — |
| `notation/reused_intro` | `plugin/runtime/prompts/notation.md#reused_intro` | 全局符号约定：本会话早前讲过的符号，不再解释，除非学生问 | — |
| `notation/table_header` | `plugin/runtime/prompts/notation.md#table_header` | 全局符号约定：本课程符号约定 | — |

## practice（4）

| 名字 | 位置 | 用途 | 占位符 |
|---|---|---|---|
| `practice/aim_recommend` | `plugin/runtime/prompts/practice.md#aim_recommend` | Responses 工具规划与写作衔接 | — |
| `practice/kind_choice` | `plugin/runtime/prompts/practice.md#kind_choice` | Responses 工具规划与写作衔接 | — |
| `practice/requirements` | `plugin/runtime/prompts/practice.md#requirements` | Responses 工具规划与写作衔接 | — |
| `practice/writer_note` | `plugin/runtime/prompts/practice.md#writer_note` | Responses 工具规划与写作衔接 | — |

## conversation_context（5）

| 名字 | 位置 | 用途 | 占位符 |
|---|---|---|---|
| `conversation_context/context_empty` | `plugin/runtime/prompts/conversation_context.md#context_empty` | Responses 工具规划与写作衔接 | — |
| `conversation_context/context_header` | `plugin/runtime/prompts/conversation_context.md#context_header` | Responses 工具规划与写作衔接 | — |
| `conversation_context/context_student_line` | `plugin/runtime/prompts/conversation_context.md#context_student_line` | Responses 工具规划与写作衔接 | — |
| `conversation_context/context_teacher_line` | `plugin/runtime/prompts/conversation_context.md#context_teacher_line` | Responses 工具规划与写作衔接 | — |
| `conversation_context/summary_prefix` | `plugin/runtime/prompts/conversation_context.md#summary_prefix` | Responses 工具规划与写作衔接 | — |

## turn_boundary（1）

| 名字 | 位置 | 用途 | 占位符 |
|---|---|---|---|
| `turn_boundary/jev_questions.json` | `plugin/runtime/prompts/turn_boundary/jev_questions.json` | Responses 工具规划与写作衔接 | — |

## student_information（1）

| 名字 | 位置 | 用途 | 占位符 |
|---|---|---|---|
| `student_information` | `plugin/runtime/prompts/student_information.md` | 关于我资料边界与适配优先级 | — |

## dialogue（39）

| 名字 | 位置 | 用途 | 占位符 |
|---|---|---|---|
| `dialogue/planner/core` | `plugin/runtime/prompts/dialogue/planner/core.md` | 教学目标、检索与转交边界、常驻索引与输出字段 | `{{wiki_index}}` |
| `dialogue/planner/wiki/index` | `plugin/runtime/prompts/dialogue/planner/wiki/index.md` | 常驻教学 wiki 索引 | — |
| `dialogue/planner/wiki/A1-first-contact` | `plugin/runtime/prompts/dialogue/planner/wiki/A1-first-contact.md` | 学生处境 A1 | — |
| `dialogue/planner/wiki/A2-precise-definition` | `plugin/runtime/prompts/dialogue/planner/wiki/A2-precise-definition.md` | 学生处境 A2 | — |
| `dialogue/planner/wiki/A3-why-or-what-for` | `plugin/runtime/prompts/dialogue/planner/wiki/A3-why-or-what-for.md` | 学生处境 A3 | — |
| `dialogue/planner/wiki/A4-overview-first` | `plugin/runtime/prompts/dialogue/planner/wiki/A4-overview-first.md` | 学生处境 A4 | — |
| `dialogue/planner/wiki/A5-task-in-hand` | `plugin/runtime/prompts/dialogue/planner/wiki/A5-task-in-hand.md` | 学生处境 A5 | — |
| `dialogue/planner/wiki/A6-stuck-in-their-material` | `plugin/runtime/prompts/dialogue/planner/wiki/A6-stuck-in-their-material.md` | 学生处境 A6 | — |
| `dialogue/planner/wiki/A8-summary-or-comparison` | `plugin/runtime/prompts/dialogue/planner/wiki/A8-summary-or-comparison.md` | 学生处境 A8 | — |
| `dialogue/planner/wiki/B1-fact-or-answer` | `plugin/runtime/prompts/dialogue/planner/wiki/B1-fact-or-answer.md` | 学生处境 B1 | — |
| `dialogue/planner/wiki/B2-proof-or-derivation` | `plugin/runtime/prompts/dialogue/planner/wiki/B2-proof-or-derivation.md` | 学生处境 B2 | — |
| `dialogue/planner/wiki/B3-intuition-or-example` | `plugin/runtime/prompts/dialogue/planner/wiki/B3-intuition-or-example.md` | 学生处境 B3 | — |
| `dialogue/planner/wiki/C1-own-work-or-conjecture` | `plugin/runtime/prompts/dialogue/planner/wiki/C1-own-work-or-conjecture.md` | 学生处境 C1 | — |
| `dialogue/planner/wiki/C2-noticed-a-contradiction` | `plugin/runtime/prompts/dialogue/planner/wiki/C2-noticed-a-contradiction.md` | 学生处境 C2 | — |
| `dialogue/planner/wiki/C3-says-something-wrong` | `plugin/runtime/prompts/dialogue/planner/wiki/C3-says-something-wrong.md` | 学生处境 C3 | — |
| `dialogue/planner/wiki/C4-wants-to-do-it` | `plugin/runtime/prompts/dialogue/planner/wiki/C4-wants-to-do-it.md` | 学生处境 C4 | — |
| `dialogue/planner/wiki/D1-did-not-follow` | `plugin/runtime/prompts/dialogue/planner/wiki/D1-did-not-follow.md` | 学生处境 D1 | — |
| `dialogue/planner/wiki/D2-stuck-again` | `plugin/runtime/prompts/dialogue/planner/wiki/D2-stuck-again.md` | 学生处境 D2 | — |
| `dialogue/planner/wiki/D3-asks-for-a-different-way` | `plugin/runtime/prompts/dialogue/planner/wiki/D3-asks-for-a-different-way.md` | 学生处境 D3 | — |
| `dialogue/planner/wiki/D4-thinks-tutor-is-wrong` | `plugin/runtime/prompts/dialogue/planner/wiki/D4-thinks-tutor-is-wrong.md` | 学生处境 D4 | — |
| `dialogue/planner/wiki/D5-got-it-wrapping-up` | `plugin/runtime/prompts/dialogue/planner/wiki/D5-got-it-wrapping-up.md` | 学生处境 D5 | — |
| `dialogue/planner/wiki/E1-unclear-start` | `plugin/runtime/prompts/dialogue/planner/wiki/E1-unclear-start.md` | 学生处境 E1 | — |
| `dialogue/planner/wiki/T1-names-and-notation` | `plugin/runtime/prompts/dialogue/planner/wiki/T1-names-and-notation.md` | 技法 T1 | — |
| `dialogue/planner/wiki/T2-example-and-formal` | `plugin/runtime/prompts/dialogue/planner/wiki/T2-example-and-formal.md` | 技法 T2 | — |
| `dialogue/planner/wiki/T3-how-much-per-turn` | `plugin/runtime/prompts/dialogue/planner/wiki/T3-how-much-per-turn.md` | 技法 T3 | — |
| `dialogue/planner/wiki/T4-compare-with-known` | `plugin/runtime/prompts/dialogue/planner/wiki/T4-compare-with-known.md` | 技法 T4 | — |
| `dialogue/planner/wiki/T5-scaffold-toward-insight` | `plugin/runtime/prompts/dialogue/planner/wiki/T5-scaffold-toward-insight.md` | 技法 T5 | — |
| `dialogue/planner/wiki/T6-using-retrieved-material` | `plugin/runtime/prompts/dialogue/planner/wiki/T6-using-retrieved-material.md` | 技法 T6 | — |
| `dialogue/planner/wiki/T7-checking-calculations` | `plugin/runtime/prompts/dialogue/planner/wiki/T7-checking-calculations.md` | 技法 T7 | — |
| `dialogue/planner/wiki/T8-analogies` | `plugin/runtime/prompts/dialogue/planner/wiki/T8-analogies.md` | 技法 T8 | — |
| `dialogue/planner/runtime/turn_user` | `plugin/runtime/prompts/dialogue/planner/runtime/turn_user.md` | 检索状态占位与对话；代码前置学生资料、回复语言与记号事实 | `{sources}`、`{conversation}` |
| `dialogue/planner/runtime/course_points` | `plugin/runtime/prompts/dialogue/planner/runtime/course_points.md` | 绑定课程时附上：可上报的知识点与 `turn_focus` 字段的填法 | `{points}` |
| `dialogue/planner/runtime/repair` | `plugin/runtime/prompts/dialogue/planner/runtime/repair.md` | 校验失败后的修复反馈 | `{errors}` |
| `dialogue/planner/runtime/json_mode` | `plugin/runtime/prompts/dialogue/planner/runtime/json_mode.md` | 无工具模式不能开页、检索或验算，直接提交 JSON | — |
| `dialogue/writer/core` | `plugin/runtime/prompts/dialogue/writer/core.md` | 写作、长度、形状、记号、引用规则 | — |
| `dialogue/writer/voice/default` | `plugin/runtime/prompts/dialogue/writer/voice/default.md` | 每轮必带的默认口吻卡，只改措辞 | — |
| `dialogue/writer/runtime/turn_plan` | `plugin/runtime/prompts/dialogue/writer/runtime/turn_plan.md` | 本轮计划数据 | `{rows}` |
| `dialogue/writer/runtime/notation_context` | `plugin/runtime/prompts/dialogue/writer/runtime/notation_context.md` | 记号事实 | `{course_table}`、`{session}`、`{student}` |
| `dialogue/writer/runtime/notation_first_turn` | `plugin/runtime/prompts/dialogue/writer/runtime/notation_first_turn.md` | 第一轮记号空值 | — |
