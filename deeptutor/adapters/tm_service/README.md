# tm_service

后端和讲解之间的两个方向：把一轮交给讲解，以及回答讲解要材料、要学生情况的请求。接口的格式和含义以 [`contracts/CONTRACTS.md`](../../../contracts/CONTRACTS.md) 为准。

| 文件 | 内容 |
|---|---|
| `capability.py`、`client.py` | `tm_mastery` 能力：组请求、读事件流、转给界面 |
| `snapshot.py`、`practice.py`、`learning_record.py`、`about_me.py` | 学生的情况，归学务 |
| `retrieval_*.py`、`own_materials.py`、`student_content_search.py`、`source_text.py` | 找材料和读文件，归证据 |
| `session_source.py` | 读本对话较早的原文 |
| `retrieval_grant.py` | 签发和核对每轮的授权 |

凭据见 [架构](../../../docs/architecture.md#4-一次请求怎么走)。没有配置检索凭据时，这组接口不会挂上。

## 找材料

`POST /internal/tm/retrieval/search`，入口是 `retrieval_search_v5_runtime.py` 的 `handle_search_v5`。先核对授权，再按 `material_kind` 分开：

- `from_student`：先找本对话发过的文件，没找到再找学生自己的资料库。不查课本，不上网。
- `reference`：查标为课本的共享资料库；没有限定范围时，也查学生自己的资料库。学生在对话里发的文件不算在内。

返回的结论有三种：

| 结论 | 什么时候 |
|---|---|
| `results` | 最好的一条，匹配分达到门槛（默认 0.5） |
| `weak` | 查完了，但没有材料、分数不够或没能打分。已有的候选照样返回 |
| `unavailable` | 没查成：配置、索引、依赖、超时或执行出错。不带材料 |

- **没查成不能说成没有材料。** 执行失败优先于候选条数。
- 只有精排给出的 0–1 分数算数。没能打分时分数为空，不能用关键词的名次代替。
- 语义检索或精排出错、但按关键词找到了候选时，是 `weak`，不是 `unavailable`。
- 图没找到不影响文字的结论。
- `notes` 只写固定的说明，不带异常原文、路径、问题和密钥。

## 补搜网页

只有 `reference` 查完、结论是 `weak`、又没有限定范围时才搜。`results` 和 `unavailable` 都不搜。网页材料要有达到门槛的相关分，才把结论升为 `results`；搜索失败时保留原来的候选和原因，并在 `notes` 里说明。

## 排除已经给过的材料

讲解会带上这轮已有的段落。排除在召回阶段就做，编号相同和文字相同的都去掉。因此变空时说 `no_more_sources`；有一部分没查全时说 `no_sources`，因为再问一次还可能找到。

## 学生自己的资料库

- 每次请求时现查归属，查不清就全部不用，并在说明里写出来。最多查 5 个，只按关键词。
- 只查既在 `raw/` 又在索引里的文件，返回前再核对一次，刚删掉的不会回来。
- 有分数且达到门槛的才能排到前面。一边占满时，仍给另一边留位置。

## 题目和答案

登记过的书后题和答案页，用 `question`、`answer`、`question_with_answer` 标明。没登记的标 `none`，不按文件名或措辞猜。
