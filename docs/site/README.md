# 开发者网站

从 `docs/rules/`、各领域的词表和 `docs/domain/map/contexts.yml` 生成。改了规则，重新生成就更新，不要改生成结果。

## 生成

```bash
uv run docs/site/build.py
```

没有 uv 时，先 `pip install -r docs/site/requirements.txt`，再 `python3 docs/site/build.py`。

结果在 `docs/site/dist/`，不入库。用浏览器打开 `dist/index.html` 就能看，也可以整个目录放到任何静态托管。

本仓读工作树里的文件。文字识别和可视化在别的仓库，放在 `repos/` 下，读它们的 `origin/main`；先在那两个仓库 `git fetch`，否则读到的是旧的。

| 参数 | 意思 | 不写时 |
|---|---|---|
| `--root` | 放着 `docs/rules` 和 `docs/domain` 的仓库 | 本仓库 |
| `--workspace` | 放着 `repos/<别的代码仓>` 的目录 | 从 `--root` 往上找 |
| `--out` | 生成到哪里 | `docs/site/dist` |
| `--allow-missing` | 读不到别的代码仓时，跳过关于它们的部分，其余照查；只检查，不写出网站 | 读不到就报错 |

## 改哪里

| 想改什么 | 改哪个文件 |
|---|---|
| 规则、词表 | 原来的文件 |
| 领域图：每一块、线上的字、“看一件事”的步骤 | `docs/domain/map/contexts.yml` |
| 领域图画成什么样 | `diagrams.py` |
| 首页和上手几页 | `pages/`，图在 `figures/` |
| 仓库名、代码搬到哪了 | `docs/domain/map/contexts.yml` 的 `places` |
| 样式、搜索、图上的点击 | `site.css`、`site.js` |

手写页和图里可以写这些，生成时换成实际内容：

| 写法 | 变成 |
|---|---|
| `{{figure:名字}}` | `figures/` 里的一张图 |
| `{{app}}/路径`、`{{tutor}}/路径` 等 | 现在的仓库名和路径，名字见 `places` |
| `{{interface:dt.retrieval_search}}` | 这个接口现行版本的文件 |
| `{{line:plain}}`、`{{line:undone}}`、`{{tier:核心}}`、`{{tangled}}` | 领域图上的记号 |
| `href="term:领域:词"` | 词表里的这个词 |

注释不会发布。

## 哪些跟着代码走

| 内容 | 从哪来 | 代码变了 |
|---|---|---|
| 词表、规则、路径、手写页上的接口版本 | 直接读 | 重新生成就更新 |
| 块、谁给谁什么、流程、还没分清的 | `contexts.yml`，手写 | 对不上就生成失败 |
| 上手几页的文字和图 | 手写 | 只查里面的路径、代码名、命令里的文件；意思变了查不出来 |

`drift.py` 查这几样，报错会说改哪里：

- 根目录 `contexts.yml` 登记的块、各块的 `AGENTS.md`，图上都有
- 接口文件和图上写的一致，不多、不少、版本不旧
- “还没分清”和“还没做”的依据还在代码里（`still`）
- 流程里的每一步，图上两块之间有关系

## 自动检查

每个 PR 都会生成一遍，不管改了代码、接口还是文档，因为只改代码也会让领域图过时。

检查时会把文字识别和可视化的 `main` 取到 `repos/` 下，一起查。那两个仓库改了路径或接口，这里也会失败，改 `contexts.yml` 或对应的页面。

## 发布

网站放在 Cloudflare Workers，本仓的 `main` 更新后自动重新生成。另两个仓库更新不会触发。设置里填：

| 项 | 内容 |
|---|---|
| 构建命令 | `pip install -r docs/site/requirements.txt && git clone --depth 1 https://github.com/gradus-study/gradus-ocr.git repos/gradus-ocr && git clone --depth 1 https://github.com/gradus-study/gradus-viz.git repos/gradus-viz && python3 docs/site/build.py --workspace .` |
| 部署命令 | `npx wrangler deploy --assets=docs/site/dist --name=gradus-dev-doc --compatibility-date=2026-12-24` |

兼容日期只是固定 Workers 的运行规则，不用更新。

## 什么不会发布

只发布 `build.py` 里 `SOURCES` 列出的文件，和 `pages/`、`figures/`。规则链到别的文件时，网页上只写仓库和路径。

有打不开的链接、代码仓里已经没有的路径、内部编号，生成就会失败，并说出在哪一页。
