# 词表和关系表

这里放两样东西：几份词表，和各块的关系表。规则在 [docs/rules/](../rules/README.md)。

| 文件 | 内容 |
|---|---|
| [glossary-accounts-authorization.md](glossary-accounts-authorization.md) | 账号、对话、授权的词 |
| [glossary-persona.md](glossary-persona.md) | 人设的词 |
| [glossary-tools.md](glossary-tools.md) | 工具的词 |
| [map/contexts.yml](map/contexts.yml) | 关系表：有哪几块，各管什么，谁给谁什么，经哪些接口 |

别的词表放在各块的代码旁边，在哪见[规则目录](../rules/README.md#词的意思在哪查)。

全部词表汇在[开发者网站](../site/README.md)的术语表里。关系表文件本身不发布，但网站的模块页和总图从它生成，里面的话读者看得到。生成时也拿它核对代码：接口文件、代码里的登记和它对不上，就生成失败。
