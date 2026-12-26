<!-- Modified by the Gradus project, 2026. -->
# 参与开发

**现在暂不接受团队外的 Issue 和 PR。** 代码公开供阅读和按许可使用。

## 先看要不要商量

先问一句：以后别人不知道这件事，会不会做错，而且从代码里看不出来？

| 这件事 | 怎么办 |
|---|---|
| 不会 | 直接开 PR |
| 会，只影响一块 | 在同一个 PR 里改那一块的规则 |
| 会，影响几块，比如改接口 | 先开讨论，相关的人同意后再动手 |
| 难以撤回 | 项目负责人同意后才合入 |

例子、什么算“难以撤回”和其余规则，见[怎么协作、怎么做决定](docs/rules/working-together.md)。

## 从拉分支到合入

1. 按[本机开发](docs/development.md)装好环境。改代码前，先读那一块旁边的 `AGENTS.md`。
2. 从 `main` 拉功能分支，一个 PR 只做一件事，只改一块。同时做几件事时，每件用单独的 `git worktree`。
3. 改代码，也改受影响的规则、词表和关系表（`docs/domain/map/contexts.yml`）。写法见[代码、注释和文档怎么写](docs/rules/code-and-docs.md)。
4. 跑[相关的测试](docs/development.md#测试)，再跑下面的检查。
5. 提交，推送，开 PR。写明做了什么、为什么、用了什么方案、怎么验证的；界面改动附截图。
   - 改了 `contracts/` 时，按[怎么改接口](contracts/CONTRACTS.md#怎么改接口)做。
6. 检查通过才合入，谁能合入见[PR 和审查](docs/rules/working-together.md#pr-和审查)。合入不等于发布。

## 提交前

| 做什么 | 命令 |
|---|---|
| 检查有没有误提交生成的文件 | `python3 scripts/check_repo_hygiene.py` |
| 同上，并要求工作树干净 | `python3 scripts/check_workspace_hygiene.py` |

新克隆的仓库可以打开自带的钩子，它拦下误提交的生成文件，也拦下直接提交到 `main`：

```bash
git config core.hooksPath scripts/hooks
```

- 提交信息用英文，写成 `类型(范围): 做了什么`，如 `fix(session): keep the draft after a failed turn`。类型取 `feat`、`fix`、`docs`、`style`、`refactor`、`test` 或 `chore`。
- 不提交密钥、真实的对话、课本内容，也不提交构建产物。误加的用 `git rm --cached` 移出索引。
