<!-- Modified by the Gradus project, 2026. -->
<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/gradus-dark.svg">
    <img src="assets/brand/gradus-light.svg" alt="Gradus" width="360">
  </picture>
</p>

# Gradus（拾级）

Gradus 是帮大学生自学的 AI 导师。它最看重的是“说人话”：按这个学生的水平和背景来讲，让学生听得懂。它也能找材料、管课程和记学习进度，这些都为讲解服务。

*Gradus is an AI tutor for university students who study on their own. It is under active development. Apart from the original DeepTutor code, everything is written and maintained by LLMs, with no guarantee of reliability or effectiveness. The documentation is mostly in Chinese.*

> [!WARNING]
> **本项目全部由大语言模型（LLM）编写和维护**，沿用的 DeepTutor 原有代码除外。作者不保证功能可靠或有效，讲解内容也可能有错，请自行核实，并自行承担使用风险。
>
> **正在开发中，还不建议使用或进行二次开发。** 代码架构还比较混乱，正在整理；接口、数据格式和界面随时会变，升级前请备份数据。

> [!IMPORTANT]
> **暂不接受团队外的 Issue 和 PR。**

## 想做成什么

给自学的大学生一位导师：先弄清这个学生会什么、卡在哪，再用他听得懂的话讲明白，讲的内容有出处可查。

- **给谁用：** 自己看书、听课、备考，遇到不懂的地方没人可问的大学生。
- **看重什么：** 讲解能不能让人听懂。功能多少排在后面，课程、资料库和学习记录都是为讲解服务的。
- **不设关卡：** 学生想直接看答案就给，不逼他先做题。
- **不打算做：** AI 自己出题，生成图片、视频、播客或整本书，替学生排学习计划。

## 现在能做什么

- **讲解：** 围绕一个问题连续对话，讲概念、推公式，也能看学生拍的照片。
- **找依据：** 从课本、学生自己的资料和网页里找材料，回答里标出处，点开能看原文。扫描版的书会先识别成文字。
- **课程：** 按课程和知识点记下讲过什么、学到哪了。
- **阅读和笔记：** 在线看资料，选中一段直接提问；把回答存成笔记，再编辑、导出。
- **普通模式：** 做表格、读文件这类日常事。

## 还没做好的

- **还不够了解学生。** 会不会一个知识点，现在只按答题算一个分数；“关于我”还没有页面可以填。
- **可视化还没接进讲解。** 回答里能放原书的图；书里没有合适的图时，[可视化](docs/rules/visualization.md)能单独画，但讲解还不会去请它。
- **课程还不能靠对话来管。** 负责这些事的学务 agent 写了一部分，默认没打开，还不会建课和改大纲。
- **界面只重新设计了一部分。** 交互逻辑还不够好，很多页面沿用 DeepTutor。
- **代码还没理清。** DeepTutor 的代码和我们的混在一起，几块之间还在直接调用对方的内部代码。

更细的清单在[每份规则](docs/rules/README.md)末尾的“还没做到”。

## 接下来

按这个顺序做，不承诺日期，中途可能调整：

1. **v0.3.0，讲得更对、更合适：** 重写讲解的规划部分；能查以前讲过什么；学务 agent 接手不归讲解的请求。
2. **v0.3.1，知道学生会什么：** 每个知识点写清“怎样算会”，由单独的模型根据学生说的和做的来判断。
3. **v0.4.0，重做界面和交互：** 以对话讲解为中心重新设计，加上“关于我”和白板。

再往后是把可视化接进讲解，以及和 AI 一起讨论想法的讨论模式，还没排版本。练习功能近期不做。

## 仓库里有什么

| 目录 | 内容 |
|---|---|
| `deeptutor/` | 后端：账号、对话、课程与学习记录、找材料 |
| `tutor/` | 讲解服务，单独运行，和后端只经 `contracts/` 里的接口来往 |
| `web/` | 界面 |
| `contracts/` | 程序之间的接口 |
| `docs/` | 架构、规则、词表和开发文档；[docs/site/](docs/site/README.md) 从它们生成开发者网站 |
| `deploy/` | 部署配置 |

## 怎么跑

- 在自己电脑上跑起来：[docs/development.md](docs/development.md)。
- 部署到服务器：[docs/deployment.md](docs/deployment.md)。

都要自己准备模型供应商的密钥和课本，仓库里不带。

## 想看代码

- 由哪些程序和模块组成、一个问题怎么变成回答、数据存在哪：[docs/architecture.md](docs/architecture.md)。
- 规则：[docs/rules/](docs/rules/README.md)。先读[产品与分工](docs/rules/product.md)。
- 参与开发：[CONTRIBUTING.md](CONTRIBUTING.md)。编码 agent 先读 [AGENTS.md](AGENTS.md)。

## 许可与署名

Gradus 基于 [DeepTutor](https://github.com/HKUDS/DeepTutor) 开发，它由香港大学数据智能实验室（HKUDS）和它的贡献者编写，以 Apache-2.0 发布。Gradus 与 DeepTutor 团队没有从属关系，也未经其背书。

仓库里有两种许可，看文件是谁写的，不能任选一种：

- Gradus 自己写的代码用 [MIT](LICENSE-MIT)，`tutor/` 整个目录都是。
- 来自 DeepTutor 的文件，包括我们改过的，保留 [Apache-2.0](LICENSE-APACHE)。改过的文件在开头注明。
- 第三方组件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

DeepTutor 的论文：Bingxi Zhao 等，*DeepTutor: Towards Agentic Personalized Tutoring*，[arXiv:2604.26962](https://arxiv.org/abs/2604.26962)，2026。
