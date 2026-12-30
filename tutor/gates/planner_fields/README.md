# 冻结门禁：规划器的字段

保护规划器交给写作器的字段，以及讲解读进来的请求和学情快照的形状。

冻结的意思是：不为了让测试通过而改这里的断言。规则本身变了，才在同一个 PR 里改断言、写明理由，并重算 `FROZEN.sha256`。

## 保护什么

- **教学计划**：先写骨架，再填内容。写骨架的工具要求模型写全 `student`、`points`、`question`、`shape`、`point_closed`、`handoff`，可选 `handoff_request`。
  骨架里，`points` 和 `question` 的每一条是 `id`、`gist`（一句话；要点的是学生读完后自己能说出来的话）、`from`（由哪几条推出）；`student` 的每一条是 `id`、`gist`（学生问什么、卡在哪、从哪里讲起）、`basis`（学生原话，或注明是猜的），不用再填。
  填内容时，每一条是 `id` 和 `notes`。`notes` 是一行一样的列表，每行是 `note`（给写作器的英文笔记：一个事实、一步推导、一个例子）、`basis`（这一行的依据，只用固定的标签）、`run`（程序能跑的命题，每个是 `lhs`、`op`、`rhs`、`vars`）；带上 `line` 就只改那一行。骨架里没有写算式和引用的格子。
  笔记分行，是因为一个大文本框会被写成给学生看的短文，夹着怎么写的话；一行一样，依据和命题也能对到具体的那一行。
- **少写或多写字段不退回**：缺了的当作“没有”，计划里没有的字段直接丢掉，免得为写法多调用一次模型。缺了以后没有要点也没有问题、某一条没有 `notes`，才按下面的规则退回。
- “没有”写 `null` 或空清单，程序不认表示“没有”的词。`handoff` 只有 `none` 和 `academic_affairs`；缺了 `handoff_request` 由代码补。
- **只为程序能知道的事退回**：有一条没填 `notes`、对学生的猜测是空的、编号重复、某一行是空的、某一行的 `basis` 里没有固定的标签、引用的编号或 `from` 指向的条目不存在或就是它自己、命题不成立。`gist`、`note` 里的话不读，提到书名也不拦。
  标签有 `[material N]`（写成 `[source N]` 也认，存成 `[material N]`；`note` 里只有编号的，如 `[source 2, 5]`，存成 `[2, 5]`）、`[wiki TN]`、`[line N]`（同一条里前面的某一行）、`[point N]`、`[student sN]`、`made up`、`own knowledge` 和带引号的学生原话。规定写法，程序才能核对依据，不用去猜一句话的意思；标签名后面用逗号、`and`、`+`、范围符号之类连着的编号都核对；遇到别的词就停，后面的页码、定理号之类不读，也不为它退回。标签名后面直接跟着数字却读不出编号的（`[material 1.9]`）退回并说明怎么写。引号里的原话不当标签读。`[point N]` 只指要点，`[student sN]` 只指学生条目。
  骨架的 `gist`（填的时候改写的 `student` 的 `gist` 也算）和 `notes` 主要不是英文时，请它用英文重写；每一轮里两样各只退一次，再交上来就照收：写作器会照抄成段的中文。只数字母，不看意思；引号里的原话、公式、引用编号和 `(new: …)` 不算。
  已填的条改了 `gist` 或 `from`、没重写 `notes`，或者它依据的条改了 `gist`，又在同一次回复里提交的，先提醒一次，再提交就放行：写作器只看要点的 `notes`，不说就没人知道改过。只改了某一行的话、没给 `run`，那一行原来的命题就去掉，同一次回复里提交的也这样提醒一次。
  教学上怎么选不检查：知识点结束的同一轮也可以再提一个问题。
- **写作器只拿到** `points` 和 `question` 各行的 `note`，加上 `shape`、`point_closed`，以及 `student` 各条的 `gist`（在 `<turn_plan>` 里叫 `reading`），好知道学生卡在哪、从哪里讲起。要点在骨架里的那句话、所有依据和命题不给它，免得写进回答。只有一个例外：时间用完时还没填的条，用它的 `gist` 顶上。
- **蓝图** `tm.blueprint.v2`：必填字段、步骤种类、步骤编号的写法、每种步骤带哪个子对象。
- **请求** `tm.turn_request.v10`：只收这个版本；`handoff_allowed` 必填；`style_card` 只有 `description` 和 `example`，长度有上限；`earlier_turns` 必须有，可以为空。校验失败返回 422。
- **称呼**：从每轮读到的“关于我”来，规划器和写作器都看得到。
- **快照** `deeptutor.mastery_snapshot.v4`：只读这个版本。快照不合格时，这一轮以 `error` 事件结束，不输出正文。
- **接口文件**：旧版本已删除，导出检查通过，示例都符合各自的 schema。

固定的名字：`tm.services.teaching_plan` 的 `OUTLINE_SCHEMA`、`FILL_SCHEMA`、`TurnPlan`、`read_plan`、`format_problems`、`citation_problems`、`Given`；`tm.services.plan_drafting` 的 `PlanDrafting` 和三个工具名 `OUTLINE`、`FILL`、`SUBMIT`；`tm.services.plan_claims.ClaimRunner`；`tm.services.dialogue_writer.plan_text`；`contract["_about_me"]` 和 `about_me.student_information`；`POST /v1/turns`；`scripts/export_contracts.py --check`。改名要连同这里一起改。

## 运行

在 `tutor/` 里运行。CI 也这样跑每个门禁。只用合成的短文本，只连本机的桩服务，不调用模型；命题用真的计算工具跑。

```bash
python -m pytest -q -p no:cacheprovider gates/planner_fields
(cd gates/planner_fields && sha256sum -c FROZEN.sha256)
```
