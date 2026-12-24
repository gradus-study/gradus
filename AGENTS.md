<!-- Modified by the Gradus project, 2026. -->

# 在这个仓库里写代码

这一页告诉你先读什么。规则在 [docs/rules/](docs/rules/README.md)，这里不重复。

## 先找到你要改的那一块

动手前读那一块的 `AGENTS.md`，再读规则里对应的一份。

| 要改的 | 先读 | 规则 |
|---|---|---|
| `tutor/` | [讲解](tutor/AGENTS.md) | [explanation.md](docs/rules/explanation.md) |
| `deeptutor/learning/`、`deeptutor/capabilities/academic/`、`deeptutor/capabilities/mastery/`、日历、练习 | [学务](deeptutor/learning/AGENTS.md) | [academic.md](docs/rules/academic.md) |
| `deeptutor/services/rag/`、资料库、题库、文档解析和识别入库 | [证据](deeptutor/services/rag/AGENTS.md) | [evidence.md](docs/rules/evidence.md) |
| `web/` | [用户界面](web/AGENTS.md) | [ui.md](docs/rules/ui.md) |
| 账号、权限、对话记录 | [access](deeptutor/access/README.md) | [conversation-account.md](docs/rules/conversation-account.md) |
| 普通模式、工具、人设、模型网关 | [架构](docs/architecture.md) | [shared-services.md](docs/rules/shared-services.md) |

- 哪个文件归哪一块，以 [contexts.yml](contexts.yml) 为准。目录不等于归属：`deeptutor/learning/` 里有几个文件归证据，`deeptutor/adapters/tm_service/` 由学务和证据分着管。
- `deeptutor/api/routers/` 按它服务的那一块处理，不因为页面调用它就归界面。
- 程序怎么分、一轮对话怎么走、数据存在哪，见[架构](docs/architecture.md)。安装、启动和测试命令，见[本机开发](docs/development.md)。

## 改之前要知道的

- `tutor/` 是单独的程序，和后端装在同一个镜像里，各跑一个容器。两边的代码不能互相导入，只经 [contracts/](contracts/CONTRACTS.md) 里的接口来往。它的命令在 `tutor/` 目录下运行。
- 块和块之间只用对方公开的入口，`lint-imports` 会检查。`pyproject.toml` 里的 `ignore_imports` 是还没清理的旧引用，只减不加。
- 要改接口、要用词表里没有的词，或者和规则冲突时，[停下来问维护者](docs/rules/working-together.md#分工)。
- 改了职责、接口或用词，在同一个 PR 里改文档，见[对照表](docs/rules/working-together.md#改了代码还要改哪里)。
- 生成的文件不手改：`contracts/` 里的 JSON、`web/contracts/schema/`、`web/contracts/generated/`、`requirements/`。改源头，再运行[对应的命令](docs/development.md#测试)。
- 测试和例子用编的数据，不用真实对话、课本正文或密钥。

## 注释、文档和提交

怎么写见[代码和文档](docs/rules/code-and-docs.md)，怎么提 PR 见 [CONTRIBUTING.md](CONTRIBUTING.md)。`python scripts/checks/plain_comments.py` 拦新写进来的内部编号和改动记录；确实要留的，在同目录的 `plain_comments.toml` 里写明理由。

## 来源和许可的写法

**改过 DeepTutor 的文件：** 开头留一行固定的声明 `Modified by the Gradus project, 2026.`，不写改了什么。把它的代码搬到别处也一样；自己写的文件不写。

运行 `python scripts/licence_notices.py` 会补上或改正。写不了注释的文件，由它列进 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

**抄别人的代码或组件：** 在 `THIRD_PARTY_NOTICES.md` 加一节，写项目链接、版本或提交、许可、版权人、放在哪些文件，并附许可原文。脚本生成的那一段不要手改。能不能抄，见[界面规则](docs/rules/ui.md#页面从哪来)。

**提示词里摘录的文字：** 在同一个文件里用 HTML 注释写明作者、书名、版本、章节、许可和改动。加载时会剥掉注释，模型看不到。含 CC BY-SA 摘录的文件，整个文件按 CC BY-SA 授权。
