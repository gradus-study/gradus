# 冻结门禁：符号与术语首次使用（后端一侧）

保护这件事：讲解报告“第一次用到某个符号或术语”，后端按课程记下来，并在下一轮的学情快照里交回去。
发出事件、使用快照的一侧在 [`tutor/gates/notation_first_use/`](../../../tutor/gates/notation_first_use/README.md)。两边各写了一份归一化，下面的编号两边通用；L3、L5–L8 是讲解一侧的规则，写在那边。

冻结的意思是：不为了让测试通过而改这里的断言。规则本身变了，才在同一个 PR 里改断言、写明理由，并重算 `FROZEN.sha256`。

| 文件 | 保护什么 |
|---|---|
| `test_notation_norm_key.py` | 第 1、6 节 |
| `test_notation_payload.py` | 第 2 节 |
| `test_notation_snapshot.py` | 第 3 节 |
| `test_notation_ingest.py` | 第 4 节 |
| `harness.py` | 临时的学习记录库和课程；开头列出用到的真实入口 G1–G10 |

## 规则

**1. 归一化** `deeptutor.learning.notation.notation_norm_key` 返回 `sym:…` 或 `term:…`，无效时返回空串。

- 符号：NFKC，去掉 `$`、全部空白和 LaTeX 间距命令。术语：有英文名就用英文名。
- L1：花括号永不删除。
- L2：最多 200 码点，算上 `sym:`、`term:` 前缀。

**2. 收事件** 合格的 `notation_introduced` 原样保存。

- 四个文字字段各不超过 200 码点，`norm_key` 不超过 210。`symbol` 类必须有符号，`term` 类至少有一个名字。
- L9：后端按字段重算 `norm_key`，和收到的不一样就算不合格。
- 不合格的事件不写 `tm_notation`，并计入丢弃数。L10：它在 `tm_events` 里留不留不在这里规定。
- L4：别的事件类型带了这些字段，保存时去掉，也不写 `tm_notation`。

**3. 快照** `notation` 每条正好八个字段，只含本课程、没有作废的记录，最多 60 条，超出时去掉最久没用的。

- `introduced_in_session` 表示是不是在当前会话第一次引入。
- L11：按 `last_used_at` 从新到旧；相同时，按首次引入那一轮的 `tm_turn_records.created_at` 从新到旧；没有 `last_used_at` 的排最后。
- 没有绑定课程或没有数据时，不写这个字段或写空数组，两种都可以。

**4. 入库** 同一课程、同一类、同一个键只有一行有效记录。

- L12：重放同一个事件，什么都不变；同一个键的新事件只更新 `last_used_at`。
- 没有绑定课程的事件不写，计入丢弃数。
- 重新生成某一轮，它首次引入的记录作废，之后可以再次引入。
- 同一个键在不同课程里各有一行。

**6. 共用示例** 12 行；6b（L13）再加 10 行。两边的测试要保持相同的行和顺序。

## 运行

在仓库根目录运行；默认的 `pytest tests` 也会跑到。测试走真实的入库、快照和能力入口，只用合成的短文本，不联网，不调用模型。

```bash
python -m pytest -q -p no:cacheprovider tests/acceptance/notation_first_use
(cd tests/acceptance/notation_first_use && sha256sum -c FROZEN.sha256)
```
