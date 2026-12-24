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

## 仓库里有什么

| 目录 | 内容 |
|---|---|
| `deeptutor/` | 后端：账号、对话、课程与学习记录、找材料 |
| `tutor/` | 讲解服务，单独运行，和后端只经 `contracts/` 里的接口来往 |
| `web/` | 界面 |
| `contracts/` | 程序之间的接口 |
| `docs/` | 规则、词表、领域图和开发文档；[docs/site/](docs/site/README.md) 从它们生成开发者网站 |
| `deploy/` | 部署配置 |

## 怎么跑

- 在自己电脑上跑起来：[docs/development.md](docs/development.md)。
- 部署到服务器：[docs/deployment.md](docs/deployment.md)。

都要自己准备模型供应商的密钥和课本，仓库里不带。

## 想看代码

- 有哪些程序、数据存在哪：[docs/architecture.md](docs/architecture.md)。
- 规则：[docs/rules/](docs/rules/README.md)。先读[产品与分工](docs/rules/product.md)。
- 参与开发：[CONTRIBUTING.md](CONTRIBUTING.md)。编码 agent 先读 [AGENTS.md](AGENTS.md)。

## 许可与署名

Gradus 基于 [DeepTutor](https://github.com/HKUDS/DeepTutor) 开发，它由香港大学数据智能实验室（HKUDS）和它的贡献者编写，以 Apache-2.0 发布。Gradus 与 DeepTutor 团队没有从属关系，也未经其背书。

仓库里有两种许可，看文件是谁写的，不能任选一种：

- Gradus 自己写的代码用 [MIT](LICENSE-MIT)，`tutor/` 整个目录都是。
- 来自 DeepTutor 的文件，包括我们改过的，保留 [Apache-2.0](LICENSE-APACHE)。改过的文件在开头注明。
- 第三方组件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

DeepTutor 的论文：Bingxi Zhao 等，*DeepTutor: Towards Agentic Personalized Tutoring*，[arXiv:2604.26962](https://arxiv.org/abs/2604.26962)，2026。
