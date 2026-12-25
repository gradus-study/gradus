# 冻结门禁：规划器的字段

保护规划器交给写作器的字段，以及讲解读进来的请求和学情快照的形状。

冻结的意思是：不为了让测试通过而改这里的断言。规则本身变了，才在同一个 PR 里改断言、写明理由，并重算 `FROZEN.sha256`。

## 保护什么

- **对话规划**：七个必填字段 `reading`、`content_notes`、`shape`、`question_goal`、`point`、`point_closed`、`handoff`，都是字符串，不收别的字段。
  `handoff` 只有 `none` 和 `academic_affairs`。`handoff_request` 可选，缺了由代码补。
  教学上怎么选不检查：知识点结束的同一轮也可以再提一个问题。
- **蓝图** `tm.blueprint.v2`：必填字段、步骤种类、步骤编号的写法、每种步骤带哪个子对象。
- **请求** `tm.turn_request.v6`：只收这个版本；`style_card` 只有 `description` 和 `example`，长度有上限；`earlier_turns` 必须有，可以为空。校验失败返回 422。
- **称呼**：从每轮读到的“关于我”来，规划器和写作器都看得到。
- **快照** `deeptutor.mastery_snapshot.v3`：只读这个版本。快照不合格时，这一轮以 `error` 事件结束，不输出正文。
- **接口文件**：旧版本已删除，导出检查通过，示例都符合各自的 schema。

固定的名字：`tm.services.dialogue_planner` 的 `PLAN_SCHEMA`、`TurnPlan`、`validate_plan`；`contract["_about_me"]` 和 `about_me.student_information`；`POST /v1/turns`；`scripts/export_contracts.py --check`。改名要连同这里一起改。

## 运行

在 `tutor/` 里运行。CI 也这样跑每个门禁。只用合成的短文本，只连本机的桩服务，不调用模型。

```bash
python -m pytest -q -p no:cacheprovider gates/planner_fields
(cd gates/planner_fields && sha256sum -c FROZEN.sha256)
```
