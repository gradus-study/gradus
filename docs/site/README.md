# 开发者网站

从 `docs/architecture.md`、`docs/rules/`、各块的词表和关系表 `docs/domain/map/contexts.yml` 生成。改了原文件，重新生成就更新，不要改生成结果。

| 页面 | 从哪来 |
|---|---|
| 首页、本机开发、怎么参与 | `pages/` 里的手写页 |
| 架构 | `docs/architecture.md` 全文 |
| 模块 | 关系表，三种看法：看一块（管什么、和谁来往、经哪些接口）、看一件事（`flows`）、看全部 |
| 规则 | `docs/rules/` 的每一份 |
| 术语表 | 各块的词表，在哪见关系表的 `glossary` |
| 搜索 | 上面各页的每一节、每个词、每个模块和每件事 |

## 生成

```bash
uv run docs/site/build.py
```

没有 uv 时，先 `pip install -r docs/site/requirements.txt`，再用 `python3 docs/site/build.py`，参数一样。

结果在 `docs/site/dist/`，不入库。用浏览器直接打开 `dist/index.html` 就能看，搜索也能用，不连外部网址；关掉 JavaScript 也能读全部内容。

本仓读工作树里的文件。文字识别和可视化在别的仓库，放在 `repos/` 下，读它们的 `origin/main`；先在那两个仓库 `git fetch`，否则读到的是旧的。

| 参数 | 意思 | 不写时 |
|---|---|---|
| `--root` | 放着 `docs/rules` 和 `docs/domain` 的仓库 | 本仓库 |
| `--workspace` | 放着 `repos/<别的代码仓>` 的目录 | 从 `--root` 往上找 |
| `--out` | 生成到哪里 | `docs/site/dist` |
| `--allow-missing` | 读不到别的代码仓时，跳过关于它们的部分，其余照查；只检查，不写出网站 | 读不到就报错 |

## 图

**模块图**由 `diagrams.py` 按关系表画，不用手改：首页和架构页的总图，模块页上每块一张（左边它要用的，右边它交出的）、每件事一张、全部的块一张。

- 总图里几块的位置是固定的。方框里的话取关系表的 `一句话`，箭头上的字取 `gives`。字放不下，或者两块之间多了一种来往没有地方画，生成失败，说出是哪一处。
- 架构页上点总图的一块，右边换成它的说明，都取自关系表：`职责` 的最后一句是“不管什么”，前面的是“管什么”。
- 架构文档第 3 节里的名字和关系表的 `名称` 不同时，写进 `架构里叫`，否则生成失败。
- “看一件事”按 `flows` 的步骤从上往下画，几块按出现的先后排。步骤写了 `undone`，或者那两块之间的关系都还没接上，就画虚线。
- “看全部”里每块的位置是关系表的 `at`。连线穿过了别的块，生成失败，挪一下 `at`。
- 模块页的地址：`#one`、`#flows`、`#all` 是三种看法，`#academic` 这样的是一块，`#flow-ask` 这样的是一件事。
- “还没接上”的关系画虚线，“还没分清”的加标签。

**架构文档里的三张图**（外部服务、程序、学习模式的一轮）在 `docs/architecture.md` 里用 Mermaid 写，GitHub 上看的是它；网站上换成 `figures/` 里手画的 `outside.svg`、`programs.svg`、`turn.svg`。`turn.svg` 只画编号，旁边每一步的文字从 Mermaid 读出。

每张 SVG 第一行记着对应 Mermaid 的摘要：`<!-- mermaid: 前 12 位 sha256 -->`。Mermaid 改了而图没改，生成失败，报错说改哪个文件、新摘要是多少。照新的 Mermaid 改图，再换第一行。

手画的图和模块图用同一套画法：灰底圆角块，绿色只给一块；名字 17，说明（`sub`）和箭头旁的字（`lab`）12，按 344 宽画，放大后显示。太宽的图画两版，`wide` 给宽屏，`narrow` 给手机。颜色都用 `site.css` 里的，跟着明暗主题变。

## 改哪里

| 想改什么 | 改哪个文件 |
|---|---|
| 架构、规则、词表 | 原来的文件 |
| 模块之间给什么、方框里的话 | `docs/domain/map/contexts.yml` |
| 首页、本机开发、怎么参与 | `pages/`，图在 `figures/` |
| 导航、页面怎么拼 | `build.py` |
| 模块图怎么排 | `diagrams.py` |
| 样式 | `site.css` |
| 点图换说明、切换看法、一步步看、搜索、复制、目录跟着滚动 | `site.js` |

手写页里可以写这些，生成时换成实际内容：

| 写法 | 变成 |
|---|---|
| `{{figure:modules}}` | 模块总图 |
| `{{figure:名字}}` | `figures/` 里的一张图 |
| `{{app}}/路径`、`{{tutor}}/路径` 等 | 现在的仓库名和路径，名字见 `places` |

注释不会发布。

## 生成时查什么

关系表文件本身不发布，模块页和总图从它生成。生成时也拿它核对代码，对不上就失败。`drift.py` 查这几样，报错会说改哪里：

- 根目录 `contexts.yml` 登记的块、各块的 `AGENTS.md`，关系表里都有
- 接口文件和关系表写的一致，不多、不少、版本不旧
- “还没分清”和“还没做”的依据还在代码里（`still`）
- `flows` 里每一步的块都存在，两块之间有关系
- 手写页上的路径、代码里的名字、命令里的文件还在

另外，有打不开的链接、重复的锚点、内部编号、过时的图，生成也会失败，并说出在哪一页。架构里的话过时了查不出来，手写页的意思变了也查不出来。

## 自动检查

每个 PR 都会生成一遍，不管改了代码、接口还是文档。检查时会把文字识别和可视化的 `main` 取到 `repos/` 下，一起查；那两个仓库改了路径或接口，这里也会失败，改 `contexts.yml` 或对应的页面。

## 发布

网站放在 Cloudflare Workers，本仓的 `main` 更新后自动重新生成。另两个仓库更新不会触发。设置里填：

| 项 | 内容 |
|---|---|
| 构建命令 | `pip install -r docs/site/requirements.txt && git clone --depth 1 https://github.com/gradus-study/gradus-ocr.git repos/gradus-ocr && git clone --depth 1 https://github.com/gradus-study/gradus-viz.git repos/gradus-viz && python3 docs/site/build.py --workspace .` |
| 部署命令 | `npx wrangler deploy --assets=docs/site/dist --name=gradus-dev-doc --compatibility-date=2026-12-24` |

兼容日期只是固定 Workers 的运行规则，不用更新。Cloudflare 的构建命令改了要到它的设置里改，不跟仓库走。

## 什么不会发布

只发布 `build.py` 里 `SOURCES` 列出的文件（架构、规则、`docs/domain/` 下的词表）、别的代码仓里的词表，以及 `pages/`、`figures/`。规则和架构链到别的文件时，网页上只写仓库和路径。
