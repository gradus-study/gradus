# 冻结门禁：规划器的字段

保护规划器交给写作器的字段，以及讲解读进来的请求和学情快照的形状。

冻结的意思是：不为了让测试通过而改这里的断言。规则本身变了，才在同一个 PR 里改断言、写明理由，并重算 `FROZEN.sha256`。

## 保护什么

- **教学计划**：工具要求模型写全 `student`、`points`、`question`、`shape`、`point_closed`、`handoff`，可选 `handoff_request`。
  `student`、`points` 和 `question` 里的每一条都有四格：`id`、`say`（讲什么）、`basis`（依据）、`check`（怎么验证）。`check` 分 `run`（程序能跑的命题，每个是 `lhs`、`op`、`rhs`、`vars`）和 `judge`（靠什么判断）。
- **少写或多写字段不退回**：缺了的当作“没有”，计划里没有的字段直接丢掉，免得为写法多调用一次模型。缺了以后没有要点也没有问题、某一条没有 `say` 或 `check` 两格都空，才按下面的规则退回。
- “没有”写 `null` 或空清单，程序不认表示“没有”的词。`handoff` 只有 `none` 和 `academic_affairs`；缺了 `handoff_request` 由代码补。
- **只为程序能知道的事退回**：`say` 空、`check` 两格都空、编号重复、引用的编号不存在、命题不成立。`say`、`basis`、`judge` 里的话不读，提到书名也不拦。
  教学上怎么选不检查：知识点结束的同一轮也可以再提一个问题。
- **写作器只拿到** `points` 和 `question` 的 `say`，加上 `shape`、`point_closed`。对学生的猜测、依据和验证不给它，免得写进回答。
- **蓝图** `tm.blueprint.v2`：必填字段、步骤种类、步骤编号的写法、每种步骤带哪个子对象。
- **请求** `tm.turn_request.v6`：只收这个版本；`style_card` 只有 `description` 和 `example`，长度有上限；`earlier_turns` 必须有，可以为空。校验失败返回 422。
- **称呼**：从每轮读到的“关于我”来，规划器和写作器都看得到。
- **快照** `deeptutor.mastery_snapshot.v3`：只读这个版本。快照不合格时，这一轮以 `error` 事件结束，不输出正文。
- **接口文件**：旧版本已删除，导出检查通过，示例都符合各自的 schema。

固定的名字：`tm.services.teaching_plan` 的 `PLAN_SCHEMA`、`TurnPlan`、`read_plan`、`format_problems`、`citation_problems`、`Given`；`tm.services.plan_drafting` 的 `PlanDrafting` 和三个工具名 `WRITE`、`EDIT`、`SUBMIT`；`tm.services.plan_claims.ClaimRunner`；`tm.services.dialogue_writer.plan_text`；`contract["_about_me"]` 和 `about_me.student_information`；`POST /v1/turns`；`scripts/export_contracts.py --check`。改名要连同这里一起改。

## 运行

在 `tutor/` 里运行。CI 也这样跑每个门禁。只用合成的短文本，只连本机的桩服务，不调用模型；命题用真的计算工具跑。

```bash
python -m pytest -q -p no:cacheprovider gates/planner_fields
(cd gates/planner_fields && sha256sum -c FROZEN.sha256)
```
