# 显示讲解的回答

学习模式的回答用 `presentation/` 里的严格渲染，按 [`tm.presentation.v2`](../../../tutor/docs/specs/presentation-contract.md) 的指令显示。普通对话仍用 `MarkdownRenderer`，它的修补在这里的其他文件。用哪种只看能力是不是 `tm_mastery`，正在输出和历史消息一样。

| 位置 | 内容 |
|---|---|
| `presentation/types.ts` 的 `presentationMode()` | 选渲染方式 |
| `presentation/parse.ts` 的 `preparePresentation()` | 解析前修补正文 |
| `presentation/registry.ts` | 认得哪些指令，各要什么属性 |
| `broken-math.ts` | 多写或少写一个 `$$` 时，把错误留在那一条公式里，只用于普通 Markdown |
| `markdown-display.ts`、`latex.ts`、`latex-normalize.ts` | 普通 Markdown 和公式怎么修补 |
| `display-text.ts` | 回答边生成边修补，学习模式的回答不修补 |
| `sources.ts` | 正文里的出处（`[1]`）各指哪本书的哪一页、哪个附件或哪个网址 |
| `citation-targets.ts` | 这些出处在阅读器或浏览器里的地址 |
| `formula-text.ts` | 复制公式时得到的 LaTeX |
| `web/components/common/presentation/` | 渲染组件，以及整轮共用的公式编号范围 |

## 规则

- 不从文字里猜图注、引用或编号，也不自己补编号。
- 修补只改显示，对话里存的仍是原文。代码、公式和指令里的内容不动。中日韩文字旁的加粗只在这几种语言里修。
- 标题固定映射：`#` 是 h3，更深的都是 h4，不随已输出的内容变化。
- 引用只按 `sources` 里写明的 `n` 对应，对不上时退到文末的文献条目。公式编号只在这一轮内有效。
- 不认识的指令按原文显示；属性不合要求的显示标签和内容。不向学生显示技术性错误。
- 公式直接交给 KaTeX，不允许公式里带链接或 HTML；公式出错时显示原文。
- `viz` 现在只显示占位。

## 查看效果

开发时打开 `/presentation-demo`，每种元素都有例子，内容是编的。测试是 `web/tests/presentation-*.spec.*`。
