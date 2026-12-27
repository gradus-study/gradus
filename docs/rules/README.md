# 现行规则

这里是 Gradus 现在怎么做的规则，按主题一份。先读[产品与分工](product.md)，再读和手头工作有关的那份。

规则和词表都和代码放在同一个仓库。讨论、研究依据和内部材料不在这里。

| 文件 | 管什么 |
|---|---|
| [product.md](product.md) | 最看重什么，分成哪几块，各块怎么来往 |
| [explanation.md](explanation.md) | 讲解怎么适配学生，一轮怎么走，怎么用材料 |
| [explanation-methods.md](explanation-methods.md) | 提示词和教学手册怎么写，类比怎么用，怎样帮学生自己想通 |
| [academic.md](academic.md) | 学务接哪些请求，课程、进度和学习记录怎么记 |
| [academic-mastery.md](academic-mastery.md) | 怎么估计学生会不会，怎么总结学习特点 |
| [evidence.md](evidence.md) | 怎么找材料，学生的文件和资料库怎么管 |
| [conversation-account.md](conversation-account.md) | 账号、“关于我”、权限、计费、对话记录、发文件、笔记 |
| [shared-services.md](shared-services.md) | 三种模式、人设、工具、网页搜索、文字识别、模型网关，以及不做的功能 |
| [ui.md](ui.md) | 界面的职责，页面参考谁，阅读、语音和前端技术 |
| [visualization.md](visualization.md) | 怎么要一张图，怎么画 |
| [repositories.md](repositories.md) | 有几个仓库，各放什么，分支和许可 |
| [working-together.md](working-together.md) | 怎么提方案、做决定、分工，多步任务怎么写任务单 |
| [code-and-docs.md](code-and-docs.md) | 代码、测试、注释和文档怎么写 |
| [testing.md](testing.md) | 测试要证明什么，怎么避免假阳性和脆弱测试 |
| [dead-code.md](dead-code.md) | 什么算死代码，替换、转发、开关和一次性脚本怎么处理 |

怎么测、怎么验证，见各块代码旁边的 `AGENTS.md`。

## 词的意思在哪查

| 哪一块的词 | 词表 |
|---|---|
| 账号、对话记录、权限 | [glossary-accounts-authorization.md](../domain/glossary-accounts-authorization.md) |
| 人设 | [glossary-persona.md](../domain/glossary-persona.md) |
| 工具 | [glossary-tools.md](../domain/glossary-tools.md) |
| 讲解 | [tutor/docs/domain/glossary.yml](../../tutor/docs/domain/glossary.yml) |
| 学务，包括掌握度 | [deeptutor/learning/AGENTS.md](../../deeptutor/learning/AGENTS.md)，“词表”一节 |
| 证据 | [deeptutor/services/rag/AGENTS.md](../../deeptutor/services/rag/AGENTS.md)，“词表”一节 |
| 可视化 | gradus-viz 仓库的 `AGENTS.md`，6.1 节 |

界面、计费、模型网关和文字识别还没有词表。全部词表汇在开发者网站的术语表里，见 `docs/site/README.md`。各块之间给什么、经哪些接口，登记在[关系表](../domain/map/contexts.yml)里，生成网站时拿它核对代码。

## 怎么改

见[怎么协作、怎么做决定](working-together.md#规则写在哪)。

`python3 scripts/checks/rules.py` 检查写法和链接，CI 也会跑。
