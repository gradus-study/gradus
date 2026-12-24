<!-- MIT-licensed project file (not derived from DeepTutor sources). -->
# 冻结门禁：符号与术语首次使用（讲解一侧）

保护这件事：学生第一次见到某个符号或术语时，讲解发出一条事件；以后再用到，写作器知道学生见过它，只带一句回顾。
后端收事件、存记录、生成快照的一侧在 [`tests/acceptance/notation_first_use/`](../../../tests/acceptance/notation_first_use/README.md)。两边各写了一份归一化，下面的编号两边通用。

冻结的意思是：不为了让测试通过而改这里的断言。规则本身变了，才在同一个 PR 里改断言、写明理由，并重算 `FROZEN.sha256`。

| 文件 | 保护什么 |
|---|---|
| `test_norm_key.py` | §1、§6：同一个符号或术语总得到同一个键 |
| `test_event_contract.py` | §2：事件里能放什么，什么时候发 |
| `test_snapshot_consumer.py` | §3：读快照；字段缺了、坏了怎么办 |
| `test_planner_writer.py` | §5：蓝图里的列表、过滤、回顾段、开关 |

## 规则

**§1 归一化** `norm_key(kind, symbol, term_zh, term_en)` 返回 `sym:…` 或 `term:…`，无效时返回空串。

- 符号：NFKC，去掉 `$`、全部空白和 LaTeX 间距命令。
- 术语：有英文名就用英文名，否则用中文名；NFKC、`casefold`，连续空白并成一个，去掉末尾的标点。
- L1：花括号永不删除。
- L2：最多 200 码点，算上 `sym:`、`term:` 前缀。

**§2 事件** `notation_introduced` 带 `notation_kind`、`norm_key`，以及有值的 `symbol`、`meaning`、`term_zh`、`term_en`；空字段不出现。

- 四个文字字段各不超过 200 字符，`norm_key` 不超过 210。`symbol` 类必须有符号，`term` 类至少有一个名字。
- 只发正文里真的出现了的，一轮最多 5 条，同一个键只发一次。
- L3：“出现”的判断：符号和整段正文都按 §1 归一化后找子串；术语在原文里找，不分大小写。
- L4：别的事件类型不能带这些字段。
- 发事件时出错只记日志，不影响正文。

**§3 快照** 读 `metadata["deeptutor"]["mastery_snapshot"]["notation"]`。

- L5：文字字段缺了当空串，`introduced_in_session` 缺了当 `False`，`last_used_at` 缺了当 `None`；没有 `kind`、`norm_key` 或 `kind` 不认识的条目跳过。

**§5 蓝图和写作器**

- L6：蓝图的 `new_notation` 可以不写；写了最多 5 条，不带 `norm_key`。
- 快照里已有的键从 `new_notation` 去掉；没有快照时全部算新的。
- L7：回顾段只写以前会话里引入过、这一轮又用到的；没有就是空串。
- 开关 `notation_first_use` 默认打开。关掉以后，对话不加回顾段，也不发事件。

**§6 共用示例** 12 行；§6b（L13）再加 10 行。两边的测试要保持相同的行和顺序。

## 固定的名字

`tm.services.notation_first_use` 里的 `norm_key`、`select_emissions`、`read_notation_snapshot`、`filter_new_notation`、`recap_segment`；
`Pipe._emit_notation_events`、`ContractBuilder.attach_notation`、`dialogue_turn._Turn._first_use`、`Pipe.Valves.notation_first_use`。改名要连同这里一起改。

## 运行

在 `tutor/` 里运行。CI 也这样跑每个门禁。只用合成的短文本，不联网，不调用模型。

```bash
python -m pytest -q -p no:cacheprovider gates/notation_first_use
(cd gates/notation_first_use && sha256sum -c FROZEN.sha256)
```
