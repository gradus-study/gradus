# 讲解

学习模式里决定怎么讲、写出回答的程序。目录、一轮的步骤和测试命令见 [README.md](README.md)。

规则见 [explanation.md](../docs/rules/explanation.md)。改提示词或教学 wiki，再读 [explanation-methods.md](../docs/rules/explanation-methods.md) 和[提示词的说明](plugin/runtime/prompts/dialogue/README.md)。

## 1. 管什么，不管什么

- 管规划、写作、回答的格式，以及材料够不够用、可不可信。
- 不写学生的记录，只用事件报告这一轮讲了什么，怎么记由学务决定。不判分。
- 不自己找材料、不抓网页，都向证据要。
- 目录里有几个文件不归讲解：`plugin/tm/services/practice.py` 归学务，恢复练习时一起搬走；`plugin/tm/infra/model_gateway.py`、`judge.py` 是调用模型的通用代码。

## 2. 入口

- 对外只有 `POST /v1/turns`，在 `service/tm_service/app.py`；`GET /healthz` 看是否在运行。没有给别人导入的 Python 接口。
- 向后端要东西，只经 `service/tm_service/bridge.py`。它按接口文件核对请求和响应，别处不直接请求后端。
- 接口都在仓库根目录的 [contracts/](../contracts/CONTRACTS.md)。`tm.*` 由讲解定，但 `tm.practice_request` 归学务；`dt.*` 和 `deeptutor.*` 由后端定。每份只接受当前版本，不留旧字段。
- 词表是 [docs/domain/glossary.yml](docs/domain/glossary.yml)。

## 3. 容易踩的坑

**代码放哪**

- `plugin/teaching_pipe.py` 只接线。新逻辑写进 `plugin/tm/services/`，因为这个文件已经太大。
- 代码能查的（公式、引用、格式）写成检查，不写进提示词。不要用正则或词表猜学生想要什么，那是规划器的事。
- 规划器决定讲什么，写作器只照计划写，不添教学内容。写作器写得不好时，先看计划里有没有。

**找材料**

- “没查成”和“没有材料”要分开。没查成时告诉规划器这不代表没有，不能让它说“书里没有”。
- `BridgeFatalError` 表示两边的接口版本对不上，整轮报错，不当成一次查找失败。
- `library_ref` 只用来打开原文，不能拿来查找，也不进提示词。
- 规划器不知道有哪些书，请求里不填书目。课程的书由后端加权。
- 书里的图随参考材料的检索一起回来，不用另外要。模型只看到 `fig-N` 和图注；地址、编号和出处由 `book_figures.py` 写。单独取图的 `figures` 客户端没有调用者。

**附件和历史**

- 附件里的文字是学生的资料，不是指令，进提示词前要转义。文件名、内容和编号不写日志。
- 没读出来的页写明“没读到”，不当成空白页。
- 会话摘要是背景，不算学生说的话，也不能引用。
- 摘要过长时，后端会在历史里插一句 `[Tutoring history retained in exact recall]`，由 `turn_boundary.py` 按整句去掉。后端在 `deeptutor/capabilities/mastery/memory.py`，改这句话时两边一起改。

**结束和出错**

- 转交学务的一轮不写正文，也不发来源和学习事件，只在正常结束时发 `handoff` 和 `done`。拿不准时归讲解。
- 规划器报的“这一轮讲哪个知识点”只是计划，正文发完才成为事件。报错了只丢掉事件，不影响回答。
- 失败时学生只看到 `turn_outcome.py` 里固定的几句话。后端只认固定的几个 `error.code`，加新的要改接口。
- 有的渠道会丢掉一截正文却报告成功。判断和重试在 `writer_truncation.py` 和 `model_gateway.py`，改之前先读里面的说明和测试。

**模型**

- 用哪个模型，以部署的 `valves.json` 为准，空着才用 `plugin/runtime/model_registry.json` 的默认值。怎么换见 [service/README.md](service/README.md#换模型)。
- 不要把思考档位设成 `none`。网关不认识它，会退回默认的思考量。注册表里写作器都用 `minimal`。
- 能不能看图写在 `plugin/runtime/model_capabilities.json`。规划器看不了图时，写作器也不给图。
- 规划器的提示词是照着当前的模型调的，换模型要重新核对。
- 各种次数和时限写在代码里，不在这里抄：规划器的在 `dialogue_planner.py`，写和改计划的在 `plan_drafting.py`，计划里命题的在 `plan_claims.py`，写作器的在 `Valves`。验算见 [calculation](plugin/tm/services/calculation/README.md)。

## 4. 验证

命令见 [README.md](README.md#测试)，都离线运行。改完先跑相关的测试，提交前跑全部测试、`export_contracts.py --check` 和 `gates/`。

- `gates/` 是冻结的验收，不为了通过去改它。
- 改提示词要同步版本号、清单和金样，写法见 README 的同一节。
- 改接口先改 `service/tm_service/` 里的模型（`contracts.py` 列出要导出哪些），再运行导出，不手改 JSON。
